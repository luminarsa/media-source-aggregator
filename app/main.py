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
from app.normalizer import filter_normalized_result, normalize_events
from app.zxc_client import fetch_zxc_sources
from app.x8rr_client import fetch_x8rr_sources
from app.vyla_client import fetch_vyla_sources
from app.streaming import router as streaming_router

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("media-source-aggregator")

app = FastAPI(
    title=os.getenv("APP_NAME", "Media Source Aggregator"),
    description="TMDB-based multi-resolver source aggregation API.",
    version="0.4.0",
)
app.include_router(streaming_router)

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
    if request.media_type == "tv":
        return f"tv:{request.tmdb_id}:{request.season}:{request.episode}"
    return f"movie:{request.tmdb_id}"


def _lock_for(key: str) -> asyncio.Lock:
    lock = _resolution_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _resolution_locks[key] = lock
    return lock


def _quality_rank(value: object) -> int:
    """Rank common resolution labels numerically; unknown labels remain last."""
    import re
    text = str(value or "").strip().lower().replace(" ", "")
    for token, rank in (("8k", 4320), ("4k", 2160), ("uhd", 2160), ("2k", 1440), ("qhd", 1440), ("fullhd", 1080)):
        if token in text:
            return rank
    match = re.search(r"(?<!\d)(\d{3,4})(?:p)?", text)
    return int(match.group(1)) if match else 0


def _vyla_resolver_priority(resolver: dict) -> int:
    """Give Vyla CNO and HDHub first position without reordering other providers."""
    if str(resolver.get("resolve_engine") or "").lower() != "vyla-sdk":
        return 2
    upstream_id = str(resolver.get("upstream_id") or "").strip().lower()
    if not upstream_id:
        metadata = resolver.get("metadata") or {}
        upstream_id = str(metadata.get("provider_source") or "").strip().lower()
    return {"cno": 0, "hdhub": 1}.get(upstream_id, 2)


def _prioritize_catalogue(catalogue: dict) -> dict:
    """Apply Vyla resolver priority to freshly resolved and cached catalogues."""
    results = [
        filter_normalized_result(item) if isinstance(item, dict) else item
        for item in (catalogue.get("results") or [])
    ]
    catalogue["results"] = results
    results.sort(
        key=lambda resolver: (
            _vyla_resolver_priority(resolver),
            -max(
                (_quality_rank(variant.get("quality")) for variant in resolver.get("variants", [])),
                default=0,
            ),
        )
    )
    prioritized_variants = []
    for resolver in results:
        priority = _vyla_resolver_priority(resolver)
        for variant in resolver.get("variants") or []:
            prioritized_variants.append((priority, variant))
    prioritized_variants.sort(
        key=lambda item: (item[0], -_quality_rank(item[1].get("quality")))
    )
    catalogue["results"] = results
    catalogue["variants"] = [variant for _, variant in prioritized_variants]
    catalogue["total_resolvers"] = len(results)
    catalogue["successful_resolvers"] = sum(1 for item in results if item.get("success"))
    catalogue["failed_resolvers"] = len(results) - catalogue["successful_resolvers"]
    catalogue["total_variants"] = len(catalogue["variants"])
    catalogue["english_variants"] = sum(
        1 for variant in catalogue["variants"]
        if variant.get("language_code") == "en" or "en" in (variant.get("multi_languages") or [])
    )
    catalogue["variants_with_subtitles"] = sum(
        1 for variant in catalogue["variants"]
        if (variant.get("language_code") == "en" or "en" in (variant.get("multi_languages") or []))
        and variant.get("has_subtitles")
    )
    catalogue["status"] = "empty" if not catalogue["variants"] else (
        "ok" if catalogue["successful_resolvers"] == len(results) else "partial"
    )
    if not catalogue["variants"]:
        catalogue["message"] = (
            "No resolver results were received." if not results
            else "No HLS or DASH streams were returned."
        )
    return catalogue


def _merge_catalogues(catalogues: list[dict]) -> dict:
    """Combine provider catalogues while retaining the existing response schema."""
    results = []
    subtitles = []
    global_subtitles = []
    upstream_event_count = 0
    upstream_names = []

    for catalogue in catalogues:
        results.extend(
            filter_normalized_result(item)
            for item in (catalogue.get("results") or [])
            if isinstance(item, dict)
        )
        subtitles.extend(catalogue.get("subtitles") or [])
        global_subtitles.extend(catalogue.get("global_subtitles") or [])
        upstream_event_count += int(catalogue.get("upstream_event_count") or 0)
        upstream = catalogue.get("upstream")
        if upstream and upstream not in upstream_names:
            upstream_names.append(upstream)

    def dedupe_tracks(tracks):
        output, seen = [], set()
        for track in tracks:
            if not isinstance(track, dict):
                continue
            key = (track.get("url"), track.get("language_code"), track.get("id"))
            if key in seen:
                continue
            seen.add(key)
            output.append(track)
        return output

    subtitles = dedupe_tracks(subtitles)
    global_subtitles = dedupe_tracks(global_subtitles)
    # Sort each resolver's streams and then rank resolvers by their best stream.
    for resolver in results:
        resolver["variants"] = sorted(
            resolver.get("variants") or [],
            key=lambda variant: _quality_rank(variant.get("quality")),
            reverse=True,
        )
    results.sort(
        key=lambda resolver: (
            _vyla_resolver_priority(resolver),
            -max(
                (_quality_rank(variant.get("quality")) for variant in resolver.get("variants", [])),
                default=0,
            ),
        )
    )
    variant_priorities = {}
    variants = []
    for resolver in results:
        priority = _vyla_resolver_priority(resolver)
        for variant in resolver.get("variants") or []:
            variants.append(variant)
            variant_priorities[id(variant)] = priority
    # Also expose one globally ordered stream list while retaining the
    # resolver-nested schema for existing clients.
    variants.sort(
        key=lambda variant: (
            variant_priorities.get(id(variant), 2),
            -_quality_rank(variant.get("quality")),
        )
    )
    english_variants = [
        variant for variant in variants
        if variant.get("language_code") == "en"
        or "en" in (variant.get("multi_languages") or [])
    ]
    english_subtitles = [
        track for track in subtitles if track.get("language_code") == "en"
    ]
    successful = sum(1 for resolver in results if resolver.get("success"))

    return {
        "status": "empty" if not variants else (
            "ok" if successful == len(results) else "partial"
        ),
        "request": catalogues[0].get("request", {}) if catalogues else {},
        "total_resolvers": len(results),
        "successful_resolvers": successful,
        "failed_resolvers": len(results) - successful,
        "total_variants": len(variants),
        "english_variants": len(english_variants),
        "variants_with_subtitles": sum(
            1 for variant in english_variants if variant.get("has_subtitles")
        ),
        "results": results,
        "variants": variants,
        "subtitles": subtitles,
        "global_subtitles": global_subtitles,
        "subtitle_count": len(subtitles),
        "english_subtitles": english_subtitles,
        "message": (
            "No resolver results were received." if not results
            else "No HLS or DASH streams were returned." if not variants
            else None
        ),
        "upstream_done": next(
            (c.get("upstream_done") for c in catalogues if c.get("upstream_done")),
            None,
        ),
        "upstream": "+".join(upstream_names),
        "upstream_event_count": upstream_event_count,
    }


async def _resolve_and_cache(request: SourceRequest, key: str) -> dict:
    started = time.perf_counter()
    # ZXC, X8RR and Vyla are independent external source services.
    # This is deliberately longer than either provider's HTTP read timeout.
    # The upstream clients need time to connect, receive their response, and
    # normalize it before the aggregator's safety deadline is reached.
    # Use the configured deadline as-is. The default is only for an unset or
    # blank environment variable; a configured value must not be capped.
    provider_deadline = float(os.getenv("SOURCE_PROVIDER_TIMEOUT_SECONDS") or "40")
    if provider_deadline <= 0:
        raise ValueError("SOURCE_PROVIDER_TIMEOUT_SECONDS must be greater than zero.")

    async def bounded_fetch(name, fetcher):
        try:
            return await asyncio.wait_for(fetcher(request), timeout=provider_deadline)
        except asyncio.TimeoutError as exc:
            raise RuntimeError(
                f"{name} exceeded the {provider_deadline:g}s source-resolution deadline"
            ) from exc

    # Run both upstreams at the same time. A slow/unresponsive service is
    # isolated at the deadline and cannot hold the whole catalogue open.
    # Existing ZXC and X8RR integrations remain independent and unchanged.
    outcomes = await asyncio.gather(
        bounded_fetch("zxc", fetch_zxc_sources),
        bounded_fetch("movies-x8rr", fetch_x8rr_sources),
        bounded_fetch("vyla-sdk", fetch_vyla_sources),
        return_exceptions=True,
    )
    catalogues = []
    errors = []
    provider_status = []
    for name, outcome in zip(("zxc", "movies-x8rr", "vyla-sdk"), outcomes):
        if isinstance(outcome, Exception):
            error = str(outcome)[:500]
            errors.append(f"{name}: {error}")
            provider_status.append({
                "provider": name,
                "status": "error",
                "error": error,
                "resolver_count": 0,
                "variant_count": 0,
            })
            logger.warning(
                "source_provider_failed provider=%s media=%s tmdb=%s error=%s",
                name, request.media_type, request.tmdb_id, outcome,
            )
        else:
            catalogues.append(outcome)
            provider_results = [
                filter_normalized_result(item)
                for item in (outcome.get("results") or [])
                if isinstance(item, dict)
            ]
            outcome["results"] = provider_results
            provider_variant_count = sum(
                len(item.get("variants") or []) for item in provider_results
            )
            provider_status.append({
                "provider": name,
                "status": "ok" if provider_variant_count else "empty",
                "error": None,
                "resolver_count": len(provider_results),
                "variant_count": provider_variant_count,
                "upstream_summary": outcome.get("upstream_summary"),
            })

    if not catalogues:
        # An upstream outage must not turn the public catalogue endpoint into
        # a 502. Return the normal empty response shape plus provider_status so
        # clients can distinguish "no sources" from an API/server failure.
        catalogues.append(normalize_events(request, []))

    result = _merge_catalogues(catalogues)
    if not result.get("results") and errors:
        result["message"] = (
            "No source providers returned playable streams. "
            + " | ".join(errors)
        )[:1200]
    # Make a failed or empty upstream visible instead of silently returning a
    # seemingly complete catalogue from whichever provider happened to work.
    result["provider_status"] = provider_status
    elapsed_ms = round((time.perf_counter() - started) * 1000)
    if result.get("successful_resolvers", 0) > 0 and result.get("results"):
        await cache.set_value(key, result)
    logger.info(
        "source_resolution_complete media=%s tmdb=%s season=%s episode=%s "
        "duration_ms=%s resolvers=%s successful=%s variants=%s providers=%s failures=%s",
        request.media_type,
        request.tmdb_id,
        request.season,
        request.episode,
        elapsed_ms,
        result.get("total_resolvers", 0),
        result.get("successful_resolvers", 0),
        result.get("total_variants", 0),
        result.get("upstream"),
        len(errors),
    )
    return result


async def _refresh_stale(request: SourceRequest, key: str) -> None:
    lock = _lock_for(key)
    async with lock:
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


async def _get_sources(request: SourceRequest, force_refresh: bool = False) -> dict:
    key = _cache_key(request)

    cached = None if force_refresh else await cache.get_fresh(key)
    if cached is not None:
        logger.info("source_cache_hit media=%s tmdb=%s", request.media_type, request.tmdb_id)
        return _prioritize_catalogue(cached)

    stale = None if force_refresh else await cache.get_stale(key)
    if stale is not None:
        logger.info(
            "source_cache_stale_hit media=%s tmdb=%s; returning stale catalogue and refreshing",
            request.media_type,
            request.tmdb_id,
        )
        _schedule_refresh(request, key)
        return _prioritize_catalogue(stale)

    async with _lock_for(key):
        cached = None if force_refresh else await cache.get_fresh(key)
        if cached is not None:
            logger.info("source_cache_coalesced_hit media=%s tmdb=%s", request.media_type, request.tmdb_id)
            return _prioritize_catalogue(cached)

        token = await cache.acquire_lock(key)
        if token is None:
            wait_started = time.perf_counter()
            lock_wait_seconds = max(
                1.0, min(8.0, float(os.getenv("CACHE_LOCK_WAIT_SECONDS", "4")))
            )
            while time.perf_counter() - wait_started < lock_wait_seconds:
                await asyncio.sleep(0.2)
                cached = None if force_refresh else await cache.get_fresh(key)
                if cached is not None:
                    logger.info("source_cache_distributed_coalesced_hit media=%s tmdb=%s", request.media_type, request.tmdb_id)
                    return _prioritize_catalogue(cached)

            # Reuse a stale catalogue rather than making a user wait behind a
            # different worker's upstream race. If there is no stale value,
            # proceed with this request instead of blocking for 100 seconds.
            stale = None if force_refresh else await cache.get_stale(key)
            if stale is not None:
                logger.info(
                    "source_cache_lock_wait_stale_hit media=%s tmdb=%s waited_ms=%s",
                    request.media_type, request.tmdb_id,
                    round((time.perf_counter() - wait_started) * 1000),
                )
                return _prioritize_catalogue(stale)
            logger.warning(
                "source_cache_lock_wait_expired media=%s tmdb=%s waited_ms=%s; resolving without distributed lock",
                request.media_type, request.tmdb_id,
                round((time.perf_counter() - wait_started) * 1000),
            )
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
async def movie_sources(tmdb_id: str, refresh: bool = Query(default=False)):
    try:
        request = SourceRequest(tmdbId=tmdb_id, mediaType="movie")
        request.validate_media_coordinates()
        return await _get_sources(request, force_refresh=refresh)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        logger.exception("Source movie request failed")
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/sources/tv/{tmdb_id}/{season}/{episode}")
async def tv_sources(tmdb_id: str, season: int, episode: int, refresh: bool = Query(default=False)):
    try:
        request = SourceRequest(
            tmdbId=tmdb_id, mediaType="tv", season=season, episode=episode
        )
        request.validate_media_coordinates()
        return await _get_sources(request, force_refresh=refresh)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        logger.exception("Source TV request failed")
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
