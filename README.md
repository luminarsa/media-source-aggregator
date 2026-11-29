# Media Source Aggregator

FastAPI service that accepts TMDB movie or TV episode identifiers, calls the configured ZXC race endpoint, consumes its NDJSON resolver events, and returns a structured JSON source catalogue. Resolver boundaries, variants, audio tracks, subtitles, and original provider metadata are preserved.

## Render deployment

- Build: `pip install -r requirements.txt`
- Start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Health check: `/health`

Environment variables:

- `ZXC_RACE_URL`: race endpoint (defaults to `https://zxcstream-mirror.ai.studio/api/goat/race`)
- `ZXC_BASE_URL`: ZXC origin for relative proxy paths (defaults to `https://zxcstream-mirror.ai.studio`)
- `ZXC_COOKIE`: optional server-side cookie; configure only as a Render secret and never commit it.
- `ZXC_API_TOKEN`: optional bearer token if the upstream is configured to use one.

## Live endpoints

- `GET /api/sources/movie/{tmdb_id}`
- `GET /api/sources/tv/{tmdb_id}/{season}/{episode}`

Examples: `/api/sources/movie/128`, `/api/sources/tv/66732/1/1`.

## Response design

Each resolver remains a separate entry in `results`. Every video `variant` keeps its original `url` and adds `url_details`:

- `original_url`: exact URL string returned by the resolver.
- `proxy_url`: absolute ZXC proxy URL when the source is a ZXC proxy path.
- `upstream_url`: decoded HTTP(S) URL only for the recognized ZXC `/api/stream/proxy` route with a valid `url` parameter.
- `playback_candidates`: ordered candidate objects. A recognized ZXC proxy yields direct upstream first and ZXC proxy second. The player must test candidates; the scraper does not claim they are playable.
- `url_kind`: `zxc_proxy`, `direct`, `unknown`, or `missing`.

Subtitle and audio-track URLs receive the same enrichment. Original provider URL fields are never overwritten. Language codes and resolver capability summaries are additive. Response counters include total variants, English variants, and variants carrying subtitles.

## Race subtitle and multi-audio handling

The race stream can emit subtitle information in two places: inside an individual resolver result and in a separate `type: "subtitles"` event after the resolver events. Variant-specific tracks, variant-level `resolver_subtitles`, and resolver-wide `subtitles` are merged into each variant's `available_subtitles` without discarding their origin. Global `type: "subtitles"` events remain independent in `global_subtitles` and are included in the combined top-level `subtitles` collection, so the player can pair an external track with any playable video variant without falsely attributing it to a resolver. Tracks retain their origin and URL details, and distinct files for the same language are preserved.

Multi-audio data can appear through separate language-specific entries in `links` / `sources`, through `multiLangs`, and through `dubs`. The normalizer retains these structures and uses them when deriving resolver language capabilities. It does not infer that a single `lang` value describes every audio option in a multi-audio master.

## Playback contract

The scraper deliberately does not probe every media URL. Signed URLs can expire, require headers, or only work through their proxy; probing every URL during aggregation would add latency and consume provider bandwidth. The player should perform bounded concurrent health checks and rank sources using actual playback results.

For adaptive playback, use the HLS master playlist's rendition information where available. A source's advertised `quality` label is metadata, not proof of a separate rendition. In-place bitrate changes within one compatible HLS stream can be seamless; switching between unrelated resolver URLs requires separate compatibility and timeline handling.

## Utilities

- `GET /`, `GET /health`, `GET /docs`
- `GET /api/sources/demo/movie/128`
- `GET /api/sources/demo/tv/66732?season=1&episode=1`
- `POST /api/sources/normalize`
- `POST /api/sources/ingest-ndjson?tmdbId=128&mediaType=movie`

Run tests with `pytest`.
