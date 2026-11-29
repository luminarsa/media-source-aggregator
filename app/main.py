import os
import logging
from typing import Literal

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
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
        return await fetch_zxc_sources(request)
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
        return await fetch_zxc_sources(request)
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
