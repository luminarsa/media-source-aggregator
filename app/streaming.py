"""Player-facing WebSocket streaming routes for the Media Source Aggregator.

The ZXC scraper remains external and unchanged. Its NDJSON response is consumed
by the internal MSA adapter and forwarded resolver-by-resolver over this socket.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Awaitable, Callable

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.schemas import SourceRequest
from app.vidstuck_client import fetch_vidstuck_sources
from app.upstream_streaming import iter_provider_resolver_events
from app.zxc_client import iter_zxc_events

logger = logging.getLogger("media-source-aggregator.websocket")
router = APIRouter()


async def _stream_sources(websocket: WebSocket, request: SourceRequest) -> None:
    await websocket.accept()
    queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=100)
    providers = ("zxc", "movies-x8rr", "vidstuck", "vyla-sdk")
    try:
        provider_deadline = float(os.getenv("SOURCE_PROVIDER_TIMEOUT_SECONDS") or "40")
    except ValueError:
        provider_deadline = 0
    if provider_deadline <= 0:
        await websocket.send_json({
            "type": "stream_error",
            "error": "SOURCE_PROVIDER_TIMEOUT_SECONDS must be greater than zero.",
        })
        await websocket.close(code=1011)
        return

    await websocket.send_json({
        "type": "request_started",
        "request": request.model_dump(by_alias=True, exclude_none=True),
        "providers": list(providers),
        "total_providers": len(providers),
    })

    async def produce_zxc() -> None:
        count = 0
        try:
            async def consume():
                nonlocal count
                async for event in iter_zxc_events(request):
                    event_type = event.get("type")
                    if event_type == "resolver_result":
                        count += 1
                        await queue.put({
                            "type": "resolver_result",
                            "provider": "zxc",
                            "sequence": count,
                            "result": event.get("result"),
                        })
                    elif event_type == "subtitle_update":
                        await queue.put({
                            "type": "subtitle_update",
                            "provider": "zxc",
                            "tracks": event.get("tracks", []),
                        })

            await asyncio.wait_for(consume(), timeout=provider_deadline)
        except asyncio.TimeoutError:
            await queue.put({
                "type": "provider_error",
                "provider": "zxc",
                "error": f"ZXC exceeded the {provider_deadline:g}s MSA provider deadline.",
            })
        except Exception as exc:
            logger.warning(
                "websocket_provider_failed provider=zxc media=%s tmdb=%s error=%s",
                request.media_type, request.tmdb_id, exc,
            )
            await queue.put({
                "type": "provider_error",
                "provider": "zxc",
                "error": str(exc)[:500],
            })
        finally:
            await queue.put({
                "type": "provider_complete",
                "provider": "zxc",
                "resolver_count": count,
            })

    async def produce_incremental(provider: str) -> None:
        count = 0
        # Keep non-priority Vyla results in a short in-memory buffer until CNO
        # and HDHub have both reported, so their resolver events reach the
        # player first. Other providers continue to stream independently.
        priority_keys = {"cno", "hdhub"}
        priority_seen: set[str] = set()
        pending_vyla_events: list[dict] = []

        async def flush_pending_vyla_events() -> None:
            while pending_vyla_events:
                await queue.put(pending_vyla_events.pop(0))

        try:
            async def consume():
                nonlocal count
                async for event in iter_provider_resolver_events(provider, request):
                    event_type = event.get("type")
                    if event_type == "resolver_result":
                        count += 1
                        if provider == "vyla-sdk":
                            result = event.get("result") or {}
                            metadata = result.get("metadata") or {}
                            source_key = str(
                                result.get("upstream_id")
                                or metadata.get("provider_source")
                                or ""
                            ).strip().lower()
                            if source_key in priority_keys:
                                await queue.put(event)
                                priority_seen.add(source_key)
                                if priority_seen >= priority_keys:
                                    await flush_pending_vyla_events()
                                continue
                            if len(priority_seen) < len(priority_keys):
                                pending_vyla_events.append(event)
                                continue
                    if provider == "vyla-sdk" and event_type == "provider_summary":
                        await flush_pending_vyla_events()
                    await queue.put(event)

            await asyncio.wait_for(consume(), timeout=provider_deadline)
        except asyncio.TimeoutError:
            await queue.put({
                "type": "provider_error",
                "provider": provider,
                "error": f"{provider} exceeded the {provider_deadline:g}s MSA provider deadline.",
            })
        except Exception as exc:
            logger.warning(
                "websocket_provider_failed provider=%s media=%s tmdb=%s error=%s",
                provider, request.media_type, request.tmdb_id, exc,
            )
            await queue.put({
                "type": "provider_error",
                "provider": provider,
                "error": str(exc)[:500],
            })
        finally:
            if provider == "vyla-sdk":
                await flush_pending_vyla_events()
            await queue.put({
                "type": "provider_complete",
                "provider": provider,
                "resolver_count": count,
            })

    async def produce_catalogue(
        provider: str,
        fetcher: Callable[[SourceRequest], Awaitable[dict]],
    ) -> None:
        try:
            catalogue = await asyncio.wait_for(
                fetcher(request),
                timeout=provider_deadline,
            )
            results = catalogue.get("results") or []
            for sequence, result in enumerate(results, start=1):
                await queue.put({
                    "type": "resolver_result",
                    "provider": provider,
                    "sequence": sequence,
                    "result": result,
                })
            tracks = catalogue.get("global_subtitles") or catalogue.get("subtitles") or []
            if tracks:
                await queue.put({
                    "type": "subtitle_update",
                    "provider": provider,
                    "tracks": tracks,
                })
            await queue.put({
                "type": "provider_summary",
                "provider": provider,
                "upstream_summary": catalogue.get("upstream_summary"),
                "resolver_count": len(results),
                "variant_count": catalogue.get("total_variants", 0),
            })
        except asyncio.TimeoutError:
            await queue.put({
                "type": "provider_error",
                "provider": provider,
                "error": f"{provider} exceeded the {provider_deadline:g}s MSA provider deadline.",
            })
        except Exception as exc:
            logger.warning(
                "websocket_provider_failed provider=%s media=%s tmdb=%s error=%s",
                provider, request.media_type, request.tmdb_id, exc,
            )
            await queue.put({
                "type": "provider_error",
                "provider": provider,
                "error": str(exc)[:500],
            })
        finally:
            await queue.put({"type": "provider_complete", "provider": provider})

    tasks = [
        asyncio.create_task(produce_zxc()),
        asyncio.create_task(produce_incremental("movies-x8rr")),
        asyncio.create_task(produce_catalogue("vidstuck", fetch_vidstuck_sources)),
        asyncio.create_task(produce_incremental("vyla-sdk")),
    ]

    completed = set()
    resolver_count = 0
    variant_count = 0
    provider_errors = []
    try:
        while len(completed) < len(providers):
            try:
                message = await asyncio.wait_for(queue.get(), timeout=15)
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "heartbeat"})
                continue
            message_type = message.get("type")
            if message_type == "provider_complete":
                completed.add(message["provider"])
            elif message_type == "resolver_result":
                resolver_count += 1
                result = message.get("result") or {}
                variant_count += len(result.get("variants") or [])
            elif message_type == "provider_error":
                provider_errors.append({
                    "provider": message.get("provider"),
                    "error": message.get("error"),
                })
            await websocket.send_json(message)

        await websocket.send_json({
            "type": "complete",
            "completed_providers": len(completed),
            "total_providers": len(providers),
            "total_resolvers": resolver_count,
            "total_variants": variant_count,
            "provider_errors": provider_errors,
            "success": resolver_count > 0,
        })
    except WebSocketDisconnect:
        logger.info(
            "websocket_client_disconnected media=%s tmdb=%s",
            request.media_type, request.tmdb_id,
        )
    except Exception:
        logger.exception(
            "websocket_stream_failed media=%s tmdb=%s",
            request.media_type, request.tmdb_id,
        )
        try:
            await websocket.send_json({
                "type": "stream_error",
                "error": "The MSA source stream encountered an unexpected error.",
            })
        except Exception:
            pass
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@router.websocket("/api/sources/movie/{tmdb_id}/events")
async def movie_source_events(websocket: WebSocket, tmdb_id: str) -> None:
    try:
        request = SourceRequest(tmdbId=tmdb_id, mediaType="movie")
        request.validate_media_coordinates()
    except ValueError as exc:
        await websocket.accept()
        await websocket.send_json({"type": "stream_error", "error": str(exc)})
        await websocket.close(code=1008)
        return
    await _stream_sources(websocket, request)


@router.websocket("/api/sources/tv/{tmdb_id}/{season}/{episode}/events")
async def tv_source_events(
    websocket: WebSocket,
    tmdb_id: str,
    season: int,
    episode: int,
) -> None:
    try:
        request = SourceRequest(
            tmdbId=tmdb_id,
            mediaType="tv",
            season=season,
            episode=episode,
        )
        request.validate_media_coordinates()
    except ValueError as exc:
        await websocket.accept()
        await websocket.send_json({"type": "stream_error", "error": str(exc)})
        await websocket.close(code=1008)
        return
    await _stream_sources(websocket, request)
