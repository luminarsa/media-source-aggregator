from app.movies_x8rr_client import streams_to_events


def test_streams_are_grouped_by_provider_and_keep_playback_metadata():
    events = streams_to_events([
        {
            "url": "https://cdn.example/master.m3u8",
            "type": "hls",
            "quality": "1080p",
            "provider": "vidrock",
            "providerName": "VidRock Alpha",
            "headers": {"Referer": "https://player.example/"},
        },
        {
            "url": "https://cdn.example/720.m3u8",
            "type": "hls",
            "quality": "720p",
            "provider": "vidrock",
            "providerName": "VidRock Alpha",
        },
        {
            "url": "https://cdn.other/video.mp4",
            "type": "file",
            "provider": "vidzee",
            "providerName": "VidZee English",
        },
    ])

    assert len(events) == 3  # two resolver groups plus done
    assert events[0]["result"]["resolveEngine"] == "movies-x8rr"
    assert len(events[0]["result"]["links"]) == 2
    assert events[0]["result"]["links"][0]["request_headers"]["Referer"].startswith("https://")
    assert events[1]["result"]["upstreamId"] == "vidzee"
    assert events[-1]["type"] == "done"


def test_invalid_and_non_http_streams_are_ignored():
    events = streams_to_events([
        None,
        {"url": "javascript:alert(1)", "provider": "bad"},
        {"url": "", "provider": "empty"},
    ])
    assert events == [{"type": "done", "total": 0}]


def test_normalized_catalogue_preserves_headers_and_existing_shape():
    from app.normalizer import normalize_events
    from app.schemas import SourceRequest

    request = SourceRequest(tmdbId="128", mediaType="movie")
    events = streams_to_events([{
        "url": "https://cdn.example/master.m3u8",
        "type": "hls",
        "quality": "1080p",
        "provider": "vidrock",
        "providerName": "VidRock",
        "headers": {"Referer": "https://player.example/"},
    }])
    catalogue = normalize_events(request, events)

    assert catalogue["status"] == "ok"
    assert catalogue["total_resolvers"] == 1
    assert catalogue["total_variants"] == 1
    variant = catalogue["results"][0]["variants"][0]
    assert variant["url"] == "https://cdn.example/master.m3u8"
    assert variant["metadata"]["request_headers"]["Referer"] == "https://player.example/"
    assert {"status", "request", "total_resolvers", "successful_resolvers",
            "failed_resolvers", "results", "subtitles"} <= catalogue.keys()
