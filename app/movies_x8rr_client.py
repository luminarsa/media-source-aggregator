"""Run the vendored movies-x8rr JavaScript extraction engine locally with Bun."""
import asyncio
import json
import logging
import os
import shutil
from pathlib import Path
from typing import Any

from app.normalizer import normalize_events
from app.schemas import SourceRequest

logger = logging.getLogger("media-source-aggregator.movies_x8rr")
ROOT = Path(__file__).resolve().parent.parent
WORKER_DIR = ROOT / "vendor" / "movies-x8rr"
WORKER_FILE = WORKER_DIR / "worker.js"


def streams_to_events(streams: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group extracted streams by provider and preserve playback metadata."""
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        url = stream.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        provider = str(stream.get("provider") or "movies-x8rr")
        provider_name = str(stream.get("providerName") or provider)
        grouped.setdefault((provider, provider_name), []).append(stream)

    events: list[dict[str, Any]] = []
    for (provider, provider_name), items in grouped.items():
        links = []
        for stream in items:
            headers = stream.get("headers")
            link: dict[str, Any] = {
                "url": stream["url"],
                "type": stream.get("type") or "hls",
                "quality": stream.get("quality"),
                "lang": stream.get("language") or stream.get("lang"),
                "langName": stream.get("languageName") or stream.get("langName"),
                "subtitles": stream.get("subtitles") or [],
                "audioTracks": stream.get("audioTracks") or stream.get("audio_tracks") or [],
                "request_headers": headers if isinstance(headers, dict) else {},
                "source_provider": provider,
                "source_provider_name": provider_name,
            }
            links.append({key: value for key, value in link.items() if value not in (None, "")})
        events.append({
            "type": "result",
            "result": {
                "id": f"movies-x8rr-{provider}",
                "upstreamId": provider,
                "resolveEngine": "movies-x8rr",
                "engineTag": "MOVIES_X8RR",
                "label": provider_name,
                "success": bool(links),
                "links": links,
                "metadata": {
                    "adapter": "vendored-movies-x8rr",
                    "provider": provider,
                    "provider_name": provider_name,
                    "stream_count": len(links),
                },
            },
        })
    events.append({"type": "done", "total": len(events)})
    return events


async def fetch_movies_x8rr_sources(request: SourceRequest) -> dict[str, Any]:
    """Run original x8rr providers and P-Stream for either a movie or TV episode."""
    if not WORKER_FILE.is_file():
        raise RuntimeError("Vendored movies-x8rr worker is missing from this deployment.")
    # Prefer the project-local Render installation. This path is independent of
    # HOME and is shared by the build/start scripts and the Python worker.
    candidates = [
        os.getenv("BUN_BIN"),
        str(ROOT / ".render" / "bun" / "bin" / "bun"),
        shutil.which("bun"),
        str(Path.home() / ".bun" / "bin" / "bun"),
    ]
    bun_bin = next((candidate for candidate in candidates if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK)), None)
    if not bun_bin:
        checked = ", ".join(candidate for candidate in candidates if candidate)
        raise RuntimeError(
            "Bun executable not found. Expected the Render build step to install "
            f"the secondary Bun runtime. Checked: {checked}"
        )
    timeout = float(os.getenv("MOVIES_X8RR_TIMEOUT_SECONDS", "30"))
    payload = {
        "tmdbId": request.tmdb_id,
        "mediaType": request.media_type,
        "season": request.season,
        "episode": request.episode,
    }
    # The scraper receives only runtime essentials and its TMDB credential, not the
    # aggregator's unrelated upstream API tokens or service secrets.
    worker_env = {
        key: value for key, value in os.environ.items()
        if key in {"PATH", "HOME", "TMPDIR", "TEMP", "TMP", "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS", "TZ", "BUN_INSTALL", "BUN_BIN"}
    }
    worker_env["TMDB_API_KEY"] = os.getenv("TMDB_API_KEY", "")
    worker_env["NODE_ENV"] = "production"
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            bun_bin, "run", str(WORKER_FILE), cwd=str(WORKER_DIR), env=worker_env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(
            process.communicate(json.dumps(payload).encode("utf-8")), timeout=timeout
        )
    except asyncio.TimeoutError as exc:
        if process is not None:
            process.kill()
            await process.wait()
        raise RuntimeError(f"Vendored movies-x8rr scraper exceeded {timeout:g}s deadline.") from exc
    except OSError as exc:
        raise RuntimeError(f"Unable to start Bun scraper worker ({bun_bin}): {exc}") from exc

    diagnostic = stderr.decode("utf-8", errors="replace")
    if diagnostic.strip():
        logger.info("movies_x8rr_worker_log media=%s tmdb=%s details=%s",
                    request.media_type, request.tmdb_id, diagnostic[-6000:])
    if process.returncode != 0:
        detail = diagnostic[-3000:]
        raise RuntimeError(f"Vendored movies-x8rr worker exited {process.returncode}: {detail}")
    try:
        worker_result = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        detail = diagnostic[-2000:]
        raise RuntimeError(f"Vendored movies-x8rr worker returned invalid JSON: {detail}") from exc
    streams = worker_result.get("streams") if isinstance(worker_result, dict) else None
    if not isinstance(streams, list):
        raise RuntimeError("Vendored movies-x8rr worker returned no streams array.")
    if worker_result.get("error"):
        logger.warning("movies_x8rr_worker_error media=%s tmdb=%s error=%s",
                       request.media_type, request.tmdb_id, worker_result["error"])

    events = streams_to_events(streams)
    output = normalize_events(request, events)
    output["upstream"] = "movies-x8rr-vendored"
    output["upstream_event_count"] = len(events)
    logger.info(
        "movies_x8rr_local_resolution_complete media=%s tmdb=%s season=%s episode=%s streams=%s resolvers=%s",
        request.media_type, request.tmdb_id, request.season, request.episode,
        len(streams), output.get("total_resolvers", 0),
    )
    return output
