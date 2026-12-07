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


async def fetch_zxc_sources(request: SourceRequest) -> dict[str, Any]:
    endpoint = os.getenv("ZXC_RACE_URL", "https://zxcstream-mirror.ai.studio/api/goat/race")
    timeout = httpx.Timeout(connect=15, read=90, write=20, pool=15)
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

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            async with client.stream("POST", endpoint, json=_race_payload(request), headers=headers) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    raise RuntimeError(f"ZXC returned HTTP {response.status_code}: {body[:400]}")
                content_type = response.headers.get("content-type", "")
                if "ndjson" not in content_type and "json" not in content_type:
                    raise RuntimeError(f"Unexpected ZXC content type: {content_type or 'missing'}")
                lines = []
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    lines.append(line)
                    elapsed_ms = round((time.perf_counter() - request_started) * 1000)
                    if not first_result_logged:
                        try:
                            event = json.loads(line)
                            event_type = str(event.get("type", event.get("event", ""))).lower()
                            if event_type in {"result", "source", "resolver"}:
                                first_result_logged = True
                                logger.info(
                                    "zxc_first_resolver_event media=%s tmdb=%s elapsed_ms=%s",
                                    request.media_type, request.tmdb_id, elapsed_ms,
                                )
                        except (json.JSONDecodeError, AttributeError, TypeError):
                            pass
                    if not first_source_logged and _is_source_event(line):
                        first_source_logged = True
                        logger.info(
                            "zxc_first_successful_source_event media=%s tmdb=%s elapsed_ms=%s",
                            request.media_type, request.tmdb_id, elapsed_ms,
                        )
        events = parse_ndjson("\n".join(lines))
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

    output = normalize_events(request, events)
    output["upstream"] = "zxc"
    output["upstream_event_count"] = len(events)
    logger.info(
        "zxc_race_finished media=%s tmdb=%s elapsed_ms=%s events=%s first_source_seen=%s",
        request.media_type,
        request.tmdb_id,
        round((time.perf_counter() - request_started) * 1000),
        len(events),
        first_source_logged,
    )
    return output
