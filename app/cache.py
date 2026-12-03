"""Optional Redis-backed response cache with a small in-process fallback.

The cached value is the complete public API response. Cache metadata is never
added to the response, so the existing player JSON contract remains unchanged.
"""
from __future__ import annotations

import json
import logging
import os
import time
import uuid
from typing import Any

logger = logging.getLogger("media-source-aggregator.cache")

_REDIS = None
_REDIS_URL = os.getenv("REDIS_URL", "").strip()
_LOCAL: dict[str, tuple[float, float, dict[str, Any]]] = {}


def _redis():
    global _REDIS
    if not _REDIS_URL:
        return None
    if _REDIS is None:
        try:
            from redis.asyncio import Redis
            _REDIS = Redis.from_url(
                _REDIS_URL,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=2,
                health_check_interval=30,
            )
        except Exception:
            logger.exception("Could not initialize Redis client; using local cache")
            return None
    return _REDIS


def _local_get(key: str, allow_stale: bool) -> dict[str, Any] | None:
    item = _LOCAL.get(key)
    if not item:
        return None
    fresh_until, stale_until, value = item
    now = time.monotonic()
    if now <= fresh_until or (allow_stale and now <= stale_until):
        return value
    _LOCAL.pop(key, None)
    return None


async def get_fresh(key: str) -> dict[str, Any] | None:
    client = _redis()
    if client is not None:
        try:
            value = await client.get(f"msa:v1:fresh:{key}")
            if value:
                return json.loads(value)
        except Exception:
            logger.warning("Redis fresh-cache read failed; checking local cache", exc_info=True)
    return _local_get(key, allow_stale=False)


async def get_stale(key: str) -> dict[str, Any] | None:
    client = _redis()
    if client is not None:
        try:
            value = await client.get(f"msa:v1:stale:{key}")
            if value:
                return json.loads(value)
        except Exception:
            logger.warning("Redis stale-cache read failed; checking local cache", exc_info=True)
    return _local_get(key, allow_stale=True)


async def set_value(key: str, value: dict[str, Any]) -> None:
    fresh_ttl = max(1, int(os.getenv("CACHE_TTL_SECONDS", "300")))
    stale_ttl = max(0, int(os.getenv("CACHE_STALE_TTL_SECONDS", "300")))
    payload = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    now = time.monotonic()
    _LOCAL[key] = (now + fresh_ttl, now + fresh_ttl + stale_ttl, value)
    # Keep the no-Redis fallback bounded so a long-lived worker cannot grow
    # without limit as users request many distinct titles.
    max_entries = max(25, int(os.getenv("LOCAL_CACHE_MAX_ENTRIES", "500")))
    while len(_LOCAL) > max_entries:
        _LOCAL.pop(next(iter(_LOCAL)))

    client = _redis()
    if client is not None:
        try:
            pipe = client.pipeline(transaction=False)
            pipe.set(f"msa:v1:fresh:{key}", payload, ex=fresh_ttl)
            pipe.set(f"msa:v1:stale:{key}", payload, ex=fresh_ttl + stale_ttl)
            await pipe.execute()
        except Exception:
            logger.warning("Redis cache write failed; retaining local cache", exc_info=True)


async def acquire_lock(key: str, ttl_seconds: int = 120) -> str | None:
    client = _redis()
    if client is None:
        return "local-cache-only"
    token = uuid.uuid4().hex
    try:
        acquired = await client.set(f"msa:v1:lock:{key}", token, nx=True, ex=ttl_seconds)
        return token if acquired else None
    except Exception:
        logger.warning("Redis lock acquisition failed; continuing with process-local coalescing", exc_info=True)
        return "redis-unavailable"


async def release_lock(key: str, token: str | None) -> None:
    if not token or token in {"local-cache-only", "redis-unavailable"}:
        return
    client = _redis()
    if client is None:
        return
    try:
        await client.eval(
            "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end",
            1,
            f"msa:v1:lock:{key}",
            token,
        )
    except Exception:
        logger.warning("Redis lock release failed", exc_info=True)


async def close_cache() -> None:
    global _REDIS
    if _REDIS is not None:
        try:
            await _REDIS.aclose()
        except Exception:
            logger.debug("Redis close failed", exc_info=True)
        _REDIS = None
