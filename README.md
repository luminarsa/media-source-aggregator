# Media Source Aggregator

FastAPI service that accepts TMDB movie or TV episode identifiers, calls the configured ZXC race endpoint and VidLink, and returns a structured JSON source catalogue. Resolver boundaries, variants, audio tracks, subtitles, and original provider metadata are preserved.

## Render deployment

**This repository is a Python Render Web Service. It is not a Bun service.** FastAPI/Uvicorn is the main application runtime; Bun is installed as a secondary runtime solely to execute the vendored JavaScript `movies-x8rr` worker as a local subprocess.

Use the committed `render.yaml` commands (or the equivalent commands below) so the Python and Bun runtimes are installed in the same service filesystem:

- Runtime: **Python**
- Build command: `bash scripts/render_build.sh`
- Start command: `bash scripts/render_start.sh`
- Health check: `/health`

The build script installs Python requirements and Playwright, installs Bun under `.render/bun` inside the service checkout, then installs the vendored scraper's locked JavaScript dependencies. The start script verifies that exact Bun executable and launches Uvicorn. The Python adapter uses the same project-local Bun path, so it does not depend on Render's `HOME` or an incidental system PATH.

If configuring the Render service manually, set **Runtime = Python** and use those exact build/start commands. Do not create a separate Bun service, and do not use `bun run` as the Render service start command.

Environment variables:

- `ZXC_RACE_URL`: race endpoint (defaults to `https://zxcstream-mirror.ai.studio/api/goat/race`)
- `ZXC_BASE_URL`: ZXC origin for relative proxy paths (defaults to `https://zxcstream-mirror.ai.studio`)
- `ZXC_COOKIE`: optional server-side cookie; configure only as a Render secret and never commit it.
- `ZXC_API_TOKEN`: optional bearer token if the upstream is configured to use one.
- `VIDLINK_TIMEOUT_SECONDS`: VidLink request timeout (defaults to 25 seconds).
- `VIDLINK_IMPERSONATE`: curl-cffi browser profile (defaults to `chrome`).

VidLink is queried server-side using the TMDB ID and the provider's time-limited token format. Its adaptive DASH master is returned as one `dash` variant with the original playlist URL, request headers, proxy requirement, expiry/TTL and playback metadata retained under the variant's `metadata`. Captions are normalized into the existing subtitle fields. The aggregator does not proxy media segments; the player must honor the variant's `metadata.request_headers` when opening a VidLink DASH playlist.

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

The race stream emits video resolver results and subtitle information independently. Subtitle tracks may be embedded in a resolver result or arrive later in a separate `type: "subtitles"` event. The normalizer collects all tracks into the top-level `subtitles`, `global_subtitles`, and `english_subtitles` catalogues. It then pairs the English tracks with every English-capable video variant, regardless of which resolver produced the video or subtitle. English capability includes a variant with `lang: "en"` or an English entry in `multiLangs`. The variant's `available_subtitles` is the selectable English track list; non-English video variants do not receive that list. Original variant-specific and resolver-specific subtitle fields remain preserved separately, and distinct subtitle files for the same language are retained. This applies identically to movie sources and individual TV episode sources.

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

## Source catalogue caching (player-compatible)

The movie and TV source endpoints use a cache-first resolution layer. **The public JSON response shape remains unchanged**: ZXC and VidLink results are represented as separate entries in the existing `results` array, and cache hits, stale-cache hits, and fresh resolver results return the same normalized catalogue structure. No provider-specific top-level response contract is introduced.

Cache identity is based on TMDB coordinates:

- Movie: `movie:{tmdb_id}`
- TV episode: `tv:{tmdb_id}:{season}:{episode}`

When Redis is configured, catalogues are shared across aggregator instances. Defaults:

- Fresh cache lifetime: 300 seconds (`CACHE_TTL_SECONDS`)
- Additional stale-while-revalidate window: 300 seconds (`CACHE_STALE_TTL_SECONDS`)

A fresh hit returns immediately. During the stale window, the existing catalogue is returned immediately while a background refresh runs. Concurrent requests for the same uncached title are coalesced within a worker, and a Redis lock prevents separate Render instances from launching duplicate races for the same title. Empty/failed catalogues are not cached.

### Configure Redis on Render

1. Create a Render Key Value instance (or use a compatible Redis service).
2. Copy its **internal Redis URL**.
3. Add `REDIS_URL` to the aggregator web service environment.
4. Optionally set `CACHE_TTL_SECONDS=300` and `CACHE_STALE_TTL_SECONDS=300`.
5. Redeploy the aggregator.

Without `REDIS_URL`, the service remains functional and uses a small in-process cache. That fallback is not shared between instances and is lost on restart, so Redis is recommended for production.

The short default TTL is intentional: resolver playback URLs can be signed or expire. Do not set long cache lifetimes until the relevant providers' URL expiry behaviour is understood. Stale results are retained only for the additional configured window, and the background refresh replaces them when successful.

### Important cold-cache limitation

The existing endpoint still returns a complete JSON catalogue. To preserve that contract and keep the player untouched, a cold-cache request still waits for both provider requests to finish or time out. This release does not send partial JSON or change the player's response expectations.

### Performance logs

The service logs cache hits, stale hits, coalesced requests, and full resolution duration with resolver and variant counts.

## Vivarium source integration

Vivarium is queried through its public movie/episode watch page. Because its default
player source uses a page-local encrypted/blob relay, the adapter deliberately selects
the page's alternate source entries and captures only ordinary HLS master playlists
or direct MP4 URLs exposed by those entries. It does not attempt to decode the encrypted
relay.

The adapter uses a short-lived headless Chromium session (Playwright), so Render installs
the Chromium headless shell during the build. It checks the available source families
in this order: Hyperion, Hermes, Hemera, Tyche, Theia, Eos, and Nyx. It collects each
supported source that responds, rather than assuming every source is present for every
title. HLS master metadata is inspected for advertised resolutions and audio languages;
the original adaptive master URL remains the playback URL, so the player can select
renditions from the actual manifest instead of receiving invented fixed-quality links.

Vivarium source metadata is additive within the existing resolver/variant objects. The
public API response shape and existing movie/TV routes remain unchanged. If Chromium
cannot start or the page does not expose a supported source, the other providers still
run and the failure is recorded in the normal provider logs.

Vivarium's subtitle lookup is not enabled yet: the public extension implementation
uses an IMDb ID for OpenSubtitles, while the current aggregator request schema only
guarantees a TMDB ID. No IMDb ID is guessed.


## Vendored movies-x8rr extraction engine

The aggregator vendors the original provider and P-Stream extraction modules from [luminarsa/movies-x8rr](https://github.com/luminarsa/movies-x8rr) under `vendor/movies-x8rr`. They execute locally inside the aggregator deployment through a Bun worker; no second Render service or external scraper URL is used. Movie and TV episode requests use the same provider extraction, embed resolution, stream liveness checks, request headers, token handling, and provider-specific logic as the source project. Results are normalized into the existing aggregator response contract, so the Lumina player does not need a schema change.

Set `TMDB_API_KEY` in Render for P-Stream metadata lookups. The custom x8rr providers still run if P-Stream metadata lookup is unavailable. Render installs Bun and the vendored JavaScript dependencies during the build.

**Security:** some upstream extractors execute third-party JavaScript with Node's `vm`, which is not a security boundary. The worker runs as a child process with a restricted environment, but shares the aggregator container. Review upstream modules and dependencies before production use.

