# Media Source Aggregator

FastAPI service that resolves movie and TV source variants from the configured ZXC race endpoint using TMDB IDs.

## Endpoints

- `GET /health`
- `GET /api/sources/movie/{tmdb_id}`
- `GET /api/sources/tv/{tmdb_id}/{season}/{episode}`
- `POST /api/sources/normalize` — normalize already-parsed race events
- `POST /api/sources/ingest-ndjson` — normalize a raw NDJSON response body
- `GET /docs` — interactive API documentation

## Configuration

Copy `.env.example` and configure:

- `ZXC_BASE_URL` — ZXC site origin used to resolve relative proxy URLs.
- `ZXC_RACE_URL` — race endpoint.
- `ZXC_COOKIE` — optional session cookie, if required by the upstream.
- `ZXC_API_TOKEN` — optional bearer token.

## Normalized response

Each resolver result retains its identity, variants, audio/dub information, and resolver-provided subtitles.

The normalizer also handles the separate terminal `type: "subtitles"` event emitted by the race stream. These tracks are returned in top-level `global_subtitles` and included in the combined top-level `subtitles` collection. Tracks retain their origin and URL details; distinct subtitle files for the same language are not collapsed.

Each variant includes:

- `language` and `language_code` for its selected audio/source entry.
- `multi_languages` for multi-audio sources advertising several languages.
- `audio_tracks` when the resolver returns explicit audio-track objects.
- `subtitles` for variant-specific subtitle tracks.
- `resolver_subtitles` and `available_subtitles` for subtitles supplied at resolver level.
- `url_details` with the original URL, unwrapped upstream URL (when the ZXC proxy wraps one), and direct/proxy playback candidates.

Resolver `dubs` are retained and included when deriving available language capabilities. The API does not probe or claim that every returned URL is playable; source health checks and player-side selection are separate stages.

## Local development

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload
pytest -q
```
