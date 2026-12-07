from app.x8rr_client import streams_to_events


def test_external_x8rr_streams_are_grouped_and_headers_preserved():
    events = streams_to_events([
        {
            "provider": "vidrock", "providerName": "VidRock",
            "url": "https://cdn.example/master.m3u8", "type": "hls",
            "language": "en", "quality": "1080p",
            "headers": {"Referer": "https://vidrock.example/"},
            "subtitles": [{"url": "https://subs.example/en.vtt", "language": "English"}],
        },
        {
            "provider": "vidrock", "providerName": "VidRock",
            "url": "https://cdn.example/720.m3u8", "type": "hls",
        },
        {
            "provider": "vidlink", "providerName": "VidLink",
            "url": "https://cdn.example/movie.mp4", "type": "file",
        },
        {"provider": "invalid", "url": "not-a-url"},
    ])
    assert len(events) == 3
    first = events[0]["result"]
    assert first["upstreamId"] == "vidrock"
    assert first["resolveEngine"] == "movies-x8rr"
    assert len(first["links"]) == 2
    assert first["links"][0]["request_headers"]["Referer"] == "https://vidrock.example/"
    assert first["links"][0]["subtitles"][0]["language"] == "English"
    assert events[1]["result"]["upstreamId"] == "vidlink"
    assert events[-1] == {"type": "done", "total": 2}


def test_empty_x8rr_result_still_has_done_event():
    assert streams_to_events([]) == [{"type": "done", "total": 0}]
