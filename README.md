# Media Source Aggregator

FastAPI service for accepting TMDB movie/TV identifiers and preserving multi-resolver source responses in a consistent JSON format.

## Deploy on Render

This repository includes `render.yaml`. Create a new **Blueprint** in Render and select this repository, or create a Python web service with:

- Build: `pip install -r requirements.txt`
- Start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Health check: `/health`

## Endpoints

- `GET /` — service information
- `GET /health` — health check
- `GET /docs` — interactive API documentation
- `GET /api/sources/demo/movie/128` — safe sample movie response
- `GET /api/sources/demo/tv/66732?season=1&episode=1` — safe sample TV response
- `POST /api/sources/normalize` — normalize JSON event arrays
- `POST /api/sources/ingest-ndjson` — normalize a supplied NDJSON body

The normalizer keeps each resolver as its own result and its quality/audio/subtitle variants nested beneath it. Failed resolver records are retained.

## Live upstream integration

Live source fetching is intentionally not enabled in this initial scaffold. Configure and enable an upstream adapter only after confirming that the operator is authorized to access and redistribute the returned streams. Do not place browser session cookies or personal credentials in source code or commit them to Git.
