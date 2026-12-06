"""Vivarium browser-backed source adapter.

Vivarium's player exposes alternate HLS/MP4 sources through its public source
selector. The adapter uses a short-lived headless Chromium page to select those
sources and observes ordinary media playlist requests; it never evaluates or
decodes the site's encrypted/blob relay.
"""
import asyncio
import logging
import re
import sys
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import async_playwright

from app.normalizer import normalize_events
from app.schemas import SourceRequest

logger = logging.getLogger("media-source-aggregator.vivarium")

_SOURCE_ORDER = ("Hyperion", "Hermes", "Hemera", "Tyche", "Theia", "Eos", "Nyx")
_STREAM_HOST_SUFFIX = ".itsmeowenthankyouforyourservice.online"
_MASTER_PATH = re.compile(r"/api/cs/[^/?#]+/master\.m3u8", re.I)
_PLAYLIST_TAG = "#EXTM3U"
_BROWSER_SEMAPHORE = asyncio.Semaphore(1)
_PAGE_TIMEOUT_MS = 35_000
_SOURCE_TIMEOUT_SECONDS = 8.0


def build_vivarium_page_url(request: SourceRequest) -> str:
    """Build a canonical playback URL from the TMDB coordinates."""
    base = "https://vivarium.st"
    if request.media_type == "tv":
        return (
            f"{base}/s/j-{request.tmdb_id}?w=1"
            f"&s={request.season}&e={request.episode}"
        )
    return f"{base}/m/{request.tmdb_id}?w=1"


def _is_hls_request(url: str) -> bool:
    parsed = urlsplit(url)
    return bool(_MASTER_PATH.search(parsed.path))


def _is_candidate_playlist_request(url: str) -> bool:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    return (
        host.endswith(_STREAM_HOST_SUFFIX)
        and parsed.path == "/c"
        and bool(parsed.query)
    )


def parse_hls_master(text: str) -> dict[str, Any]:
    """Extract advertised rendition and audio metadata without inventing URLs."""
    qualities: list[dict[str, Any]] = []
    audio_tracks: list[dict[str, Any]] = []
    pending: dict[str, str] | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("#EXT-X-MEDIA:") and "TYPE=AUDIO" in line:
            attrs = dict(re.findall(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', line.split(":", 1)[1]))
            language = attrs.get("LANGUAGE", "").strip('"')
            name = attrs.get("NAME", "").strip('"')
            if language or name:
                audio_tracks.append({
                    "language": language or name,
                    "label": name or language,
                    "group_id": attrs.get("GROUP-ID", "").strip('"'),
                    "default": attrs.get("DEFAULT", "NO").strip('"').upper() == "YES",
                })
        elif line.startswith("#EXT-X-STREAM-INF:"):
            attrs = dict(re.findall(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', line.split(":", 1)[1]))
            resolution = attrs.get("RESOLUTION", "").strip('"')
            bandwidth = attrs.get("AVERAGE-BANDWIDTH") or attrs.get("BANDWIDTH")
            name = attrs.get("NAME", "").strip('"')
            height = None
            match = re.match(r"\d+x(\d+)", resolution)
            if match:
                height = int(match.group(1))
            pending = {
                "resolution": resolution,
                "height": height,
                "name": name,
                "bandwidth": int(bandwidth) if bandwidth and bandwidth.isdigit() else None,
            }
        elif line and not line.startswith("#") and pending is not None:
            qualities.append({**pending, "uri": line})
            pending = None

    qualities.sort(key=lambda item: item.get("height") or 0, reverse=True)
    return {"available_qualities": qualities, "audio_tracks": audio_tracks}


async def _visible_click_source(page, source_name: str) -> bool:
    """Use the page's own visible source menu; return false when unavailable."""
    return bool(await page.evaluate(
        """async (target) => {
            const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
            const visible = el => !!(el && (el.offsetWidth || el.offsetHeight || el.getClientRects().length));
            const nodes = () => Array.from(document.querySelectorAll(
                'button,[role="button"],[role="menuitem"],[role="option"],[role="radio"],li,label'
            )).filter(visible);
            const label = el => (el.getAttribute('aria-label') || el.innerText || el.textContent || '').trim();
            const exact = name => nodes().find(el => label(el) === name);
            // If the menu is already open, choose the option directly.
            let option = exact(target);
            if (option) { option.click(); return true; }
            const known = ['Vivarium','Hyperion','Hermes','Hemera','Tyche','Theia','Eos','Nyx','Orion','Hades'];
            const current = nodes().find(el =>
                (el.matches('button,[role="button"]')) && known.includes(label(el))
            );
            if (current) {
                current.click();
            } else {
                const settings = nodes().find(el => /^Settings$/i.test(label(el)));
                if (!settings) return false;
                settings.click();
                await sleep(450);
                const source = nodes().find(el => /^Source\b/i.test(label(el)));
                if (!source) return false;
                source.click();
            }
            await sleep(650);
            option = exact(target);
            if (!option) return false;
            option.click();
            return true;
        }""",
        source_name,
    ))


async def _probe_playlist(page, url: str, headers: dict[str, str]) -> str | None:
    request_headers = {
        "Range": "bytes=0-2047",
        "Origin": "https://vivarium.st",
        "Referer": "https://vivarium.st/",
    }
    for key in ("user-agent", "cookie"):
        if headers.get(key):
            request_headers["User-Agent" if key == "user-agent" else "Cookie"] = headers[key]
    try:
        response = await page.request.get(url, headers=request_headers, timeout=6000)
        if not response.ok:
            return None
        body = (await response.body())[:2048].decode("utf-8", errors="replace")
        return url if body.lstrip().startswith(_PLAYLIST_TAG) else None
    except Exception:
        return None


async def _read_master_metadata(page, url: str, headers: dict[str, str]) -> dict[str, Any]:
    request_headers = {"Origin": "https://vivarium.st", "Referer": "https://vivarium.st/"}
    for key in ("user-agent", "cookie"):
        if headers.get(key):
            request_headers["User-Agent" if key == "user-agent" else "Cookie"] = headers[key]
    try:
        response = await page.request.get(url, headers=request_headers, timeout=7000)
        if response.ok:
            text = (await response.text())[:100_000]
            return parse_hls_master(text)
    except Exception as exc:
        logger.debug("vivarium_master_metadata_failed error=%s", exc)
    return {"available_qualities": [], "audio_tracks": []}



async def _launch_chromium(playwright):
    """Launch Chromium, installing the matching headless shell if Render lacks it."""
    try:
        return await playwright.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--no-zygote",
                "--renderer-process-limit=1",
            ],
        )
    except Exception as exc:
        message = str(exc)
        if "Executable doesn't exist" not in message and "Please run the following command" not in message:
            raise
        logger.warning("vivarium_chromium_missing installing_matching_headless_shell")
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "playwright", "install", "chromium", "--only-shell",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            output, _ = await asyncio.wait_for(process.communicate(), timeout=240)
        except asyncio.TimeoutError:
            process.kill()
            await process.communicate()
            raise RuntimeError("Timed out installing Chromium headless shell") from exc
        if process.returncode != 0:
            tail = output.decode("utf-8", errors="replace")[-3000:]
            raise RuntimeError(f"Chromium installation failed: {tail}") from exc
        logger.info("vivarium_chromium_install_complete")
        return await playwright.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--no-zygote",
                "--renderer-process-limit=1",
            ],
        )


async def _resolve_page(page_url: str) -> list[dict[str, Any]]:
    captured: list[Any] = []
    results: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    async with async_playwright() as playwright:
        browser = await _launch_chromium(playwright)
        try:
            context = await browser.new_context(
                ignore_https_errors=False,
                java_script_enabled=True,
                service_workers="block",
            )
            page = await context.new_page()
            page.on("request", lambda req: captured.append(req) if (
                _is_hls_request(req.url) or _is_candidate_playlist_request(req.url)
            ) else None)
            await page.goto(
                page_url,
                wait_until="domcontentloaded",
                timeout=_PAGE_TIMEOUT_MS,
                referer="https://vivarium.st/",
            )
            await page.wait_for_timeout(3500)

            for source_name in _SOURCE_ORDER:
                capture_start = len(captured)
                selected = await _visible_click_source(page, source_name)
                if not selected:
                    continue

                deadline = asyncio.get_running_loop().time() + _SOURCE_TIMEOUT_SECONDS
                chosen: tuple[str, dict[str, str], bool] | None = None
                checked_requests: set[str] = set()

                while asyncio.get_running_loop().time() < deadline and chosen is None:
                    for req in captured[capture_start:]:
                        if req.url in checked_requests:
                            continue
                        checked_requests.add(req.url)
                        try:
                            headers = await req.all_headers()
                        except Exception:
                            headers = {}
                        if _is_hls_request(req.url):
                            chosen = (req.url, headers, True)
                            break
                        if _is_candidate_playlist_request(req.url):
                            playlist = await _probe_playlist(page, req.url, headers)
                            if playlist:
                                chosen = (playlist, headers, True)
                                break

                    if chosen is None:
                        try:
                            current_src = await page.locator("video").first.evaluate(
                                "(video) => video.currentSrc || video.getAttribute('src') || ''"
                            )
                        except Exception:
                            current_src = ""
                        if current_src.startswith(("https://", "http://")) and current_src not in seen_urls:
                            chosen = (current_src, {}, current_src.lower().split("?", 1)[0].endswith(".m3u8"))
                            break
                        await page.wait_for_timeout(350)

                if not chosen:
                    continue

                url, headers, is_hls = chosen
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                metadata: dict[str, Any] = {
                    "source_family": source_name,
                    "source_page": page_url,
                    "requires_proxy": False,
                    "request_headers": {
                        key: value for key, value in headers.items()
                        if key.lower() in {"user-agent", "referer", "origin", "cookie"}
                    },
                }
                audio_tracks: list[dict[str, Any]] = []
                if is_hls:
                    playlist_metadata = await _read_master_metadata(page, url, headers)
                    metadata.update(playlist_metadata)
                    audio_tracks = playlist_metadata.get("audio_tracks") or []

                results.append({
                    "id": f"vivarium-{source_name.lower()}",
                    "upstreamId": f"vivarium:{source_name.lower()}",
                    "resolveEngine": "vivarium",
                    "engineTag": "VIVARIUM",
                    "label": f"Vivarium · {source_name}",
                    "success": True,
                    "links": [{
                        "url": url,
                        "type": "hls" if is_hls else "mp4",
                        "quality": "Auto",
                        "audioTracks": audio_tracks,
                        **metadata,
                    }],
                    "metadata": metadata,
                })

            await context.close()
        finally:
            await browser.close()

    return results


async def fetch_vivarium_sources(request: SourceRequest) -> dict[str, Any]:
    """Resolve available public Vivarium source families and normalize the output."""
    page_url = build_vivarium_page_url(request)
    try:
        async with _BROWSER_SEMAPHORE:
            raw_results = await _resolve_page(page_url)
        events: list[dict[str, Any]] = [
            {"type": "result", "result": item} for item in raw_results
        ]
        if not events:
            events.append({
                "type": "result",
                "result": {
                    "id": "vivarium-no-source",
                    "upstreamId": "vivarium",
                    "resolveEngine": "vivarium",
                    "engineTag": "VIVARIUM",
                    "label": "Vivarium",
                    "success": False,
                    "error": "Vivarium did not expose a supported HLS or MP4 source for this title.",
                },
            })
        events.append({"type": "done", "total": len(events)})
        output = normalize_events(request, events)
        output["upstream"] = "vivarium"
        output["upstream_event_count"] = len(events)
        logger.info(
            "vivarium_resolution_complete media=%s tmdb=%s season=%s episode=%s sources=%s",
            request.media_type, request.tmdb_id, request.season, request.episode, len(raw_results),
        )
        return output
    except Exception as exc:
        logger.warning(
            "vivarium_resolution_failed media=%s tmdb=%s season=%s episode=%s error=%s",
            request.media_type, request.tmdb_id, request.season, request.episode, exc,
        )
        raise RuntimeError(f"Vivarium: {exc}") from exc
