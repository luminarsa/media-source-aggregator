# Media Source Aggregator

FastAPI service that accepts TMDB movie or TV episode identifiers, calls the configured ZXC race endpoint, reads its NDJSON result stream, and returns a normalized JSON catalogue. Each resolver remains a separate result; its quality variants, audio tracks and subtitles remain nested under it.

## Render deployment

Create a Render Blueprint from this repository, or a Python web service:

- Build: `pip install -r requirements.txt`
- Start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Health check: `/health`

Set these Render environment variables if required:

- `ZXC_RACE_URL`: defaults to `https://zxcstream-mirror.ai.studio/api/goat/race`
- `ZXC_COOKIE`: optional server-side cookie string, only if the ZXC endpoint requires it. Add it as a Render secret; never commit it.
- `ZXC_API_TOKEN`: optional bearer token if configured by the ZXC server.

## Live endpoints

- `GET /api/sources/movie/{tmdb_id}`
- `GET /api/sources/tv/{tmdb_id}/{season}/{episode}`

Examples:

- `/api/sources/movie/128`
- `/api/sources/tv/66732/1/1`

## Utilities

- `GET /` — service information
- `GET /health` — health check
- `GET /docs` — interactive API docs
- `GET /api/sources/demo/movie/128` — offline response fixture
- `GET /api/sources/demo/tv/66732?season=1&episode=1` — offline TV fixture
- `POST /api/sources/normalize` — normalize JSON events
- `POST /api/sources/ingest-ndjson?tmdbId=128&mediaType=movie` — normalize raw NDJSON

The live client streams the response from ZXC and collects all NDJSON events before returning JSON. It does not use browser automation or scrape the player page. If ZXC requires a browser session credential, configure it privately in Render.

## Playback note

The response preserves stream and subtitle URLs as returned by ZXC. HLS master playlists can expose their own quality levels; the aggregator does not download or rewrite the media.
