from typing import Any
from app.schemas import SourceRequest


def _first(*values: Any) -> Any:
    return next((value for value in values if value is not None and value != ""), None)


def _as_list(value: Any) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _variant(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "url": _first(item.get("url"), item.get("link"), item.get("file")),
        "quality": _first(item.get("quality"), item.get("resolution")),
        "type": item.get("type"),
        "language": _first(item.get("lang"), item.get("language")),
        "language_name": _first(item.get("langName"), item.get("languageName")),
        "audio_tracks": _as_list(_first(item.get("audio"), item.get("audioTracks"), [])),
        "subtitles": _as_list(item.get("subtitles")),
        "metadata": {
            key: value for key, value in item.items()
            if key not in {"url", "link", "file", "quality", "resolution", "type",
                           "lang", "language", "langName", "languageName",
                           "audio", "audioTracks", "subtitles"}
        },
    }


def normalize_result(raw: dict[str, Any]) -> dict[str, Any]:
    """Keep one resolver as one result; keep its links as nested variants."""
    raw_links = _as_list(raw.get("links"))
    variants = [_variant(x) for x in raw_links if isinstance(x, dict)]

    direct_url = _first(raw.get("link"), raw.get("url"))
    if direct_url and not variants:
        variants = [_variant(raw)]

    # Some upstream responses already expose normalized source objects.
    for source in _as_list(raw.get("sources")):
        if isinstance(source, dict):
            variants.append(_variant(source))

    known = {
        "id", "upstreamId", "resolveEngine", "engineTag", "label",
        "success", "error", "message", "link", "url", "links",
        "sources", "subtitles", "dubs"
    }
    return {
        "id": raw.get("id"),
        "upstream_id": raw.get("upstreamId"),
        "resolve_engine": raw.get("resolveEngine"),
        "engine_tag": raw.get("engineTag"),
        "label": raw.get("label"),
        "success": bool(raw.get("success", bool(variants))),
        "error": _first(raw.get("error"), raw.get("message")),
        "variants": variants,
        "subtitles": _as_list(raw.get("subtitles")),
        "dubs": _as_list(raw.get("dubs")),
        "metadata": {k: v for k, v in raw.items() if k not in known},
    }


def normalize_events(request: SourceRequest, events: list[dict[str, Any]]) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    done_event: dict[str, Any] | None = None

    for event in events:
        event_type = str(event.get("type", event.get("event", ""))).lower()
        if event_type == "done":
            done_event = event
            continue

        # Accept both direct resolver objects and event envelopes.
        payload = event.get("result") if isinstance(event.get("result"), dict) else event
        if event_type in {"result", "source", "resolver"} or any(
            key in payload for key in ("resolveEngine", "upstreamId", "links", "sources")
        ):
            results.append(normalize_result(payload))

    successes = sum(1 for item in results if item["success"])
    failures = len(results) - successes
    status = "empty" if not results else ("ok" if failures == 0 else "partial")

    return {
        "status": status,
        "request": request.model_dump(by_alias=True, exclude_none=True),
        "total_resolvers": len(results),
        "successful_resolvers": successes,
        "failed_resolvers": failures,
        "results": results,
        "message": "No resolver results were received." if not results else None,
        "upstream_done": done_event,
    }
