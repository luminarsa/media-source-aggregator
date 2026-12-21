# Media Source Aggregator

FastAPI service that accepts TMDB movie or TV episode identifiers, calls the external ZXC and movies-x8rr services in parallel, and returns a structured JSON source catalogue. Resolver boundaries, variants, audio tracks, subtitles, and original provider metadata are preserved.

## Render deployment

This repository is a standard Python/FastAPI Render Web Service. The x8rr scraper is deployed separately and called over HTTP; no Bun, Node worker, vendored scraper, or browser runtime is installed in this service.

- Runtime: **Python**
- Build command: `pip install --upgrade pip && pip install -r requirements.txt`
- Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Health check: `/health`

Environment variables:

- `MOVIES_X8RR_BASE_URL`: base URL of the standalone x8rr service (defaults to `https://movies-x8rr.onrender.com`)
- `MOVIES_X8RR_TIMEOUT_SECONDS`: x8rr HTTP read timeout (defaults to 40 seconds)
- `VYLA_BASE_URL`: standalone Vyla SDK API wrapper (defaults to `https://lumina-source-3.onrender.com`)
- `VYLA_API_KEY`: optional API key matching the Vyla Render service's `API_KEY` setting; configure as a Render secret
- `VYLA_CONNECT_TIMEOUT_SECONDS`: Vyla connection timeout (defaults to 8 seconds)
- `VYLA_TIMEOUT_SECONDS`: Vyla response timeout (defaults to 45 seconds)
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

The movie and TV source endpoints use a cache-first resolution layer. **The public JSON response shape remains unchanged**: ZXC and movies-x8rr results are represented as separate entries in the existing `results` array, and cache hits, stale-cache hits, and fresh resolver results return the same normalized catalogue structure. No provider-specific top-level response contract is introduced.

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


## External movies-x8rr integration

The aggregator calls the standalone [movies-x8rr service](https://github.com/luminarsa/movies-x8rr) over HTTP. Movie requests use `/api/stream/movie/{tmdbId}` and TV episode requests use `/api/stream/tv/{tmdbId}/{season}/{episode}`. The service returns a `streams` array; the aggregator groups those streams by provider and normalizes them into the existing `results` / `variants` response structure. Stream URLs, provider attribution, request headers, language, quality, subtitles, and audio-track metadata are retained where supplied. x8rr and ZXC run concurrently, and failure of either upstream does not prevent results from the other being returned.

Set `MOVIES_X8RR_BASE_URL` in Render if the x8rr service is hosted at a different URL. The public aggregator endpoints and JSON response shape remain unchanged.


## External Vyla SDK integration

The aggregator calls the standalone Vyla SDK API wrapper over HTTP. Movie requests use `/api/v1/streams/movie/{tmdbId}`; TV episode requests use `/api/v1/streams/tv/{tmdbId}/{season}/{episode}`. Vyla's bulk response is converted into one MSA resolver entry per Vyla source, preserving each candidate URL, quality, media type, language, multi-audio languages, audio tracks, subtitle metadata, source labels, and candidate-specific request headers. Vyla source failures remain visible as failed resolver entries. A Vyla outage does not prevent ZXC, X8RR, or VidStuck results from being returned.

Set `VYLA_BASE_URL` to the deployed Vyla API wrapper URL. If Vyla's `API_KEY` environment variable is enabled, set the matching value as the MSA `VYLA_API_KEY` Render secret. Do not commit the key. Candidate request headers are exposed in each normalized variant's `metadata.request_headers`; the player must apply them when loading a candidate. Subtitle language hints such as `subtitleLanguages` are retained as metadata but are not represented as playable subtitle tracks unless Vyla supplies actual subtitle track URLs.

The public MSA movie and TV endpoints and their existing response structure remain unchanged. Vyla runs concurrently with the existing external providers and is represented in the existing `results` array.

## Player-facing WebSocket source streaming

The MSA now exposes additive WebSocket endpoints. The external ZXC scraper is
not modified: the internal `app.zxc_client` adapter reads its existing NDJSON
race response and forwards each normalized resolver result to the MSA WebSocket
as soon as it arrives.

- Movie: `/api/sources/movie/{tmdb_id}/events`
- TV episode: `/api/sources/tv/{tmdb_id}/{season}/{episode}/events`

The socket sends JSON messages with these event types:

- `request_started`: request coordinates and participating providers.
- `resolver_result`: one normalized resolver result, with provider and sequence.
- `subtitle_update`: subtitle tracks received independently of video results.
- `provider_summary`: provider-level totals where the adapter supplies them.
- `provider_error`: an individual provider failed or timed out; other providers continue.
- `provider_complete`: one provider has finished.
- `complete`: all providers finished, with total resolver/variant counts and errors.
- `stream_error`: an unexpected stream-level error.

ZXC is consumed incrementally inside MSA. MSA also opens the standalone
X8RR and Vyla SSE endpoints and converts each upstream resolver event into the
same normalized MSA resolver shape before forwarding it over the player WebSocket.
The X8RR and Vyla connections run concurrently with ZXC and VidStuck; MSA does
not wait for either upstream catalogue to finish before forwarding earlier
resolver results. VidStuck remains on its existing aggregate HTTP integration
for now. A failure or empty result from one provider does not prevent the others
from contributing results.

The upstream connections use the following additive SSE routes:

- X8RR movie: `/api/stream/movie/{tmdb_id}/events`
- X8RR TV episode: `/api/stream/tv/{tmdb_id}/{season}/{episode}/events`
- Vyla movie: `/api/v1/streams/movie/{tmdb_id}/events`
- Vyla TV episode: `/api/v1/streams/tv/{tmdb_id}/{season}/{episode}/events`

MSA uses the existing `MOVIES_X8RR_BASE_URL`, `VYLA_BASE_URL`, and
`VYLA_API_KEY` settings. The public HTTP catalogue endpoints and both
upstream services' existing aggregate HTTP endpoints remain available as
backward-compatible fallbacks; this WebSocket implementation does not replace
or remove them.

The existing HTTP movie and TV endpoints, their cache behavior, and their JSON
response structure are unchanged. The WebSocket endpoints are an additional
interface and do not replace the HTTP fallback.

Browser example:

```javascript
const socket = new WebSocket(
  "wss://YOUR-MSA-HOST/api/sources/movie/155/events"
);

socket.onmessage = (message) => {
  const event = JSON.parse(message.data);

  if (event.type === "resolver_result") {
    console.log("New source:", event.provider, event.result);
    // Add this resolver to the player's source list immediately.
  }

  if (event.type === "subtitle_update") {
    // Merge newly received subtitle tracks into the source catalogue.
  }

  if (event.type === "complete") {
    console.log("Source search finished:", event);
  }
};
```

For TV, use the TV episode route with TMDB ID, season and episode. The socket
uses the same provider timeout setting as the HTTP aggregation flow:
`SOURCE_PROVIDER_TIMEOUT_SECONDS`.


## Signed direct/proxy playback fallback

Every normalized HTTP(S) stream candidate now retains its direct URL and, when
configured, receives an additional MSA-hosted proxy candidate. The player tries
the direct URL first and can switch to the signed proxy URL without losing its
source metadata or provider request headers. The signed proxy streams media
bytes, forwards HTTP Range requests, follows upstream redirects, and rewrites
HLS playlist, key, alternate-audio, subtitle and segment URLs so subsequent
requests continue through the proxy. A proxy URL is signed by MSA and expires
after 12 hours; it is not an unrestricted public URL fetch endpoint.

Configure these Render environment variables on the MSA service:

- `STREAM_PROXY_SECRET`: a long, random secret shared by all MSA instances. Keep it private and never commit it.
- `STREAM_PROXY_BASE_URL`: the public HTTPS base URL of this MSA deployment (for example, `https://media-source-aggregator-1.onrender.com`). If omitted, `PUBLIC_BASE_URL` is used, then the documented deployment default.

Without `STREAM_PROXY_SECRET`, the existing direct and provider-specific ZXC proxy candidates continue to work, but MSA does not advertise its own proxy candidate. No Vyla SDK relay is required: Vyla remains a URL-and-header resolver, and MSA owns the common proxy transport.
