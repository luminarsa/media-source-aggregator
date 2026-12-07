from app.movies_x8rr_client import streams_to_events


def test_streams_to_events_groups_providers_and_preserves_headers():
    events = streams_to_events([
        {"provider": "vidlink", "providerName": "VidLink", "url": "https://cdn.example/master.m3u8",
         "type": "hls", "headers": {"Referer": "https://vidlink.example/"}},
        {"provider": "vidlink", "providerName": "VidLink", "url": "https://cdn.example/720.m3u8",
         "type": "hls"},
        {"provider": "vidrock", "providerName": "VidRock", "url": "https://cdn.example/file.mp4",
         "type": "file"},
        {"provider": "ignored", "url": "not-a-url"},
    ])
    assert len(events) == 3
    assert events[0]["result"]["upstreamId"] == "vidlink"
    assert len(events[0]["result"]["links"]) == 2
    assert events[0]["result"]["links"][0]["request_headers"]["Referer"] == "https://vidlink.example/"
    assert events[1]["result"]["upstreamId"] == "vidrock"
    assert events[-1]["type"] == "done"


def test_empty_scrape_has_terminal_event():
    assert streams_to_events([]) == [{"type": "done", "total": 0}]
