from app.ndjson import parse_ndjson
from app.normalizer import normalize_events
from app.schemas import SourceRequest


def test_parse_ndjson_skips_blank_lines():
    events = parse_ndjson('{"type":"result"}\n\n{"type":"done"}\n')
    assert len(events) == 2
    assert events[0]["type"] == "result"


def test_parse_ndjson_rejects_malformed_line():
    try:
        parse_ndjson('{"type":"result"}\nnot-json')
        assert False, "Expected ValueError"
    except ValueError as exc:
        assert "line 2" in str(exc)


def test_normalizer_preserves_resolver_and_nested_variants():
    request = SourceRequest(tmdbId="128", mediaType="movie")
    events = [
        {"type": "result", "result": {
            "id": "nx-vega", "resolveEngine": "engine-a", "success": True,
            "links": [{"quality": "1080p", "lang": "en"}, {"quality": "720p", "lang": "en"}]
        }},
        {"type": "result", "result": {
            "id": "nx-orion", "resolveEngine": "engine-b", "success": False,
            "error": "not found"
        }},
        {"type": "done", "total": 2}
    ]
    output = normalize_events(request, events)
    assert output["total_resolvers"] == 2
    assert output["successful_resolvers"] == 1
    assert output["failed_resolvers"] == 1
    assert output["results"][0]["id"] == "nx-vega"
    assert len(output["results"][0]["variants"]) == 2
    assert output["results"][1]["id"] == "nx-orion"
    assert output["results"][1]["error"] == "not found"
