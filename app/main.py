import os
import logging
from typing import Literal
from fastapi import Body, FastAPI, HTTPException, Query
from app.schemas import IngestRequest, SourceRequest
from app.ndjson import parse_ndjson
from app.normalizer import normalize_events

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("media-source-aggregator")

app = FastAPI(
    title=os.getenv("APP_NAME", "Media Source Aggregator"),
    description="TMDB-based source aggregation API with NDJSON ingestion and resolver-preserving normalization.",
    version="0.1.0",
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
    """Normalize a supplied NDJSON response body; useful for integration testing."""
    try:
        payload = SourceRequest(
            tmdbId=tmdbId, mediaType=mediaType, season=season, episode=episode
        )
        payload.validate_media_coordinates()
        events = parse_ndjson(raw_body)
        return normalize_events(payload, events)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/sources/demo/{media_type}/{tmdb_id}")
def demo(media_type: str, tmdb_id: str, season: int | None = None, episode: int | None = None):
    """Safe demo fixture showing the response contract without fetching media."""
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
                {"quality": "1080p", "type": "hls", "lang": "en", "langName": "English",
                 "subtitles": [{"language": "en", "label": "English"}]},
                {"quality": "720p", "type": "hls", "lang": "en", "langName": "English"}
            ],
            "subtitles": [{"language": "en", "label": "English", "default": True}],
            "dubs": [{"language": "en", "label": "English"}]
        }},
        {"type": "result", "result": {
            "id": "demo-resolver-b", "upstreamId": "demo-b",
            "resolveEngine": "demo-engine", "engineTag": "DEMO",
            "label": "Demo resolver unavailable", "success": False,
            "error": "This is a demonstration failure; no upstream was contacted."
        }},
        {"type": "done", "total": 2}
    ]
    return normalize_events(request, events)
