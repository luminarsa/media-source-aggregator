"""Adapter for the isolated movies-x8rr Bun extraction service.

The scraper runtime is deliberately kept outside this FastAPI process. This
adapter translates its stream list into the aggregator's existing resolver
event format, so the public response schema remains unchanged.
"""
import logging
import os
from typing import Any

import httpx

from app.normalizer import normalize_events
from app.schemas import SourceRequest

logger = logging.getLogger("media-source-aggregator.movies_x8rr")


def streams_to_events(streams: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group streams by provider and convert them into normalizer events."""
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        url = stream.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        provider = str(stream.get("provider") or "movies-x8rr")
        provider_name = str(stream.get("providerName") or provider)
        grouped.setdefault((provider, provider_name), []).append(stream)

    events: list[dict[str, Any]] = []
    for (provider, provider_name), items in grouped.items():
        links = []
        for stream in items:
            headers = stream.get("headers")
            link: dict[str, Any] = {
                "url": stream["url"],
                "type": stream.get("type") or "hls",
                "quality": stream.get("quality"),
                "lang": stream.get("language") or stream.get("lang"),
                "langName": stream.get("languageName") or stream.get("langName"),
                "subtitles": stream.get("subtitles") or [],
                "audioTracks": stream.get("audioTracks") or stream.get("audio_tracks") or [],
                "request_headers": headers if isinstance(headers, dict) else {},
                "source_provider": provider,
                "source_provider_name": provider_name,
            }
            links.append({key: value for key, value in link.items() if value not in (None, "")})

        events.append({
            "type": "result",
            "result": {
                "id": f"movies-x8rr-{provider}",
                "upstreamId": provider,
                "resolveEngine": "movies-x8rr",
                "engineTag": "MOVIES_X8RR",
                "label": provider_name,
                "success": bool(links),
                "links": links,
                "metadata": {
                    "adapter": "movies-x8rr",
                    "provider": provider,
                    "provider_name": provider_name,
                    "stream_count": len(links),
                },
            },
        })
    events.append({"type": "done", "total": len(events)})
    return events


async def fetch_movies_x8rr_sources(request: SourceRequest) -> dict[str, Any]:
    """Fetch movie/episode streams from the separately deployed Bun service."""
    base_url = os.getenv("MOVIES_X8RR_BASE_URL", "").strip().rstrip("/")
    if not base_url:
        output = normalize_events(request, [])
        output["upstream"] = "movies-x8rr"
        output["upstream_event_count"] = 0
        output["upstream_disabled"] = True
        return output

    if request.media_type == "tv":
        path = (
            f"/api/stream/tv/{request.tmdb_id}/"
            f"{request.season}/{request.episode}"
        )
    else:
        path = f"/api/stream/movie/{request.tmdb_id}"

    timeout = httpx.Timeout(
        connect=float(os.getenv("MOVIES_X8RR_CONNECT_TIMEOUT_SECONDS", "8")),
        read=float(os.getenv("MOVIES_X8RR_TIMEOUT_SECONDS", "35")),
        write=8,
        pool=8,
    )
    headers = {"Accept": "application/json", "User-Agent": "LuminaMediaSourceAggregator/1.0"}

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            response = await client.get(f"{base_url}{path}", headers=headers)
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning(
            "movies_x8rr_request_failed media=%s tmdb=%s season=%s episode=%s error=%s",
            request.media_type, request.tmdb_id, request.season, request.episode, exc,
        )
        raise RuntimeError(f"movies-x8rr: {exc}") from exc

    streams = payload.get("streams") if isinstance(payload, dict) else None
    if not isinstance(streams, list):
        raise RuntimeError("movies-x8rr returned an unexpected response: missing streams array.")

    events = streams_to_events(streams)
    output = normalize_events(request, events)
    output["upstream"] = "movies-x8rr"
    output["upstream_event_count"] = len(events)
    logger.info(
        "movies_x8rr_resolution_complete media=%s tmdb=%s season=%s episode=%s streams=%s resolvers=%s",
        request.media_type, request.tmdb_id, request.season, request.episode,
        len(streams), output.get("total_resolvers", 0),
    )
    return output
