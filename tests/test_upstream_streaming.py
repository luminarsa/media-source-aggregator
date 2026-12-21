import asyncio
import json

from app.schemas import SourceRequest
from app.upstream_streaming import (
    _iter_sse_events,
    _normalize_vyla_result,
    _normalize_x8rr_result,
)


class FakeSseResponse:
    def __init__(self, lines):
        self.lines = lines

    async def aiter_lines(self):
        for line in self.lines:
            yield line


def test_sse_parser_collects_complete_data_frames():
    async def run():
        response = FakeSseResponse([
            ": keep-alive",
            "event: resolver_result",
            'data: {"result":{"id":"r1","success":true}}',
            "",
            'data: {"type":"complete","total":1}',
            "",
        ])
        events = [event async for event in _iter_sse_events(response)]
        assert events[0]["type"] == "resolver_result"
        assert events[0]["result"]["id"] == "r1"
        assert events[1]["type"] == "complete"

    asyncio.run(run())


def test_vyla_resolver_is_normalized_individually():
    request = SourceRequest(tmdbId="155", mediaType="movie")
    result = {
        "source": "resolver-one",
        "label": "Vyla Resolver One",
        "success": True,
        "streams": [{
            "url": "https://media.example/one.m3u8",
            "quality": "1080p",
            "language": "English",
            "type": "hls",
            "headers": {"Referer": "https://provider.example/"},
        }],
    }

    normalized = _normalize_vyla_result(request, result)

    assert len(normalized) == 1
    assert normalized[0]["id"] == "vyla-resolver-one"
    assert normalized[0]["variants"][0]["url"] == "https://media.example/one.m3u8"
    assert normalized[0]["variants"][0]["quality"] == "1080p"


def test_x8rr_resolver_streams_are_normalized_individually():
    request = SourceRequest(tmdbId="155", mediaType="movie")
    result = {
        "resolverId": "hexa",
        "label": "Hexa Alpha",
        "streams": [{
            "url": "https://media.example/hexa.m3u8",
            "provider": "hexa",
            "providerName": "Hexa Alpha",
            "quality": "2160p",
        }],
    }

    normalized = _normalize_x8rr_result(request, result)

    assert len(normalized) == 1
    assert normalized[0]["id"] == "movies-x8rr-hexa"
    assert normalized[0]["variants"][0]["url"] == "https://media.example/hexa.m3u8"
    assert normalized[0]["variants"][0]["quality"] == "2160p"


def test_x8rr_already_normalized_result_is_not_wrapped_again():
    request = SourceRequest(tmdbId="155", mediaType="movie")
    result = {
        "id": "movies-x8rr-hexa",
        "resolve_engine": "movies-x8rr",
        "success": True,
        "variants": [{"url": "https://media.example/one.m3u8"}],
    }

    normalized = _normalize_x8rr_result(request, result)
    assert len(normalized) == 1
    assert normalized[0]["id"] == "movies-x8rr-hexa"
    assert normalized[0]["variants"][0]["type"] == "hls"
    assert normalized[0]["success"] is True



def test_x8rr_cached_sse_event_envelope_is_normalized_individually():
    request = SourceRequest(tmdbId="155", mediaType="movie")
    # X8RR cache-hit events carry resolverId/resolverName/streams at the
    # top level rather than nesting the resolver under "result".
    event = {
        "type": "resolver_result",
        "requestId": "cached-request",
        "resolverId": "hexa",
        "resolverName": "Hexa",
        "sequence": 1,
        "completedResolvers": 1,
        "totalResolvers": 17,
        "streams": [{
            "url": "https://media.example/cached-hexa.m3u8",
            "provider": "hexa",
            "providerName": "Hexa",
            "quality": "1080p",
            "type": "hls",
        }],
        "cached": True,
    }

    raw_result = event.get("result")
    if raw_result is None:
        raw_result = event.get("data")
    if raw_result is None and isinstance(event.get("streams"), list):
        raw_result = {
            "resolverId": event.get("resolverId"),
            "label": event.get("resolverName") or event.get("resolverId"),
            "streams": event.get("streams"),
            "cached": event.get("cached", False),
        }

    normalized = _normalize_x8rr_result(request, raw_result)

    assert len(normalized) == 1
    assert normalized[0]["id"] == "movies-x8rr-hexa"
    assert normalized[0]["success"] is True
    assert normalized[0]["variants"][0]["url"] == "https://media.example/cached-hexa.m3u8"
    assert normalized[0]["variants"][0]["quality"] == "1080p"



def test_vyla_provider_is_retained_when_it_only_returns_unsupported_links():
    request = SourceRequest(tmdbId="155", mediaType="movie")
    result = {
        "source": "vidlink",
        "label": "VidLink",
        "success": True,
        "streams": [{
            "url": "https://media.example/movie.webm",
            "quality": "1080p",
            "type": "webm",
        }],
    }
    normalized = _normalize_vyla_result(request, result)
    assert len(normalized) == 1
    assert normalized[0]["label"] == "VidLink"
    assert normalized[0]["variants"] == []
    assert normalized[0]["success"] is False



def test_x8rr_empty_stream_list_still_returns_resolver_entry():
    request = SourceRequest(tmdbId="155", mediaType="movie")
    result = {
        "resolverId": "vidlink",
        "label": "VidLink",
        "streams": [],
        "cached": True,
    }
    normalized = _normalize_x8rr_result(request, result)
    assert len(normalized) == 1
    assert normalized[0]["id"] == "movies-x8rr-vidlink"
    assert normalized[0]["label"] == "VidLink"
    assert normalized[0]["variants"] == []
    assert normalized[0]["success"] is False



def test_x8rr_already_normalized_unsupported_variant_is_filtered_but_resolver_remains():
    request = SourceRequest(tmdbId="155", mediaType="movie")
    result = {
        "id": "movies-x8rr-vidlink",
        "resolve_engine": "movies-x8rr",
        "label": "VidLink",
        "success": True,
        "variants": [{"url": "https://media.example/one.mp4", "type": "mp4"}],
    }
    normalized = _normalize_x8rr_result(request, result)
    assert len(normalized) == 1
    assert normalized[0]["label"] == "VidLink"
    assert normalized[0]["variants"] == []
    assert normalized[0]["success"] is False
