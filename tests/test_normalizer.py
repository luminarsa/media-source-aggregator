from app.ndjson import parse_ndjson
from app.normalizer import describe_url, normalize_events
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
        {"type": "result", "result": {"id": "nx-vega", "resolveEngine": "engine-a",
         "success": True, "links": [{"quality": "1080p", "lang": "en"}, {"quality": "720p", "lang": "en"}]}},
        {"type": "result", "result": {"id": "nx-orion", "resolveEngine": "engine-b",
         "success": False, "error": "not found"}},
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


def test_zxc_relative_proxy_url_exposes_both_candidates():
    raw = "/api/stream/proxy?url=https%3A%2F%2Fmb.streamrip.fun%2Fm%2Fopaque%3Ff%3D.m3u8"
    info = describe_url(raw)
    assert info["original_url"] == raw
    assert info["proxy_url"].startswith("https://zxcstream-mirror.ai.studio/api/stream/proxy?")
    assert info["upstream_url"] == "https://mb.streamrip.fun/m/opaque?f=.m3u8"
    assert [x["kind"] for x in info["playback_candidates"]] == ["direct", "proxy"]


def test_direct_url_is_not_unwrapped_or_changed():
    raw = "https://cdn.example.test/master.m3u8?token=a%2Fb"
    info = describe_url(raw)
    assert info["original_url"] == raw
    assert info["proxy_url"] is None
    assert info["upstream_url"] is None
    assert info["playback_candidates"] == [{"url": raw, "kind": "direct"}]


def test_subtitle_tracks_are_enriched_and_english_is_detected():
    request = SourceRequest(tmdbId="128", mediaType="movie")
    events = [{"type": "result", "result": {"id": "resolver", "success": True, "links": [{
        "url": "/api/stream/proxy?url=https%3A%2F%2Fcdn.example%2Fmaster.m3u8",
        "quality": "1080p", "lang": "English",
        "subtitles": [{"url": "/api/stream/proxy?url=https%3A%2F%2Fcdn.example%2Fen.vtt",
                       "language": "English"}]}]}}]
    output = normalize_events(request, events)
    variant = output["results"][0]["variants"][0]
    assert variant["url"].startswith("/api/stream/proxy?")
    assert variant["language_code"] == "en"
    assert variant["subtitles"][0]["language_code"] == "en"
    assert variant["subtitles"][0]["url_details"]["upstream_url"] == "https://cdn.example/en.vtt"
    assert output["english_variants"] == 1
    assert output["variants_with_subtitles"] == 1
