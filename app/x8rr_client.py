"""HTTP adapter for the separately deployed movies-x8rr scraper."""
import logging
import json
import time
import os
import re
from typing import Any
from urllib.parse import quote

import httpx

from app.normalizer import infer_quality, normalize_events
from app.schemas import SourceRequest

logger = logging.getLogger("media-source-aggregator.x8rr")


def streams_to_events(streams: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert x8rr's {streams:[...]} payload into the aggregator event format."""
    # One resolver per upstream provider; providerName is a stream label.
    grouped: dict[str, list[dict[str, Any]]] = {}
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        raw_url = stream.get("url")
        url = raw_url.strip() if isinstance(raw_url, str) else ""
        if not url.startswith(("http://", "https://")):
            continue
        provider = str(stream.get("provider") or "movies-x8rr")
        grouped.setdefault(provider, []).append(stream)

    events: list[dict[str, Any]] = []
    for provider, items in grouped.items():
        provider_name = str(items[0].get("providerName") or provider)
        links_by_identity: dict[tuple[str, str], dict[str, Any]] = {}
        for stream in items:
            raw_url = stream.get("url")
            url = raw_url.strip() if isinstance(raw_url, str) else ""
            if not url.startswith(("http://", "https://")):
                continue
            provider_variant_name = str(stream.get("providerName") or provider_name)
            # Explicit fields first, then filename/path and provider labels.
            quality = infer_quality(
                stream.get("quality"), stream.get("resolution"), stream.get("height"),
                stream.get("videoQuality"), stream.get("video_quality"),
                stream.get("label"), stream.get("name"), stream.get("title"),
                (stream.get("metadata") or {}).get("label")
                    if isinstance(stream.get("metadata"), dict) else None,
                url, provider_variant_name,
            )

            # Some X8RR variants encode the audio language in providerName:
            # "VidZee English", "VidRock Lyra (Hindi)", etc.
            language = stream.get("language") or stream.get("lang")
            language_name = stream.get("languageName") or stream.get("langName")
            if not language:
                suffix = re.search(r"(?:\(([^()]*)\)|\b(English|Hindi|Telugu|Tamil|Kannada|Malayalam|Bengali|Arabic|Spanish|French)\s*$)", provider_variant_name, re.IGNORECASE)
                if suffix:
                    language_name = (suffix.group(1) or suffix.group(2)).strip()
                    language = language_name

            headers = stream.get("headers") if isinstance(stream.get("headers"), dict) else {}
            provider_proxy_url = (
                stream.get("provider_proxy_url") or stream.get("proxy_url")
                or stream.get("proxyUrl") or stream.get("playback_proxy_url")
                or stream.get("resolver_proxy_url")
            )
            link = {
                "url": url,
                **({"provider_proxy_url": provider_proxy_url, "proxy_url": provider_proxy_url}
                   if isinstance(provider_proxy_url, str) and provider_proxy_url.strip() else {}),
                "requires_proxy": bool(stream.get("requires_proxy") or stream.get("proxy_required")),
                "type": stream.get("type") or ("file" if re.search(r"\.(?:mp4|mkv|webm)(?:[?#]|$)", url, re.IGNORECASE) else "hls"),
                "quality": quality,
                "lang": language,
                "langName": language_name,
                "multiLangs": stream.get("multiLangs") or stream.get("multi_languages") or [],
                "subtitles": stream.get("subtitles") or [],
                "audioTracks": stream.get("audioTracks") or stream.get("audio_tracks") or [],
                "request_headers": headers,
                "source_provider": provider,
                "source_provider_name": provider_variant_name,
                "source_provider_names": [provider_variant_name],
            }
            identity = (url, json.dumps(headers, sort_keys=True, separators=(",", ":")))
            existing = links_by_identity.get(identity)
            if existing is None:
                links_by_identity[identity] = {
                    key: value for key, value in link.items() if value not in (None, "")
                }
            else:
                names = existing.setdefault("source_provider_names", [])
                if provider_variant_name not in names:
                    names.append(provider_variant_name)
                languages = existing.setdefault("multiLangs", [])
                for candidate in (language, language_name, *link["multiLangs"]):
                    if candidate and candidate not in languages:
                        languages.append(candidate)
                if not existing.get("lang") and language:
                    existing["lang"] = language
                if not existing.get("langName") and language_name:
                    existing["langName"] = language_name
                if not existing.get("quality") and quality:
                    existing["quality"] = quality
                if not existing.get("subtitles") and link["subtitles"]:
                    existing["subtitles"] = link["subtitles"]
                if not existing.get("audioTracks") and link["audioTracks"]:
                    existing["audioTracks"] = link["audioTracks"]
        links = list(links_by_identity.values())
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
                    "provider_names": list(dict.fromkeys(str(item.get("providerName") or provider) for item in items)),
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
        connect=float(os.getenv("MOVIES_X8RR_CONNECT_TIMEOUT_SECONDS", "8")),
        # Keep the upstream request bounded, but leave enough time for a
        # Render cold start and response transfer. main.py applies a slightly
        # larger overall provider deadline as the final safety boundary.
        read=min(45.0, max(8.0, float(os.getenv("MOVIES_X8RR_TIMEOUT_SECONDS", "28")))),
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
    # Accept the documented {streams:[...]} contract and common wrappers
    # returned by adapters without silently discarding otherwise valid data.
    streams = payload.get("streams")
    if streams is None and isinstance(payload.get("data"), dict):
        streams = payload["data"].get("streams")
    if not isinstance(streams, list):
        raise RuntimeError(
            "x8rr response did not contain a streams array "
            f"(keys={sorted(payload.keys())})."
        )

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
