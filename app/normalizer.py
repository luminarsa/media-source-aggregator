from typing import Any
from app.schemas import SourceRequest

def _first(*values: Any) -> Any:
    return next((v for v in values if v is not None and v != ""), None)

def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else ([] if value is None else [value])

def _variant(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "url": _first(item.get("url"), item.get("link"), item.get("file")),
        "quality": _first(item.get("quality"), item.get("resolution")),
        "type": item.get("type"),
        "language": _first(item.get("lang"), item.get("language")),
        "language_name": _first(item.get("langName"), item.get("languageName")),
        "audio_tracks": _as_list(_first(item.get("audio"), item.get("audioTracks"), [])),
        "subtitles": _as_list(item.get("subtitles")),
        "metadata": {k:v for k,v in item.items() if k not in {
            "url","link","file","quality","resolution","type","lang","language",
            "langName","languageName","audio","audioTracks","subtitles"}},
    }

def normalize_result(raw: dict[str, Any]) -> dict[str, Any]:
    links = _as_list(raw.get("links"))
    variants = [_variant(x) for x in links if isinstance(x, dict)]
    if _first(raw.get("link"), raw.get("url")) and not variants:
        variants = [_variant(raw)]
    variants.extend(_variant(x) for x in _as_list(raw.get("sources")) if isinstance(x, dict))
    known = {"id","upstreamId","resolveEngine","engineTag","label","success","error",
             "message","link","url","links","sources","subtitles","dubs","type"}
    return {
        "id":raw.get("id"), "upstream_id":raw.get("upstreamId"),
        "resolve_engine":raw.get("resolveEngine"), "engine_tag":raw.get("engineTag"),
        "label":raw.get("label"), "success":bool(raw.get("success", bool(variants))),
        "error":_first(raw.get("error"),raw.get("message")), "format":raw.get("type"),
        "variants":variants, "subtitles":_as_list(raw.get("subtitles")),
        "dubs":_as_list(raw.get("dubs")),
        "metadata":{k:v for k,v in raw.items() if k not in known},
    }

def normalize_events(request: SourceRequest, events: list[dict[str, Any]]) -> dict[str, Any]:
    results=[]; done=None
    for event in events:
        event_type=str(event.get("type",event.get("event",""))).lower()
        if event_type=="done":
            done=event; continue
        payload=event.get("result")
        if not isinstance(payload,dict):
            payload=event.get("data") if isinstance(event.get("data"),dict) else event
        if event_type in {"result","source","resolver"} or any(
            k in payload for k in ("resolveEngine","upstreamId","links","sources")):
            results.append(normalize_result(payload))
    ok=sum(1 for x in results if x["success"]); failed=len(results)-ok
    return {"status":"empty" if not results else ("ok" if not failed else "partial"),
            "request":request.model_dump(by_alias=True,exclude_none=True),
            "total_resolvers":len(results),"successful_resolvers":ok,
            "failed_resolvers":failed,"results":results,
            "message":"No resolver results were received." if not results else None,
            "upstream_done":done}
