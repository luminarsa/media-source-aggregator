import asyncio
import json
import logging
import os
import time
from typing import Any

import httpx

from app.ndjson import parse_ndjson
from app.normalizer import normalize_events
from app.schemas import SourceRequest

logger = logging.getLogger("media-source-aggregator.zxc")


def _race_payload(request: SourceRequest) -> dict[str, Any]:
    return {
        "tmdbId": request.tmdb_id,
        "mediaType": request.media_type,
        "season": request.season or 1,
        "episode": request.episode or 1,
        "title": request.title or "",
        "originalTitle": request.original_title or request.title or "",
        "date": request.date or "",
        "lastAirDate": request.last_air_date or "",
        "dubCode": "",
        "dubType": "",
        "imdbId": "",
        "year": request.year or "",
        "allowHevc": True,
        "startServerIdx": 0,
    }


def _is_source_event(line: str) -> bool:
    try:
        event = json.loads(line)
        event_type = str(event.get("type", event.get("event", ""))).lower()
        payload = event.get("result")
        if not isinstance(payload, dict):
            payload = event.get("data") if isinstance(event.get("data"), dict) else event
        return (
            event_type in {"result", "source", "resolver"}
            and bool(payload.get("success", False))
            and bool(payload.get("links") or payload.get("sources") or payload.get("url") or payload.get("link"))
        )
    except (json.JSONDecodeError, AttributeError, TypeError):
        return False


async def iter_zxc_events(
    request: SourceRequest,
    *,
    stop_after_first_source_grace: bool = False,
):
    """Yield normalized ZXC resolver results as soon as their NDJSON events arrive.

    This adapter owns the incremental handling inside MSA. The remote ZXC
    scraper is consumed as-is; no changes to that service are required.
    """
    endpoint = os.getenv("ZXC_RACE_URL", "https://zxcstream-mirror.ai.studio/api/goat/race")
    timeout = httpx.Timeout(
        connect=8,
        read=min(45.0, max(8.0, float(os.getenv("ZXC_READ_TIMEOUT_SECONDS", "28")))),
        write=15,
        pool=10,
    )
    headers = {
        "Accept": "application/x-ndjson, application/json",
        "Content-Type": "application/json",
        "User-Agent": "MediaSourceAggregator/0.2",
        "Origin": "https://zxcstream-mirror.ai.studio",
        "Referer": "https://zxcstream-mirror.ai.studio/",
    }
    if os.getenv("ZXC_COOKIE"):
        headers["Cookie"] = os.environ["ZXC_COOKIE"]
    if os.getenv("ZXC_API_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['ZXC_API_TOKEN']}"

    request_started = time.perf_counter()
    first_source_logged = False
    first_result_logged = False
    sequence = 0
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            async with client.stream("POST", endpoint, json=_race_payload(request), headers=headers) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    raise RuntimeError(f"ZXC returned HTTP {response.status_code}: {body[:400]}")
                content_type = response.headers.get("content-type", "")
                if "ndjson" not in content_type and "json" not in content_type:
                    raise RuntimeError(f"Unexpected ZXC content type: {content_type or 'missing'}")

                grace_seconds = min(
                    5.0,
                    max(0.25, float(os.getenv("ZXC_POST_FIRST_SOURCE_GRACE_SECONDS", "1.5"))),
                )
                first_source_at = None
                line_iterator = response.aiter_lines().__aiter__()
                while True:
                    try:
                        if stop_after_first_source_grace and first_source_at is not None:
                            remaining = grace_seconds - (time.perf_counter() - first_source_at)
                            if remaining <= 0:
                                logger.info(
                                    "zxc_early_stop_after_source media=%s tmdb=%s grace_ms=%s events=%s",
                                    request.media_type, request.tmdb_id,
                                    round(grace_seconds * 1000), sequence,
                                )
                                break
                            line = await asyncio.wait_for(line_iterator.__anext__(), timeout=remaining)
                        else:
                            line = await line_iterator.__anext__()
                    except asyncio.TimeoutError:
                        logger.info(
                            "zxc_early_stop_after_source media=%s tmdb=%s grace_ms=%s events=%s",
                            request.media_type, request.tmdb_id,
                            round(grace_seconds * 1000), sequence,
                        )
                        break
                    except StopAsyncIteration:
                        break

                    if not line.strip():
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        logger.debug("zxc_ignored_non_json_line tmdb=%s", request.tmdb_id)
                        continue
                    if not isinstance(event, dict):
                        continue

                    elapsed_ms = round((time.perf_counter() - request_started) * 1000)
                    event_type = str(event.get("type", event.get("event", ""))).lower()
                    if event_type in {"result", "source", "resolver"}:
                        if not first_result_logged:
                            first_result_logged = True
                            logger.info(
                                "zxc_first_resolver_event media=%s tmdb=%s elapsed_ms=%s",
                                request.media_type, request.tmdb_id, elapsed_ms,
                            )
                        normalized = normalize_events(request, [event])
                        for resolver in normalized.get("results", []):
                            sequence += 1
                            # Only a resolver with an accepted HLS/DASH variant
                            # counts as the first playable source. MP4/WebM/MKV-only
                            # results must not trigger the early-stop grace period.
                            if resolver.get("success") and not first_source_logged:
                                first_source_logged = True
                                first_source_at = time.perf_counter()
                                logger.info(
                                    "zxc_first_successful_source_event media=%s tmdb=%s elapsed_ms=%s",
                                    request.media_type, request.tmdb_id, elapsed_ms,
                                )
                            yield {
                                "type": "resolver_result",
                                "provider": "zxc",
                                "sequence": sequence,
                                "result": resolver,
                                "raw_event": event,
                            }
                    elif event_type == "subtitles":
                        normalized = normalize_events(request, [event])
                        tracks = normalized.get("global_subtitles", [])
                        if tracks:
                            yield {
                                "type": "subtitle_update",
                                "provider": "zxc",
                                "tracks": tracks,
                                "raw_event": event,
                            }
                    elif event_type == "done":
                        yield {
                            "type": "upstream_complete",
                            "provider": "zxc",
                            "raw_event": event,
                        }
    except httpx.HTTPError as exc:
        elapsed_ms = round((time.perf_counter() - request_started) * 1000)
        detail = repr(exc) or "<no exception message>"
        logger.warning(
            "zxc_race_request_failed exception=%s detail=%s elapsed_ms=%s endpoint=%s",
            type(exc).__name__, detail, elapsed_ms, endpoint,
        )
        raise RuntimeError(
            f"Could not reach ZXC race endpoint ({type(exc).__name__}) "
            f"after {elapsed_ms}ms: {detail}; endpoint={endpoint}"
        ) from exc
    except ValueError as exc:
        raise RuntimeError(f"ZXC returned invalid NDJSON: {exc}") from exc


async def fetch_zxc_sources(request: SourceRequest) -> dict[str, Any]:
    """Backward-compatible aggregate adapter used by the existing HTTP API."""
    started = time.perf_counter()
    raw_events = []
    first_source_at = None
    grace_seconds = min(
        5.0,
        max(0.25, float(os.getenv("ZXC_POST_FIRST_SOURCE_GRACE_SECONDS", "1.5"))),
    )

    async for item in iter_zxc_events(request, stop_after_first_source_grace=True):
        raw_event = item.get("raw_event")
        if isinstance(raw_event, dict):
            raw_events.append(raw_event)
        if item.get("type") == "resolver_result" and item.get("result", {}).get("success") and first_source_at is None:
            first_source_at = time.perf_counter()

    output = normalize_events(request, raw_events)
    output["upstream"] = "zxc"
    output["upstream_event_count"] = len(raw_events)
    logger.info(
        "zxc_race_finished media=%s tmdb=%s elapsed_ms=%s events=%s first_source_seen=%s",
        request.media_type,
        request.tmdb_id,
        round((time.perf_counter() - started) * 1000),
        len(raw_events),
        first_source_at is not None,
    )
    return output
