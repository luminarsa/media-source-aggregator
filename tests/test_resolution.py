import asyncio

from app import main
from app.schemas import SourceRequest


def _catalogue(provider="movies-x8rr"):
    return {
        "request": {"tmdbId": "1584720", "mediaType": "movie"},
        "results": [
            {
                "id": "resolver-1",
                "success": True,
                "variants": [
                    {
                        "url": "https://cdn.example/video.m3u8",
                        "quality": "1080p",
                        "language_code": "en",
                        "has_subtitles": False,
                    }
                ],
            }
        ],
        "subtitles": [],
        "global_subtitles": [],
        "upstream_event_count": 1,
        "upstream": provider,
    }


def test_one_provider_failure_does_not_discard_other_provider_results(monkeypatch):
    request = SourceRequest(tmdbId="1584720", mediaType="movie")
    cache_writes = []

    async def failed_zxc(_request):
        raise RuntimeError("ZXC temporarily unavailable")

    async def working_x8rr(_request):
        return _catalogue()

    async def record_cache_write(key, value):
        cache_writes.append((key, value))

    monkeypatch.setattr(main, "fetch_zxc_sources", failed_zxc)
    async def working_vyla(_request):
        return _catalogue("vyla-sdk")

    monkeypatch.setattr(main, "fetch_x8rr_sources", working_x8rr)
    monkeypatch.setattr(main, "fetch_vyla_sources", working_vyla)
    monkeypatch.setattr(main.cache, "set_value", record_cache_write)

    result = asyncio.run(main._resolve_and_cache(request, "movie:1584720"))

    assert result["successful_resolvers"] == 2
    assert result["total_variants"] == 2
    assert result["provider_status"][0]["provider"] == "zxc"
    assert result["provider_status"][0]["status"] == "error"
    assert result["provider_status"][1]["provider"] == "movies-x8rr"
    assert result["provider_status"][1]["status"] == "ok"
    assert result["provider_status"][2]["provider"] == "vyla-sdk"
    assert result["provider_status"][2]["status"] == "ok"
    assert len(cache_writes) == 1


def test_all_provider_failures_return_empty_response_without_caching(monkeypatch):
    request = SourceRequest(tmdbId="1584720", mediaType="movie")
    cache_writes = []

    async def failed_zxc(_request):
        raise RuntimeError("ZXC timed out")

    async def failed_x8rr(_request):
        raise RuntimeError("X8RR timed out")

    async def record_cache_write(key, value):
        cache_writes.append((key, value))

    monkeypatch.setattr(main, "fetch_zxc_sources", failed_zxc)
    async def failed_vyla(_request):
        raise RuntimeError("Vyla timed out")

    monkeypatch.setattr(main, "fetch_x8rr_sources", failed_x8rr)
    monkeypatch.setattr(main, "fetch_vyla_sources", failed_vyla)
    monkeypatch.setattr(main.cache, "set_value", record_cache_write)

    result = asyncio.run(main._resolve_and_cache(request, "movie:1584720"))

    assert result["status"] == "empty"
    assert result["results"] == []
    assert len(result["provider_status"]) == 3
    assert all(item["status"] == "error" for item in result["provider_status"])
    assert "No source providers returned playable streams." in result["message"]
    assert cache_writes == []



def test_vyla_cno_and_hdhub_are_prioritized_in_catalogue_and_flat_variants():
    request = SourceRequest(tmdbId="1584720", mediaType="movie")

    def resolver(source, quality):
        return {
            "id": f"vyla-{source}",
            "upstream_id": source,
            "resolve_engine": "vyla-sdk",
            "success": True,
            "variants": [{
                "url": f"https://cdn.example/{source}.m3u8",
                "quality": quality,
                "language_code": "en",
            }],
        }

    result = main._merge_catalogues([{
        "request": request.model_dump(by_alias=True, exclude_none=True),
        "results": [
            resolver("other", "2160p"),
            resolver("hdhub", "720p"),
            resolver("cno", "1080p"),
        ],
        "subtitles": [],
        "global_subtitles": [],
        "upstream": "vyla-sdk",
    }])

    assert [item["upstream_id"] for item in result["results"]] == [
        "cno", "hdhub", "other"
    ]
    assert [item["url"].rsplit("/", 1)[-1] for item in result["variants"]] == [
        "cno.m3u8", "hdhub.m3u8", "other.m3u8"
    ]


def test_cached_catalogue_priority_is_applied_without_re_resolving():
    catalogue = {
        "results": [
            {
                "id": "vyla-other",
                "upstream_id": "other",
                "resolve_engine": "vyla-sdk",
                "variants": [{"url": "https://cdn.example/other.m3u8", "type": "hls", "quality": "2160p"}],
            },
            {
                "id": "vyla-cno",
                "upstream_id": "cno",
                "resolve_engine": "vyla-sdk",
                "variants": [{"url": "https://cdn.example/cno.m3u8", "type": "hls", "quality": "720p"}],
            },
        ],
        "variants": [],
    }

    result = main._prioritize_catalogue(catalogue)

    assert [item["upstream_id"] for item in result["results"]] == ["cno", "other"]
    assert [item["url"] for item in result["variants"]] == [
        "https://cdn.example/cno.m3u8", "https://cdn.example/other.m3u8"
    ]



def test_merge_keeps_resolver_with_no_supported_variants():
    request = SourceRequest(tmdbId="1584720", mediaType="movie")
    result = main._merge_catalogues([{
        "request": request.model_dump(by_alias=True, exclude_none=True),
        "results": [{
            "id": "vidlink", "label": "VidLink", "success": True,
            "metadata": {"provider": "VidLink"},
            "variants": [{
                "url": "https://cdn.example/video.mp4",
                "type": "mp4", "quality": "1080p",
            }],
        }],
        "subtitles": [], "global_subtitles": [], "upstream": "zxc",
    }])

    assert result["total_resolvers"] == 1
    assert result["results"][0]["id"] == "vidlink"
    assert result["results"][0]["variants"] == []
    assert result["results"][0]["success"] is False
    assert result["variants"] == []
    assert result["total_variants"] == 0


def test_cached_catalogue_is_filtered_before_being_returned():
    catalogue = {
        "results": [{
            "id": "vidlink", "success": True,
            "variants": [
                {"url": "https://cdn.example/keep.m3u8", "quality": "1080p"},
                {"url": "https://cdn.example/drop.mp4", "type": "mp4", "quality": "720p"},
            ],
        }],
        "variants": [],
    }
    result = main._prioritize_catalogue(catalogue)
    assert [variant["url"] for variant in result["variants"]] == [
        "https://cdn.example/keep.m3u8"
    ]
    assert result["total_variants"] == 1
