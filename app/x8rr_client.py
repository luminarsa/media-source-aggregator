"""HTTP adapter for the separately deployed movies-x8rr scraper."""
import logging
import os
from typing import Any
from urllib.parse import quote

import httpx

from app.normalizer import normalize_events
from app.schemas import SourceRequest

logger = logging.getLogger("media-source-aggregator.x8rr")


def streams_to_events(streams: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert x8rr's {streams:[...]} payload into the aggregator event format."""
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
            link = {
                "url": stream["url"],
                "type": stream.get("type") or "hls",
                "quality": stream.get("quality"),
                "lang": stream.get("language") or stream.get("lang"),
                "langName": stream.get("languageName") or stream.get("langName"),
                "subtitles": stream.get("subtitles") or [],
                "audioTracks": stream.get("audioTracks") or stream.get("audio_tracks") or [],
                # Kept in the normalized variant metadata for the player.
                "request_headers": stream.get("headers") if isinstance(stream.get("headers"), dict) else {},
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
                    "adapter": "external-movies-x8rr",
                    "provider": provider,
                    "provider_name": provider_name,
                    "stream_count": len(links),
                },
            },
        })
    events.append({"type": "done", "total": len(events)})
    return events


async def fetch_x8rr_sources(request: SourceRequest) -> dict[str, Any]:
    """Fetch movie or episode streams from the standalone x8rr Render service."""
    base_url = os.getenv("MOVIES_X8RR_BASE_URL", "https://movies-x8rr.onrender.com").rstrip("/")
    if request.media_type == "tv":
        path = f"/api/stream/tv/{quote(request.tmdb_id, safe='')}/{request.season}/{request.episode}"
    else:
        path = f"/api/stream/movie/{quote(request.tmdb_id, safe='')}"
    endpoint = base_url + path
    timeout = httpx.Timeout(connect=12, read=float(os.getenv("MOVIES_X8RR_TIMEOUT_SECONDS", "40")), write=12, pool=12)

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            response = await client.get(endpoint, headers={
                "Accept": "application/json",
                "User-Agent": "Lumina-Media-Source-Aggregator/1.0",
            })
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPStatusError as exc:
        detail = exc.response.text[:500]
        raise RuntimeError(f"x8rr returned HTTP {exc.response.status_code}: {detail}") from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise RuntimeError(f"Could not fetch valid JSON from x8rr ({endpoint}): {exc}") from exc

    if not isinstance(payload, dict):
        raise RuntimeError("x8rr returned an unexpected response; expected a JSON object.")
    if payload.get("error"):
        raise RuntimeError(f"x8rr scraper error: {payload['error']}")
    streams = payload.get("streams")
    if not isinstance(streams, list):
        raise RuntimeError("x8rr response did not contain a streams array.")

    events = streams_to_events(streams)
    output = normalize_events(request, events)
    output["upstream"] = "movies-x8rr"
    output["upstream_event_count"] = len(events)
    logger.info(
        "x8rr_external_resolution_complete media=%s tmdb=%s season=%s episode=%s streams=%s resolvers=%s endpoint=%s",
        request.media_type, request.tmdb_id, request.season, request.episode,
        len(streams), output.get("total_resolvers", 0), endpoint,
    )
    return output
