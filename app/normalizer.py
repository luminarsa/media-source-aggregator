import os
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit
from app.schemas import SourceRequest


def _first(*values: Any) -> Any:
    return next((v for v in values if v is not None and v != ""), None)


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else ([] if value is None else [value])


def _language_code(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip().lower().replace("_", "-")
    aliases = {"english": "en", "eng": "en", "en-us": "en", "en-gb": "en",
               "spanish": "es", "french": "fr", "german": "de", "deutsch": "de",
               "portuguese": "pt", "japanese": "ja", "korean": "ko",
               "italian": "it", "russian": "ru", "arabic": "ar",
               "hindi": "hi", "chinese": "zh"}
    return aliases.get(value, value.split("-", 1)[0])


def _http_url(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parsed = urlsplit(value.strip())
        return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)
    except ValueError:
        return False


def describe_url(value: Any) -> dict[str, Any]:
    """Retain the exact URL and expose direct/proxy playback candidates."""
    original = value if isinstance(value, str) else None
    if not original:
        return {"original_url": original, "proxy_url": None, "upstream_url": None,
                "playback_candidates": [], "url_kind": "missing"}
    base = os.getenv("ZXC_BASE_URL", "https://zxcstream-mirror.ai.studio").rstrip("/") + "/"
    raw = original.strip()
    absolute = urljoin(base, raw) if raw.startswith("/") else (raw if _http_url(raw) else None)
    parsed = urlsplit(absolute) if absolute else None
    is_proxy = bool(parsed and parsed.hostname == urlsplit(base).hostname
                    and parsed.path.rstrip("/") == "/api/stream/proxy")
    upstream = None
    if is_proxy and parsed:
        values = parse_qs(parsed.query, keep_blank_values=True).get("url", [])
        candidate = values[0] if values else None
        if _http_url(candidate):
            upstream = candidate
    candidates = []
    if upstream:
        candidates.append({"url": upstream, "kind": "direct"})
    if absolute and _http_url(absolute):
        candidates.append({"url": absolute, "kind": "proxy" if is_proxy else "direct"})
    unique, seen = [], set()
    for item in candidates:
        if item["url"] not in seen:
            seen.add(item["url"])
            unique.append(item)
    return {"original_url": original,
            "proxy_url": absolute if is_proxy or raw.startswith("/") else None,
            "upstream_url": upstream, "playback_candidates": unique,
            "url_kind": "zxc_proxy" if is_proxy else ("direct" if _http_url(raw) else "unknown")}


def _normalize_track(item: Any) -> Any:
    if not isinstance(item, dict):
        return item
    track = dict(item)
    url = _first(item.get("url"), item.get("link"), item.get("file"), item.get("src"))
    if url is not None:
        track["url_details"] = describe_url(url)
    language = _first(item.get("lang"), item.get("language"), item.get("languageCode"))
    if language is not None:
        track["language"] = language
        track["language_code"] = _language_code(language)
    return track


def _variant(item: dict[str, Any]) -> dict[str, Any]:
    url = _first(item.get("url"), item.get("link"), item.get("file"), item.get("src"))
    language = _first(item.get("lang"), item.get("language"))
    subtitles = [_normalize_track(x) for x in _as_list(item.get("subtitles"))]
    return {
        "url": url, "url_details": describe_url(url),
        "quality": _first(item.get("quality"), item.get("resolution")),
        "type": item.get("type"), "language": language,
        "language_name": _first(item.get("langName"), item.get("languageName")),
        "language_code": _language_code(language),
        "audio_tracks": [_normalize_track(x) for x in _as_list(_first(item.get("audio"), item.get("audioTracks"), []))],
        "subtitles": subtitles, "has_subtitles": bool(subtitles),
        "metadata": {k: v for k, v in item.items() if k not in {
            "url", "link", "file", "src", "quality", "resolution", "type", "lang",
            "language", "langName", "languageName", "audio", "audioTracks", "subtitles"}},
    }


def normalize_result(raw: dict[str, Any]) -> dict[str, Any]:
    variants = [_variant(x) for x in _as_list(raw.get("links")) if isinstance(x, dict)]
    if _first(raw.get("link"), raw.get("url")) and not variants:
        variants = [_variant(raw)]
    variants.extend(_variant(x) for x in _as_list(raw.get("sources")) if isinstance(x, dict))
    subtitles = [_normalize_track(x) for x in _as_list(raw.get("subtitles"))]
    dubs = [_normalize_track(x) for x in _as_list(raw.get("dubs"))]
    known = {"id", "upstreamId", "resolveEngine", "engineTag", "label", "success",
             "error", "message", "link", "url", "links", "sources", "subtitles", "dubs", "type"}
    languages = list(dict.fromkeys(v["language_code"] for v in variants if v["language_code"]))
    for dub in dubs:
        if isinstance(dub, dict):
            code = _language_code(_first(dub.get("language"), dub.get("lang"), dub.get("label")))
            if code and code not in languages:
                languages.append(code)
    return {
        "id": raw.get("id"), "upstream_id": raw.get("upstreamId"),
        "resolve_engine": raw.get("resolveEngine"), "engine_tag": raw.get("engineTag"),
        "label": raw.get("label"), "success": bool(raw.get("success", bool(variants))),
        "error": _first(raw.get("error"), raw.get("message")), "format": raw.get("type"),
        "variants": variants, "subtitles": subtitles, "dubs": dubs,
        "capabilities": {
            "languages": languages, "has_english": "en" in languages,
            "has_subtitles": bool(subtitles) or any(v["has_subtitles"] for v in variants),
            "qualities": list(dict.fromkeys(v["quality"] for v in variants if v["quality"])),
            "formats": list(dict.fromkeys(v["type"] for v in variants if v["type"])),
        },
        "metadata": {k: v for k, v in raw.items() if k not in known},
    }


def normalize_events(request: SourceRequest, events: list[dict[str, Any]]) -> dict[str, Any]:
    results, done = [], None
    for event in events:
        event_type = str(event.get("type", event.get("event", ""))).lower()
        if event_type == "done":
            done = event
            continue
        payload = event.get("result")
        if not isinstance(payload, dict):
            payload = event.get("data") if isinstance(event.get("data"), dict) else event
        if event_type in {"result", "source", "resolver"} or any(
            key in payload for key in ("resolveEngine", "upstreamId", "links", "sources")
        ):
            results.append(normalize_result(payload))
    successful = sum(1 for item in results if item["success"])
    variants = [v for item in results for v in item["variants"]]
    english = [v for v in variants if v["language_code"] == "en"]
    return {
        "status": "empty" if not results else ("ok" if successful == len(results) else "partial"),
        "request": request.model_dump(by_alias=True, exclude_none=True),
        "total_resolvers": len(results), "successful_resolvers": successful,
        "failed_resolvers": len(results) - successful, "total_variants": len(variants),
        "english_variants": len(english),
        "variants_with_subtitles": sum(1 for v in variants if v["has_subtitles"]),
        "results": results,
        "message": "No resolver results were received." if not results else None,
        "upstream_done": done,
    }
