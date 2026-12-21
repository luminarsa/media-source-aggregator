"""HTTP adapter for the separately deployed Vyla SDK API wrapper."""

from __future__ import annotations

import logging
import os
import re
import time
from typing import Any
from urllib.parse import quote

import httpx

from app.normalizer import infer_quality, normalize_events
from app.schemas import SourceRequest

logger = logging.getLogger("media-source-aggregator.vyla")


def streams_to_events(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert Vyla's per-source results into the MSA resolver event contract."""
    events: list[dict[str, Any]] = []

    for source_result in results:
        if not isinstance(source_result, dict):
            continue

        source_key = str(source_result.get("source") or "vyla-source")
        source_label = str(source_result.get("label") or source_key)
        raw_streams = source_result.get("streams")
        streams = raw_streams if isinstance(raw_streams, list) else []
        links: list[dict[str, Any]] = []

        for stream in streams:
            if not isinstance(stream, dict):
                continue

            raw_url = stream.get("url")
            url = raw_url.strip() if isinstance(raw_url, str) else ""
            if not url.startswith(("http://", "https://")):
                continue

            server = str(stream.get("server") or source_label)
            # Vyla candidates may expose language directly or via audioLanguage.
            language = (
                stream.get("language")
                or stream.get("audioLanguage")
                or stream.get("lang")
            )
            language_name = (
                stream.get("languageName")
                or stream.get("language_name")
                or stream.get("audioLanguage")
                or language
            )
            audio_languages = (
                stream.get("audioLanguages")
                or stream.get("audio_languages")
                or stream.get("languages")
                or []
            )
            if not isinstance(audio_languages, list):
                audio_languages = [audio_languages] if audio_languages else []

            headers = stream.get("headers")
            if not isinstance(headers, dict):
                headers = stream.get("request_headers")
            if not isinstance(headers, dict):
                headers = {}
            # Keep upstream provider proxy URLs distinct from proxies owned by
            # a resolver. VYLA must only forward URLs the source itself supplied.
            provider_proxy_url = (
                stream.get("provider_proxy_url") or stream.get("proxy_url")
                or stream.get("proxyUrl") or stream.get("playback_proxy_url")
            )
            resolver_proxy_url = stream.get("resolver_proxy_url")

            quality = infer_quality(
                stream.get("quality"),
                stream.get("resolution"),
                stream.get("height"),
                server,
                stream.get("label"),
                stream.get("name"),
                url,
            )
            media_type = stream.get("type")
            if not media_type:
                media_type = (
                    "hls" if re.search(r"\.m3u8(?:[?#]|$)", url, re.I)
                    else "file" if re.search(r"\.(?:mp4|mkv|webm)(?:[?#]|$)", url, re.I)
                    else None
                )

            link: dict[str, Any] = {
                "url": url,
                "type": media_type,
                "quality": quality,
                "lang": language,
                "langName": language_name,
                "multiLangs": audio_languages,
                "audioTracks": (
                    stream.get("audioTracks")
                    or stream.get("audio_tracks")
                    or []
                ),
                "subtitles": stream.get("subtitles") or [],
                "request_headers": headers,
                **({"proxy_url": provider_proxy_url, "provider_proxy_url": provider_proxy_url}
                   if isinstance(provider_proxy_url, str) and provider_proxy_url.strip() else {}),
                **({"resolver_proxy_url": resolver_proxy_url}
                   if isinstance(resolver_proxy_url, str) and resolver_proxy_url.strip() else {}),
                "requires_proxy": bool(stream.get("requires_proxy") or stream.get("proxy_required")),
                "source_provider": source_key,
                "source_provider_name": server,
                "source_provider_names": [server],
            }

            # Keep Vyla-specific metadata additive. In particular, subtitle
            # language hints are not fabricated into playable subtitle tracks.
            for field in (
                "languageSource",
                "subtitleSource",
                "subtitleLanguages",
                "subtitle_languages",
                "direct",
                "skipProxy",
                "codec",
                "bitrate",
                "size",
            ):
                if field in stream:
                    link[field] = stream[field]

            links.append({key: value for key, value in link.items() if value not in (None, "")})

        events.append({
            "type": "result",
            "result": {
                "id": f"vyla-{source_key}",
                "upstreamId": source_key,
                "resolveEngine": "vyla-sdk",
                "engineTag": "VYLA_SDK",
                "label": source_label,
                "success": bool(source_result.get("success") and links),
                "error": source_result.get("error") if not links else None,
                "links": links,
                "metadata": {
                    "adapter": "external-vyla-sdk",
                    "provider": "vyla-sdk",
                    "provider_source": source_key,
                    "provider_label": source_label,
                    "duration_ms": source_result.get("durationMs"),
                    "reported_success": bool(source_result.get("success")),
                    "reported_stream_count": len(streams),
                },
            },
        })

    events.append({"type": "done", "total": len(events)})
    return events


async def fetch_vyla_sources(request: SourceRequest) -> dict[str, Any]:
    """Fetch all enabled Vyla SDK sources for a movie or TV episode."""
    base_url = os.getenv(
        "VYLA_BASE_URL", "https://lumina-source-3.onrender.com"
    ).rstrip("/")

    if request.media_type == "tv":
        path = (
            f"/api/v1/streams/tv/{quote(request.tmdb_id, safe='')}/"
            f"{request.season}/{request.episode}"
        )
    else:
        path = f"/api/v1/streams/movie/{quote(request.tmdb_id, safe='')}"

    endpoint = base_url + path
    # Environment values take precedence. Defaults apply only when a variable
    # is unset or blank; do not silently clamp a configured timeout.
    connect_timeout = float(os.getenv("VYLA_CONNECT_TIMEOUT_SECONDS") or "8")
    read_timeout = float(os.getenv("VYLA_TIMEOUT_SECONDS") or "45")
    if connect_timeout <= 0 or read_timeout <= 0:
        raise ValueError("Vyla timeout environment values must be greater than zero.")
    timeout = httpx.Timeout(
        connect=connect_timeout,
        read=read_timeout,
        write=15,
        pool=15,
    )
    headers = {
        "Accept": "application/json",
        "User-Agent": "Lumina-Media-Source-Aggregator/1.0",
    }
    api_key = os.getenv("VYLA_API_KEY", "").strip()
    if api_key:
        headers["x-api-key"] = api_key

    started = time.perf_counter()
    logger.info(
        "vyla_external_request_started media=%s tmdb=%s season=%s episode=%s endpoint=%s",
        request.media_type, request.tmdb_id, request.season, request.episode, endpoint,
    )

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            response = await client.get(endpoint, headers=headers)
            response.raise_for_status()
            try:
                payload = response.json()
            except ValueError as exc:
                raise RuntimeError(
                    f"Vyla returned non-JSON content (HTTP {response.status_code})."
                ) from exc
    except httpx.TimeoutException as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        raise RuntimeError(
            f"Vyla request timed out after {elapsed_ms}ms ({type(exc).__name__})."
        ) from exc
    except httpx.HTTPStatusError as exc:
        # Do not include request headers or credentials in error messages.
        detail = exc.response.text[:300]
        raise RuntimeError(
            f"Vyla returned HTTP {exc.response.status_code}: {detail}"
        ) from exc
    except httpx.RequestError as exc:
        raise RuntimeError(
            f"Vyla network request failed ({type(exc).__name__}): {exc!r}"
        ) from exc

    if not isinstance(payload, dict):
        raise RuntimeError("Vyla returned an unexpected response; expected a JSON object.")
    if not isinstance(payload.get("results"), list):
        raise RuntimeError(
            "Vyla response did not contain a results array "
            f"(keys={sorted(payload.keys())})."
        )

    events = streams_to_events(payload["results"])
    output = normalize_events(request, events)
    output["upstream"] = "vyla-sdk"
    output["upstream_event_count"] = len(events)
    output["upstream_summary"] = {
        "total_sources": payload.get("totalSources"),
        "successful_sources": payload.get("successfulSources"),
        "failed_sources": payload.get("failedSources"),
        "unique_stream_count": payload.get("uniqueStreamCount"),
    }
    logger.info(
        "vyla_external_resolution_complete media=%s tmdb=%s season=%s episode=%s "
        "duration_ms=%s sources=%s successful=%s variants=%s",
        request.media_type, request.tmdb_id, request.season, request.episode,
        round((time.perf_counter() - started) * 1000),
        payload.get("totalSources"), payload.get("successfulSources"),
        output.get("total_variants", 0),
    )
    return output
