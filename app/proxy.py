"""Signed, same-origin relay for provider media URLs.

The proxy is intentionally not an open proxy: only URLs and request headers
signed by this MSA instance can be fetched. HLS child playlists, keys and
segments are re-signed and routed through the same endpoint.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from starlette.background import BackgroundTask

router = APIRouter()
_HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host", "content-length",
}


def _secret() -> bytes:
    value = os.getenv("STREAM_PROXY_SECRET", "")
    return value.encode("utf-8") if value else b""


def _encode(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(token: str) -> dict[str, Any]:
    secret = _secret()
    if not secret:
        raise HTTPException(503, "Stream proxy is not configured")
    try:
        encoded, supplied = token.rsplit(".", 1)
        expected = hmac.new(secret, encoded.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, supplied):
            raise ValueError("invalid signature")
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        payload = json.loads(raw)
        if not isinstance(payload, dict) or float(payload.get("exp", 0)) < time.time():
            raise ValueError("expired token")
        target = payload.get("url")
        if not isinstance(target, str):
            raise ValueError("missing URL")
        parsed = urlsplit(target)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("invalid URL")
        headers = payload.get("headers", {})
        if not isinstance(headers, dict):
            headers = {}
        return {"url": target, "headers": headers}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(403, "Invalid or expired stream proxy token") from exc


def build_proxy_url(url: str, headers: dict[str, Any] | None = None) -> str | None:
    """Create a signed proxy URL for a provider URL; returns None until configured."""
    secret = _secret()
    if not secret or not isinstance(url, str):
        return None
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    clean_headers = {
        str(key): str(value)
        for key, value in (headers or {}).items()
        if isinstance(key, str) and value is not None
        and key.lower() not in _HOP_HEADERS
        and not key.lower().startswith(("sec-", "proxy-"))
    }
    payload = {"url": url, "headers": clean_headers, "exp": int(time.time()) + 43200}
    encoded = _encode(payload)
    signature = hmac.new(secret, encoded.encode(), hashlib.sha256).hexdigest()
    token = encoded + "." + signature
    base = (
        os.getenv("STREAM_PROXY_BASE_URL")
        or os.getenv("PUBLIC_BASE_URL")
        or "https://media-source-aggregator-1.onrender.com"
    ).rstrip("/")
    return f"{base}/api/proxy/stream/{token}"


def _proxy_child(url: str, headers: dict[str, Any]) -> str:
    return build_proxy_url(url, headers) or url


def _rewrite_manifest(text: str, manifest_url: str, headers: dict[str, Any]) -> str:
    # URI attributes cover keys, maps, alternate audio, subtitles and I-frame playlists.
    def replace_attribute(match: re.Match[str]) -> str:
        raw = match.group(2)
        absolute = urljoin(manifest_url, raw)
        return f'{match.group(1)}"{_proxy_child(absolute, headers)}"'

    text = re.sub(r'(?i)(URI\s*=\s*)("[^"]+")', lambda m: replace_attribute(
        re.match(r'(URI\s*=\s*)"(.*)"', m.group(0), re.I)
    ) if False else m.group(0), text)
    # Use a direct callback to retain quoted attribute syntax.
    def attr(match: re.Match[str]) -> str:
        absolute = urljoin(manifest_url, match.group(2))
        return match.group(1) + '"' + _proxy_child(absolute, headers) + '"'
    text = re.sub(r'(?i)(URI\s*=\s*)"([^"]+)"', attr, text)

    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and not stripped.startswith("data:"):
            line = line.replace(stripped, _proxy_child(urljoin(manifest_url, stripped), headers))
        lines.append(line)
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


@router.api_route("/api/proxy/stream/{token}", methods=["GET"])
async def proxy_stream(token: str, request: Request):
    payload = _decode(token)
    target = payload["url"]
    provider_headers = payload["headers"]
    outgoing = {
        str(k): str(v) for k, v in provider_headers.items()
        if str(k).lower() not in _HOP_HEADERS
        and not str(k).lower().startswith(("sec-", "proxy-"))
    }
    for name in ("range", "if-range"):
        if request.headers.get(name):
            outgoing[name] = request.headers[name]
    outgoing.setdefault("user-agent", "Mozilla/5.0 (compatible; LuminaStreamProxy/1.0)")

    client = httpx.AsyncClient(
        follow_redirects=True,
        timeout=httpx.Timeout(connect=12, read=None, write=20, pool=12),
    )
    try:
        upstream_request = client.build_request("GET", target, headers=outgoing)
        upstream = await client.send(upstream_request, stream=True)
        if upstream.status_code >= 400:
            body = (await upstream.aread())[:1024]
            status = upstream.status_code
            await upstream.aclose()
            await client.aclose()
            return Response(
                content=body,
                status_code=status,
                headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"},
            )

        content_type = upstream.headers.get("content-type", "").lower()
        is_manifest = (
            "mpegurl" in content_type
            or urlsplit(str(upstream.url)).path.lower().endswith(".m3u8")
        )
        if is_manifest:
            body = await upstream.aread()
            await upstream.aclose()
            await client.aclose()
            if len(body) > 4 * 1024 * 1024:
                raise HTTPException(502, "Upstream playlist is unexpectedly large")
            rewritten = _rewrite_manifest(
                body.decode("utf-8-sig", errors="replace"),
                str(upstream.url),
                provider_headers,
            )
            return Response(
                content=rewritten,
                media_type="application/vnd.apple.mpegurl",
                headers={
                    "Access-Control-Allow-Origin": "*",
                    "Cache-Control": "no-store",
                    "Access-Control-Expose-Headers": "Content-Length, Content-Range, Accept-Ranges",
                },
            )

        response_headers = {"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"}
        for name in ("content-type", "content-length", "content-range", "accept-ranges", "etag", "last-modified"):
            value = upstream.headers.get(name)
            if value:
                response_headers[name] = value
        response_headers["Access-Control-Expose-Headers"] = "Content-Length, Content-Range, Accept-Ranges, ETag"

        async def body_iterator():
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            finally:
                await upstream.aclose()
                await client.aclose()

        return StreamingResponse(
            body_iterator(),
            status_code=upstream.status_code,
            headers=response_headers,
            media_type=None,
            background=BackgroundTask(upstream.aclose),
        )
    except HTTPException:
        await client.aclose()
        raise
    except httpx.HTTPError as exc:
        await client.aclose()
        raise HTTPException(502, f"Upstream stream request failed ({type(exc).__name__})") from exc
