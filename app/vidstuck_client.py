"""VidStuck direct MP4/HLS adapter used by the ZXCStream.com main-server flow.

Only decrypted HTTP(S) media URLs are emitted. Embed/player URLs and DASH/MPD
are deliberately excluded because Lumina's playback contract is MP4/HLS only.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import time
from typing import Any
from urllib.parse import urlencode, urljoin, urlsplit

import httpx
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.normalizer import normalize_events
from app.schemas import SourceRequest

logger = logging.getLogger("media-source-aggregator.vidstuck")

BASE_URL = os.getenv("VIDSTUCK_BASE_URL", "https://vidstuck.cc").rstrip("/")
PASSPHRASE = os.getenv(
    "VIDSTUCK_PASSPHRASE",
    "7f4c9e2a81d63b05c4f7a9e8126d3b50e1a8c7f23d9465ab0c6e9f1d4a7b832c",
)
USER_AGENT = os.getenv(
    "VIDSTUCK_USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
)
FIELDS = {
    "id": "a8f31c9e72d64b05f341a3ecb310",
    "type": "2b7e4683433503e19d234a337b548c610",
    "path": "c8a35f719e20f134a3c6e73429d5310",
    "season": "3e8a51d347cf94a643e5f7293c410",
    "episode": "f1c74b3492a806831f5a729b640d",
    "ts": "7c4e91b2d8f5360343ae671285f306",
    "token": "e2a76d4c91b343843506d9c523b8406",
    "title": "9f3b72d1c6e8534032b9e43c6583f20",
    "year": "b6d28f41a94c370e3c34a926b310",
    "date": "a4d82f61eb7d93af246c8154e720",
    "latest": "59ad2f86034341a6e9d33435c728f410",
    "imdb": "6d2f91ac534e7ba6334d1f82e3745c10",
}
# Keep the number of upstream calls comfortably below VidStuck's observed limit.
_request_gate = asyncio.Semaphore(3)
_token_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_token_lock = asyncio.Lock()


def _evp_bytes_to_key(password: bytes, salt: bytes, length: int = 48) -> bytes:
    output = b""
    previous = b""
    while len(output) < length:
        previous = hashlib.md5(previous + password + salt).digest()
        output += previous
    return output[:length]


def _encrypt_proof(value: dict[str, Any]) -> str:
    salt = os.urandom(8)
    key_iv = _evp_bytes_to_key(PASSPHRASE.encode(), salt)
    padder = padding.PKCS7(128).padder()
    plain = padder.update(json.dumps(value, separators=(",", ":")).encode()) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key_iv[:32]), modes.CBC(key_iv[32:48])).encryptor()
    encrypted = encryptor.update(plain) + encryptor.finalize()
    return base64.b64encode(b"Salted__" + salt + encrypted).decode()


def _decrypt_link(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        encoded = value.strip()
        if encoded.startswith("xArD_"):
            encoded = base64.b64decode(encoded[5:]).decode("utf-8")
        raw = base64.b64decode(encoded, validate=True)
        if raw[:8] != b"Salted__" or len(raw) < 32:
            return None
        key_iv = _evp_bytes_to_key(PASSPHRASE.encode(), raw[8:16])
        decryptor = Cipher(algorithms.AES(key_iv[:32]), modes.CBC(key_iv[32:48])).decryptor()
        padded = decryptor.update(raw[16:]) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        plain = unpadder.update(padded) + unpadder.finalize()
        url = plain.decode("utf-8").strip()
        if url.startswith("/"):
            url = urljoin(BASE_URL + "/", url)
        parsed = urlsplit(url)
        return url if parsed.scheme in {"http", "https"} and parsed.netloc else None
    except Exception:
        return None


def _api_headers(json_body: bool = False) -> dict[str, str]:
    headers = {
        "User-Agent": USER_AGENT,
        "Origin": BASE_URL,
        "Referer": BASE_URL + "/",
        "Accept": "application/json, text/plain, */*",
    }
    if json_body:
        headers["Content-Type"] = "application/json"
    return headers


def _play_headers(url: str) -> dict[str, str]:
    # Orion's MovieBox MP4 CDN rejects Referer; HLS servers generally need it.
    if re.search(r"\.mp4(?:[?#]|$)", url, re.I):
        return {"User-Agent": USER_AGENT}
    return {"User-Agent": USER_AGENT, "Referer": BASE_URL + "/"}


async def _request(client: httpx.AsyncClient, method: str, url: str, **kwargs: Any) -> httpx.Response:
    async with _request_gate:
        return await client.request(method, url, **kwargs)


async def _get_token(
    client: httpx.AsyncClient, request: SourceRequest, server: str
) -> dict[str, Any] | None:
    key = f"{request.media_type}:{request.tmdb_id}:{request.season}:{request.episode}:{server}"
    async with _token_lock:
        cached = _token_cache.get(key)
        if cached and time.monotonic() - cached[0] < 240:
            return cached[1]

    proof: dict[str, Any] = {
        "id": request.tmdb_id,
        "media_type": request.media_type,
        "path": server,
    }
    body: dict[str, Any] = {
        FIELDS["id"]: request.tmdb_id,
        FIELDS["type"]: request.media_type,
        FIELDS["path"]: server,
        "tokenv2": _encrypt_proof(proof),
    }
    if request.media_type == "tv":
        proof["season"] = request.season
        proof["episode"] = request.episode
        body["tokenv2"] = _encrypt_proof(proof)
        body[FIELDS["season"]] = request.season
        body[FIELDS["episode"]] = request.episode

    response = await _request(
        client, "POST", BASE_URL + "/backend/token",
        json=body, headers=_api_headers(True),
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not payload.get("token"):
        return None
    async with _token_lock:
        _token_cache[key] = (time.monotonic(), payload)
    return payload


async def _server_links(
    client: httpx.AsyncClient, request: SourceRequest, server: str
) -> dict[str, Any] | None:
    token = await _get_token(client, request, server)
    if not token:
        return None
    query: dict[str, Any] = {
        FIELDS["id"]: request.tmdb_id,
        FIELDS["path"]: server,
        FIELDS["type"]: request.media_type,
        FIELDS["ts"]: token.get("ts", ""),
        FIELDS["token"]: token["token"],
    }
    if token.get("sessionId"):
        query["sessionId"] = token["sessionId"]
    if request.media_type == "tv":
        query[FIELDS["season"]] = request.season
        query[FIELDS["episode"]] = request.episode
    if request.title:
        query[FIELDS["title"]] = request.title
    if request.year:
        query[FIELDS["year"]] = request.year
    if request.date:
        query[FIELDS["date"]] = request.date
    if request.last_air_date and request.media_type == "tv":
        query[FIELDS["latest"]] = request.last_air_date

    response = await _request(
        client, "GET",
        BASE_URL + "/backend/servers/" + server + "?" + urlencode(query),
        headers=_api_headers(),
    )
    if response.status_code == 401:
        key = f"{request.media_type}:{request.tmdb_id}:{request.season}:{request.episode}:{server}"
        _token_cache.pop(key, None)
        return None
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        return None

    direct_links = []
    for item in payload.get("links") or []:
        if not isinstance(item, dict):
            continue
        direct = _decrypt_link(item.get("link"))
        if not direct:
            continue
        kind = str(item.get("type") or "").lower()
        path = urlsplit(direct).path.lower()
        if kind in {"mpd", "dash"} or path.endswith(".mpd"):
            continue
        if kind in {"m3u8", "hls"} or path.endswith(".m3u8"):
            kind = "hls"
        elif kind == "mp4" or path.endswith(".mp4"):
            kind = "mp4"
        else:
            # Do not pass unknown/encrypted/embed formats to the Lumina player.
            continue
        direct_links.append({
            "url": direct,
            "type": kind,
            "quality": f"{item.get('resolution')}p" if item.get("resolution") else None,
            "request_headers": _play_headers(direct),
            "source_server": server,
        })
    return {"links": direct_links, "dubs": payload.get("dubs") or []}


async def fetch_vidstuck_sources(request: SourceRequest) -> dict[str, Any]:
    """Resolve selected VidStuck servers and normalize MP4/HLS variants."""
    timeout = httpx.Timeout(
        connect=float(os.getenv("VIDSTUCK_CONNECT_TIMEOUT_SECONDS", "8")),
        read=float(os.getenv("VIDSTUCK_TIMEOUT_SECONDS", "18")),
        write=12,
        pool=8,
    )
    servers = [
        item.strip().lower()
        for item in os.getenv("VIDSTUCK_SERVERS", "orion,berkas,milkyway,atlas").split(",")
        if item.strip()
    ]
    events: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            # Resolve a small, fixed set concurrently; the semaphore limits bursts.
            async def resolve_server(server: str) -> dict[str, Any]:
                try:
                    payload = await _server_links(client, request, server)
                    links = (payload or {}).get("links") or []
                    return {
                        "type": "result",
                        "result": {
                            "id": f"vidstuck-{server}",
                            "upstreamId": server,
                            "resolveEngine": "vidstuck",
                            "engineTag": "VIDSTUCK",
                            "label": f"VidStuck {server.title()}",
                            "success": bool(links),
                            "links": links,
                            "dubs": (payload or {}).get("dubs") or [],
                            "metadata": {"provider": "vidstuck", "server": server},
                        },
                    }
                except Exception as exc:
                    logger.warning(
                        "vidstuck_server_failed server=%s media=%s tmdb=%s error=%s",
                        server, request.media_type, request.tmdb_id, exc,
                    )
                    return {
                        "type": "result",
                        "result": {
                            "id": f"vidstuck-{server}",
                            "upstreamId": server,
                            "resolveEngine": "vidstuck",
                            "engineTag": "VIDSTUCK",
                            "label": f"VidStuck {server.title()}",
                            "success": False,
                            "error": str(exc)[:300],
                            "links": [],
                        },
                    }
            events.extend(await asyncio.gather(*(resolve_server(server) for server in servers)))
    except httpx.HTTPError as exc:
        raise RuntimeError(f"VidStuck request failed: {exc}") from exc

    events.append({"type": "done", "total": len(events)})
    result = normalize_events(request, events)
    result["upstream"] = "vidstuck"
    result["upstream_event_count"] = len(events)
    return result
