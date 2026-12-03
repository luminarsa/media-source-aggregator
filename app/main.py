import asyncio
import logging
import os
import time
from typing import Literal

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from app import cache
from app.schemas import IngestRequest, SourceRequest
from app.ndjson import parse_ndjson
from app.normalizer import normalize_events
from app.zxc_client import fetch_zxc_sources

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("media-source-aggregator")

app = FastAPI(
    title=os.getenv("APP_NAME", "Media Source Aggregator"),
    description="TMDB-based multi-resolver source aggregation API.",
    version="0.3.0",
)

# The standalone player is hosted on a different Render origin. Allow its
# browser GET requests to the catalogue API; origins can be restricted in
# Render with CORS_ALLOW_ORIGINS as a comma-separated list.
cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ALLOW_ORIGINS", "*").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

# Per-process request coalescing complements the Redis lock. This prevents
# duplicate upstream races even when Redis is not configured.
_resolution_locks: dict[str, asyncio.Lock] = {}
_background_refreshes: set[asyncio.Task] = set()


def _cache_key(request: SourceRequest) -> str:
    # TMDB coordinates are the canonical identity. Titles/date metadata can
    # differ between callers but must not fragment the same movie/episode cache.
    if request.media_type == "tv":
        return f"tv:{request.tmdb_id}:{request.season}:{request.episode}"
    return f"movie:{request.tmdb_id}"


def _lock_for(key: str) -> asyncio.Lock:
    lock = _resolution_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _resolution_locks[key] = lock
    return lock


async def _resolve_and_cache(request: SourceRequest, key: str) -> dict:
    started = time.perf_counter()
    result = await fetch_zxc_sources(request)
    elapsed_ms = round((time.perf_counter() - started) * 1000)
    # Avoid caching empty/error catalogues: a short-lived provider outage
    # should not poison the cache for otherwise valid content.
    if result.get("successful_resolvers", 0) > 0 and result.get("results"):
        await cache.set_value(key, result)
    logger.info(
        "source_resolution_complete media=%s tmdb=%s season=%s episode=%s "
        "duration_ms=%s resolvers=%s successful=%s variants=%s",
        request.media_type,
        request.tmdb_id,
        request.season,
        request.episode,
        elapsed_ms,
        result.get("total_resolvers", 0),
        result.get("successful_resolvers", 0),
        result.get("total_variants", 0),
    )
    return result


async def _refresh_stale(request: SourceRequest, key: str) -> None:
    """Refresh an expired-but-retained catalogue without delaying its caller."""
    lock = _lock_for(key)
    async with lock:
        # Another request may already have refreshed this entry.
        if await cache.get_fresh(key) is not None:
            return
        token = await cache.acquire_lock(key)
        if token is None:
            return
        try:
            await _resolve_and_cache(request, key)
        except Exception:
            logger.exception(
                "background_source_refresh_failed media=%s tmdb=%s",
                request.media_type,
                request.tmdb_id,
            )
        finally:
            await cache.release_lock(key, token)


def _schedule_refresh(request: SourceRequest, key: str) -> None:
    task = asyncio.create_task(_refresh_stale(request, key))
    _background_refreshes.add(task)
    task.add_done_callback(_background_refreshes.discard)


async def _get_sources(request: SourceRequest) -> dict:
    key = _cache_key(request)

    cached = await cache.get_fresh(key)
    if cached is not None:
        logger.info("source_cache_hit media=%s tmdb=%s", request.media_type, request.tmdb_id)
        return cached

    stale = await cache.get_stale(key)
    if stale is not None:
        logger.info(
            "source_cache_stale_hit media=%s tmdb=%s; returning stale catalogue and refreshing",
            request.media_type,
            request.tmdb_id,
        )
        _schedule_refresh(request, key)
        return stale

    # A local lock coalesces concurrent requests in this worker. Recheck the
    # cache after acquiring it because the previous waiter may have populated it.
    async with _lock_for(key):
        cached = await cache.get_fresh(key)
        if cached is not None:
            logger.info("source_cache_coalesced_hit media=%s tmdb=%s", request.media_type, request.tmdb_id)
            return cached

        token = await cache.acquire_lock(key)
        if token is None:
            # Another Render instance is resolving the same item. Wait briefly
            # for its result rather than launching another expensive resolver race.
            wait_started = time.perf_counter()
            while time.perf_counter() - wait_started < 100:
                await asyncio.sleep(0.25)
                cached = await cache.get_fresh(key)
                if cached is not None:
                    logger.info("source_cache_distributed_coalesced_hit media=%s tmdb=%s", request.media_type, request.tmdb_id)
                    return cached
            # If the other worker is still resolving, proceed rather than
            # leaving this playback request blocked indefinitely.
            token = None

        try:
            return await _resolve_and_cache(request, key)
        finally:
            await cache.release_lock(key, token)


@app.get("/")
def root():
    return {
        "name": app.title,
        "version": app.version,
        "status": "running",
        "docs": "/docs",
        "health": "/health",
    }


@app.get("/health")
def health():
    return {"status": "healthy", "service": "media-source-aggregator"}


@app.post("/api/sources/normalize")
def normalize(payload: IngestRequest):
    try:
        payload.request.validate_media_coordinates()
        return normalize_events(payload.request, payload.events)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/sources/ingest-ndjson")
def ingest_ndjson(
    tmdbId: str = Query(...),
    mediaType: Literal["movie", "tv"] = Query(...),
    raw_body: str = Body(..., media_type="text/plain"),
    season: int | None = Query(default=None),
    episode: int | None = Query(default=None),
):
    try:
        request = SourceRequest(
            tmdbId=tmdbId, mediaType=mediaType, season=season, episode=episode
        )
        request.validate_media_coordinates()
        return normalize_events(request, parse_ndjson(raw_body))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/sources/movie/{tmdb_id}")
async def movie_sources(tmdb_id: str):
    try:
        request = SourceRequest(tmdbId=tmdb_id, mediaType="movie")
        request.validate_media_coordinates()
        return await _get_sources(request)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        logger.exception("ZXC movie source request failed")
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/sources/tv/{tmdb_id}/{season}/{episode}")
async def tv_sources(tmdb_id: str, season: int, episode: int):
    try:
        request = SourceRequest(
            tmdbId=tmdb_id, mediaType="tv", season=season, episode=episode
        )
        request.validate_media_coordinates()
        return await _get_sources(request)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        logger.exception("ZXC TV source request failed")
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/sources/demo/{media_type}/{tmdb_id}")
def demo(media_type: str, tmdb_id: str, season: int | None = None, episode: int | None = None):
    request_data = {"tmdbId": tmdb_id, "mediaType": media_type}
    if season is not None:
        request_data["season"] = season
    if episode is not None:
        request_data["episode"] = episode
    try:
        request = SourceRequest.model_validate(request_data)
        request.validate_media_coordinates()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    events = [
        {"type": "result", "result": {
            "id": "demo-resolver-a", "upstreamId": "demo-a",
            "resolveEngine": "demo-engine", "engineTag": "DEMO",
            "label": "Demo resolver with multiple variants", "success": True,
            "links": [
                {"url": "https://example.invalid/master.m3u8", "quality": "1080p",
                 "type": "hls", "lang": "en", "langName": "English"},
                {"url": "https://example.invalid/720.m3u8", "quality": "720p",
                 "type": "hls", "lang": "en", "langName": "English"}
            ],
            "subtitles": [{"url": "https://example.invalid/en.vtt",
                           "language": "en", "label": "English", "default": True}],
            "dubs": [{"language": "en", "label": "English"}]
        }},
        {"type": "result", "result": {
            "id": "demo-resolver-b", "upstreamId": "demo-b",
            "resolveEngine": "demo-engine", "engineTag": "DEMO",
            "label": "Demo resolver unavailable", "success": False,
            "error": "Demonstration failure; no upstream was contacted."
        }},
        {"type": "done", "total": 2}
    ]
    return normalize_events(request, events)
