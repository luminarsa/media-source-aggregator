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
    async def working_vidstuck(_request):
        return _catalogue("vidstuck")

    async def working_vyla(_request):
        return _catalogue("vyla-sdk")

    monkeypatch.setattr(main, "fetch_x8rr_sources", working_x8rr)
    monkeypatch.setattr(main, "fetch_vidstuck_sources", working_vidstuck)
    monkeypatch.setattr(main, "fetch_vyla_sources", working_vyla)
    monkeypatch.setattr(main.cache, "set_value", record_cache_write)

    result = asyncio.run(main._resolve_and_cache(request, "movie:1584720"))

    assert result["successful_resolvers"] == 3
    assert result["total_variants"] == 3
    assert result["provider_status"][0]["provider"] == "zxc"
    assert result["provider_status"][0]["status"] == "error"
    assert result["provider_status"][1]["provider"] == "movies-x8rr"
    assert result["provider_status"][1]["status"] == "ok"
    assert result["provider_status"][2]["provider"] == "vidstuck"
    assert result["provider_status"][3]["provider"] == "vyla-sdk"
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
    async def failed_vidstuck(_request):
        raise RuntimeError("VidStuck timed out")

    async def failed_vyla(_request):
        raise RuntimeError("Vyla timed out")

    monkeypatch.setattr(main, "fetch_x8rr_sources", failed_x8rr)
    monkeypatch.setattr(main, "fetch_vidstuck_sources", failed_vidstuck)
    monkeypatch.setattr(main, "fetch_vyla_sources", failed_vyla)
    monkeypatch.setattr(main.cache, "set_value", record_cache_write)

    result = asyncio.run(main._resolve_and_cache(request, "movie:1584720"))

    assert result["status"] == "empty"
    assert result["results"] == []
    assert len(result["provider_status"]) == 4
    assert all(item["status"] == "error" for item in result["provider_status"])
    assert "No source providers returned playable streams." in result["message"]
    assert cache_writes == []
