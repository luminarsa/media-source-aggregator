"""VidLink source adapter.

VidLink uses a time-limited XSalsa20-Poly1305 token for its internal JSON API.
The key below is the key embedded in the supplied VidLink fu.wasm runtime.
"""
import asyncio
import base64
import logging
import os
import struct
import time
from typing import Any

from curl_cffi import requests as curl_requests
from nacl.secret import SecretBox

from app.normalizer import normalize_events
from app.schemas import SourceRequest

logger = logging.getLogger("media-source-aggregator.vidlink")

_KEY = bytes.fromhex(
    "c75136c5668bbfe65a7ecad431a745db68b5f381555b38d8f6c699449cf11fcd"
)
_BOX = SecretBox(_KEY)
_NONCE = bytes(24)


def _encrypt_media_id(media_id: str, timestamp: int | None = None) -> str:
    """Create VidLink's URL-safe, time-limited media token."""
    issued_at = timestamp if timestamp is not None else int(time.time() + 480)
    message = media_id.encode("utf-8") + struct.pack(">Q", issued_at)
    encrypted = _BOX.encrypt(message, _NONCE)
    return base64.urlsafe_b64encode(_NONCE + encrypted.ciphertext).decode("ascii").rstrip("=")


def _request_url(request: SourceRequest) -> str:
    token = _encrypt_media_id(request.tmdb_id)
    if request.media_type == "tv":
        return (
            f"https://vidlink.pro/api/b/tv/{token}/"
            f"{request.season}/{request.episode}?multiLang=0"
        )
    return f"https://vidlink.pro/api/b/movie/{token}?multiLang=0"


def _fetch_payload(request: SourceRequest) -> dict[str, Any]:
    headers = {
        "Accept": "application/json",
        "Origin": "https://vidlink.pro",
        "Referer": (
            f"https://vidlink.pro/tv/{request.tmdb_id}/{request.season}/{request.episode}"
            if request.media_type == "tv"
            else f"https://vidlink.pro/movie/{request.tmdb_id}"
        ),
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/137.0.0.0 Safari/537.36"
        ),
    }
    response = curl_requests.get(
        _request_url(request),
        headers=headers,
        impersonate=os.getenv("VIDLINK_IMPERSONATE", "chrome"),
        timeout=float(os.getenv("VIDLINK_TIMEOUT_SECONDS", "25")),
    )
    if response.status_code == 404:
        raise RuntimeError("VidLink returned no source for this title or episode.")
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("stream"), dict):
        raise RuntimeError("VidLink returned an unexpected response: missing stream object.")

    stream = payload["stream"]
    playlist = stream.get("playlist")
    if not isinstance(playlist, str) or not playlist.startswith(("http://", "https://")):
        raise RuntimeError("VidLink response did not contain a playable DASH playlist.")

    captions = stream.get("captions") or []
    subtitles = []
    for caption in captions:
        if not isinstance(caption, dict) or not caption.get("url"):
            continue
        subtitles.append({
            "id": caption.get("id"),
            "url": caption["url"],
            "language": caption.get("language") or caption.get("label"),
            "label": caption.get("label") or caption.get("language"),
            "type": caption.get("type") or "srt",
            "hasCorsRestrictions": caption.get("hasCorsRestrictions"),
        })

    # VidLink returns a single adaptive DASH master. Keep its actual master
    # URL rather than inventing separate fixed-quality URLs from metadata.
    link = {
        "url": playlist,
        "type": stream.get("type") or stream.get("deliveryType") or "dash",
        "quality": "Auto",
        "lang": "en",
        "langName": "English",
        "subtitles": subtitles,
        # Preserve the request headers and playback metadata for the player.
        "request_headers": stream.get("playlistHeaders") or {},
        "requires_proxy": bool(stream.get("requiresProxy", False)),
        "delivery_type": stream.get("deliveryType"),
        "playback_metadata": stream.get("playbackMetadata") or {},
        "source_ttl": stream.get("TTL"),
        "expires_at": stream.get("expiresAt"),
        "source_id": payload.get("sourceId"),
        "stream_id": stream.get("id"),
    }
    raw_result = {
        "id": f"vidlink-{payload.get('sourceId') or 'primary'}",
        "upstreamId": payload.get("sourceId") or "vidlink",
        "resolveEngine": "vidlink",
        "engineTag": "VIDLINK",
        "label": "VidLink",
        "success": True,
        "type": link["type"],
        "links": [link],
        "subtitles": subtitles,
        "metadata": {
            "sourceId": payload.get("sourceId"),
            "deliveryType": stream.get("deliveryType"),
            "requiresProxy": stream.get("requiresProxy"),
            "TTL": stream.get("TTL"),
            "expiresAt": stream.get("expiresAt"),
            "playbackMetadata": stream.get("playbackMetadata") or {},
        },
    }
    return {"type": "result", "result": raw_result}


async def fetch_vidlink_sources(request: SourceRequest) -> dict[str, Any]:
    """Fetch and normalize one VidLink result without changing the API contract."""
    try:
        event = await asyncio.to_thread(_fetch_payload, request)
        output = normalize_events(request, [event, {"type": "done", "total": 1}])
        output["upstream"] = "vidlink"
        output["upstream_event_count"] = 2
        return output
    except Exception as exc:
        logger.warning(
            "vidlink_resolution_failed media=%s tmdb=%s season=%s episode=%s error=%s",
            request.media_type, request.tmdb_id, request.season, request.episode, exc,
        )
        raise RuntimeError(f"VidLink: {exc}") from exc
