"""HTTP adapter for the separately deployed movies-x8rr scraper."""
import logging
import time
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
            # X8RR often encodes quality in the HLS path (for example /720/
            # or /hls_mps/.../480/) rather than in an explicit quality field.
            import re
            quality = stream.get("quality") or stream.get("resolution") or stream.get("height")
            if quality is None:
                match = re.search(r"/(4320|2160|1440|1080|720|576|540|480|360|240)(?:p)?/", stream["url"], re.IGNORECASE)
                quality = f"{match.group(1)}p" if match else None

            # Some X8RR variants encode the audio language in providerName:
            # "VidZee English", "VidRock Lyra (Hindi)", etc.
            import re
            language = stream.get("language") or stream.get("lang")
            language_name = stream.get("languageName") or stream.get("langName")
            if not language:
                suffix = re.search(r"(?:\\(([^()]*)\\)|\\b(English|Hindi|Telugu|Tamil|Kannada|Malayalam|Bengali|Arabic|Spanish|French)\\s*$)", provider_name, re.IGNORECASE)
                if suffix:
                    language_name = (suffix.group(1) or suffix.group(2)).strip()
                    language = language_name

            link = {
                "url": stream["url"],
                "type": stream.get("type") or "hls",
                "quality": quality,
                "lang": language,
                "langName": language_name,
                "subtitles": stream.get("subtitles") or [],
                "audioTracks": stream.get("audioTracks") or stream.get("audio_tracks") or [],
                # Keep the exact per-stream headers for playback requests.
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
    timeout = httpx.Timeout(
        connect=float(os.getenv("MOVIES_X8RR_CONNECT_TIMEOUT_SECONDS", "30")),
        read=float(os.getenv("MOVIES_X8RR_TIMEOUT_SECONDS", "90")),
        write=15,
        pool=15,
    )
    started = time.perf_counter()
    logger.info(
        "x8rr_external_request_started media=%s tmdb=%s season=%s episode=%s endpoint=%s read_timeout=%ss",
        request.media_type, request.tmdb_id, request.season, request.episode,
        endpoint, timeout.read,
    )

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            response = await client.get(endpoint, headers={
                "Accept": "application/json",
                "User-Agent": "Lumina-Media-Source-Aggregator/1.0",
            })
            elapsed_ms = round((time.perf_counter() - started) * 1000)
            logger.info(
                "x8rr_external_http_response status=%s elapsed_ms=%s content_type=%s bytes=%s endpoint=%s",
                response.status_code, elapsed_ms, response.headers.get("content-type"),
                len(response.content), endpoint,
            )
            response.raise_for_status()
            try:
                payload = response.json()
            except ValueError as exc:
                preview = response.text[:300].replace("\\n", " ")
                raise RuntimeError(
                    f"x8rr returned non-JSON content (HTTP {response.status_code}, "
                    f"content-type={response.headers.get('content-type')!r}, body={preview!r})"
                ) from exc
    except httpx.TimeoutException as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        logger.warning(
            "x8rr_external_timeout exception=%s elapsed_ms=%s endpoint=%s detail=%r",
            type(exc).__name__, elapsed_ms, endpoint, exc,
        )
        raise RuntimeError(
            f"x8rr request timed out after {elapsed_ms}ms ({type(exc).__name__}); "
            f"endpoint={endpoint}; read_timeout={timeout.read}s"
        ) from exc
    except httpx.HTTPStatusError as exc:
        detail = exc.response.text[:500]
        raise RuntimeError(f"x8rr returned HTTP {exc.response.status_code}: {detail}") from exc
    except httpx.RequestError as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        logger.warning(
            "x8rr_external_request_error exception=%s elapsed_ms=%s endpoint=%s detail=%r",
            type(exc).__name__, elapsed_ms, endpoint, exc,
        )
        raise RuntimeError(
            f"x8rr network request failed ({type(exc).__name__}) after {elapsed_ms}ms: {exc!r}"
        ) from exc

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
