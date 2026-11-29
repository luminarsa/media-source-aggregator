import os
import httpx
from typing import Any
from app.ndjson import parse_ndjson
from app.normalizer import normalize_events
from app.schemas import SourceRequest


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


async def fetch_zxc_sources(request: SourceRequest) -> dict[str, Any]:
    endpoint = os.getenv("ZXC_RACE_URL", "https://zxcstream-mirror.ai.studio/api/goat/race")
    timeout = httpx.Timeout(connect=15, read=90, write=20, pool=15)
    headers = {"Accept": "application/x-ndjson, application/json",
               "Content-Type": "application/json", "User-Agent": "MediaSourceAggregator/0.2",
               "Origin": "https://zxcstream-mirror.ai.studio",
               "Referer": "https://zxcstream-mirror.ai.studio/"}
    if os.getenv("ZXC_COOKIE"):
        headers["Cookie"] = os.environ["ZXC_COOKIE"]
    if os.getenv("ZXC_API_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['ZXC_API_TOKEN']}"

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
                    if line.strip():
                        lines.append(line)
        events = parse_ndjson("\n".join(lines))
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Could not reach ZXC race endpoint: {exc}") from exc
    except ValueError as exc:
        raise RuntimeError(f"ZXC returned invalid NDJSON: {exc}") from exc

    output = normalize_events(request, events)
    output["upstream"] = "zxc"
    output["upstream_event_count"] = len(events)
    return output
