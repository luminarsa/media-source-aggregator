"""WebSocket clients for incremental X8RR and VYLA resolver streams.

The player and internal resolver services use WebSockets. Each resolver result
is normalized and yielded as soon as its upstream sends it.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any
from urllib.parse import quote

from websockets.asyncio.client import connect

from app.normalizer import filter_normalized_result, normalize_events
from app.schemas import SourceRequest
from app.vyla_client import streams_to_events as vyla_streams_to_events
from app.x8rr_client import streams_to_events as x8rr_streams_to_events

logger = logging.getLogger("media-source-aggregator.upstream-streaming")


def _endpoint(provider: str, request: SourceRequest) -> tuple[str, dict[str, str]]:
    if provider == "movies-x8rr":
        base = os.getenv(
            "MOVIES_X8RR_BASE_URL",
            "https://movies-x8rr-d4zn.onrender.com",
        ).rstrip("/")
        if request.media_type == "tv":
            path = (
                f"/api/ws/stream/tv/{quote(request.tmdb_id, safe='')}/"
                f"{request.season}/{request.episode}"
            )
        else:
            path = f"/api/ws/stream/movie/{quote(request.tmdb_id, safe='')}"
        return base.replace('https://', 'wss://').replace('http://', 'ws://') + path, {}

    if provider == "vyla-sdk":
        base = os.getenv(
            "VYLA_BASE_URL", "https://lumina-source-3.onrender.com"
        ).rstrip("/")
        if request.media_type == "tv":
            path = (
                f"/api/v1/ws/streams/tv/{quote(request.tmdb_id, safe='')}/"
                f"{request.season}/{request.episode}"
            )
        else:
            path = f"/api/v1/ws/streams/movie/{quote(request.tmdb_id, safe='')}"
        headers: dict[str, str] = {}
        api_key = os.getenv("VYLA_API_KEY", "").strip()
        if api_key:
            headers["x-api-key"] = api_key
        return base.replace('https://', 'wss://').replace('http://', 'ws://') + path, headers

    raise ValueError(f"Unsupported incremental provider: {provider}")


def _already_normalized(result: dict[str, Any]) -> bool:
    return isinstance(result.get("variants"), list) and (
        "resolve_engine" in result or "engine_tag" in result
    )


def _normalize_x8rr_result(request: SourceRequest, result: Any) -> list[dict[str, Any]]:
    if not isinstance(result, dict):
        return []
    if isinstance(result.get("result"), dict):
        result = result["result"]
    if _already_normalized(result):
        return [filter_normalized_result(result)]

    # Some upstream builds emit the MSA-like resolver shape with links.
    if isinstance(result.get("links"), list):
        normalized = normalize_events(request, [{"type": "result", "result": result}])
        return normalized.get("results") or []

    # The current X8RR event contract carries the streams belonging to one
    # resolver. Older/alternate builds may wrap them in a "streams" property.
    streams = result.get("streams")
    if isinstance(streams, list):
        resolver_id = (
            result.get("resolverId") or result.get("resolver_id")
            or result.get("id") or result.get("provider")
        )
        if not streams:
            # Preserve the resolver/provider entry even when the upstream
            # explicitly reports no streams for it.
            source_id = str(resolver_id or "empty")
            resolver_id = (
                source_id if source_id.startswith("movies-x8rr-")
                else f"movies-x8rr-{source_id}"
            )
            empty_result = {
                "id": resolver_id,
                "upstreamId": source_id,
                "resolveEngine": "movies-x8rr",
                "engineTag": "X8RR",
                "label": result.get("label") or result.get("resolverName") or str(resolver_id or "Movies-X8RR"),
                "success": False,
                "links": [],
                "metadata": {
                    key: value for key, value in result.items()
                    if key not in {"streams", "links", "sources"}
                },
            }
            normalized = normalize_events(request, [{
                "type": "result", "result": empty_result,
            }])
            return normalized.get("results") or []

        resolver_id = (
            result.get("resolverId") or result.get("resolver_id")
            or result.get("id") or result.get("provider")
        )
        prepared = []
        for stream in streams:
            if not isinstance(stream, dict):
                continue
            item = dict(stream)
            if resolver_id and not item.get("provider"):
                item["provider"] = str(resolver_id)
            if result.get("label") and not item.get("providerName"):
                item["providerName"] = str(result["label"])
            prepared.append(item)
        events = x8rr_streams_to_events(prepared)
        normalized = normalize_events(request, events)
        return normalized.get("results") or []

    if isinstance(result.get("url"), str):
        normalized = normalize_events(
            request, x8rr_streams_to_events([result])
        )
        return normalized.get("results") or []
    return []


def _normalize_vyla_result(request: SourceRequest, result: Any) -> list[dict[str, Any]]:
    if not isinstance(result, dict):
        return []
    if _already_normalized(result):
        return [result]
    # Vyla's incremental resolver_result payload uses the same per-source
    # object as its bulk "results" array: source, label, success, streams.
    events = vyla_streams_to_events([result])
    normalized = normalize_events(request, events)
    return normalized.get("results") or []


async def iter_provider_resolver_events(provider: str, request: SourceRequest):
    """Yield normalized resolver/subtitle/summary events as upstream sends them."""
    endpoint, auth_headers = _endpoint(provider, request)
    connect_timeout = float(os.getenv(
        "MOVIES_X8RR_CONNECT_TIMEOUT_SECONDS" if provider == "movies-x8rr"
        else "VYLA_CONNECT_TIMEOUT_SECONDS"
    ) or "8")
    if connect_timeout <= 0:
        raise ValueError(f"{provider} connect timeout must be greater than zero.")

    headers = {
        "User-Agent": "Lumina-Media-Source-Aggregator/1.0",
        **auth_headers,
    }
    sequence = 0
    latest_results: dict[str, dict[str, Any]] = {}
    started = False

    logger.info(
        "upstream_websocket_started provider=%s media=%s tmdb=%s endpoint=%s",
        provider, request.media_type, request.tmdb_id, endpoint,
    )

    async with connect(
        endpoint,
        additional_headers=headers,
        open_timeout=connect_timeout,
        ping_interval=20,
        ping_timeout=20,
        close_timeout=5,
        max_size=None,
    ) as websocket:
        async for raw in websocket:
            try:
                event = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                logger.warning("upstream_websocket_invalid_json provider=%s", provider)
                continue
            if not isinstance(event, dict):
                continue
            event_type = str(event.get("type") or "").lower()
            if event_type in {"heartbeat", "ping"}:
                continue
            if event_type in {"request_started", "started"}:
                started = True
                yield {"type": "upstream_started", "provider": provider, "upstream": event}
                continue
            is_x8rr_progress_event = (
                provider == "movies-x8rr"
                and event_type in {"resolver_discovered", "resolver_validated"}
            )
            if is_x8rr_progress_event:
                timing = event.get("timing") if isinstance(event.get("timing"), dict) else {}
                logger.info(
                    "upstream_resolver_progress provider=%s stage=%s resolver=%s discovery_ms=%s validation_ms=%s total_ms=%s discovered_at=%s validated_at=%s",
                    provider,
                    event_type,
                    event.get("resolverId"),
                    timing.get("discoveryMs"),
                    timing.get("validationMs"),
                    timing.get("totalMs"),
                    timing.get("discoveredAt"),
                    timing.get("validatedAt"),
                )
            if event_type in {"resolver_result", "result", "source", "resolver"} or is_x8rr_progress_event:
                raw_result = event.get("result")
                if raw_result is None:
                    raw_result = event.get("data")
                if provider == "movies-x8rr" and raw_result is None and isinstance(event.get("streams"), list):
                    raw_result = {
                        "resolverId": event.get("resolverId"),
                        "label": event.get("resolverName") or event.get("resolverId"),
                        "streams": event.get("streams"),
                        "cached": event.get("cached", False),
                    }
                results = (
                    _normalize_x8rr_result(request, raw_result)
                    if provider == "movies-x8rr"
                    else _normalize_vyla_result(request, raw_result)
                )
                for result in results:
                    sequence += 1
                    result_key = str(result.get("id") or f"{provider}:{sequence}")
                    latest_results[result_key] = result
                    yield {
                        "type": "resolver_result",
                        "provider": provider,
                        "sequence": sequence,
                        "result": result,
                    }
                continue
            if event_type in {"subtitle_update", "subtitles"}:
                tracks = event.get("tracks") or event.get("subtitles") or []
                if tracks:
                    normalized = normalize_events(request, [{"type": "subtitles", "subtitles": tracks}])
                    yield {
                        "type": "subtitle_update",
                        "provider": provider,
                        "tracks": normalized.get("global_subtitles") or [],
                    }
                continue
            if event_type in {"complete", "done", "upstream_complete"}:
                yield {
                    "type": "provider_summary",
                    "provider": provider,
                    "upstream_summary": event,
                    "resolver_count": len(latest_results),
                    "variant_count": sum(
                        len(result.get("variants") or [])
                        for result in latest_results.values()
                    ),
                }
                break
            if event_type in {"stream_error", "error"}:
                raise RuntimeError(
                    str(event.get("error") or event.get("message") or
                        f"{provider} reported a streaming error")[:500]
                )

    logger.info(
        "upstream_websocket_completed provider=%s media=%s tmdb=%s resolvers=%s started=%s",
        provider, request.media_type, request.tmdb_id, sequence, started,
    )
