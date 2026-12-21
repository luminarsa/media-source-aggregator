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



def test_x8rr_provider_proxy_metadata_is_forwarded_without_creating_an_x8rr_proxy():
    proxy = "https://vidrock.example/api/proxy?token=provider-token"
    direct = "https://cdn.example/master.m3u8"
    events = streams_to_events([{
        "provider": "vidrock",
        "providerName": "VidRock",
        "url": direct,
        "proxy_url": proxy,
        "requires_proxy": True,
        "headers": {"Referer": "https://vidrock.example/"},
    }])
    link = events[0]["result"]["links"][0]
    assert link["url"] == direct
    assert link["proxy_url"] == proxy
    assert link["provider_proxy_url"] == proxy
    assert "resolver_proxy_url" not in link
    assert link["requires_proxy"] is True
    from app.normalizer import normalize_events
    from app.schemas import SourceRequest
    output = normalize_events(SourceRequest(tmdbId="128", mediaType="movie"), events)
    variant = output["results"][0]["variants"][0]
    assert variant["url"] == direct
    assert variant["provider_proxy_url"] == proxy
    assert variant["resolver_proxy_url"] is None
    assert variant["url_details"]["playback_candidates"] == [
        {"url": direct, "kind": "direct"},
        {"url": proxy, "kind": "provider_proxy"},
    ]

def test_empty_x8rr_result_still_has_done_event():
    assert streams_to_events([]) == [{"type": "done", "total": 0}]


def test_x8rr_tv_language_quality_and_signed_urls_are_normalized():
    streams = [
        {
            "url": "https://img1.fcxmb.com/hls/episode/720/index_266.m3u8?Expires=1796672542&Signature=signed",
            "type": "hls",
            "provider": "vidzee",
            "providerName": "VidZee English",
            "headers": {"Referer": "https://player.vidzee.wtf/", "Origin": "https://player.vidzee.wtf"},
        },
        {
            "url": "https://img1.hscow.com/hls_mps/episode/480/index_287.m3u8?Expires=1796673530&Signature=signed",
            "type": "hls",
            "provider": "vidrock",
            "providerName": "VidRock Vega (Hindi)",
            "headers": {"Referer": "https://vidrock.net/", "Origin": "https://vidrock.net"},
        },
        {
            "url": "https://bcdn.example/cms_4k/episode.mp4?sign=abc&t=1796644514",
            "type": "file",
            "quality": "2160p",
            "provider": "vidlink",
            "providerName": "VidLink (HEVC)",
            "headers": {"User-Agent": "okhttp/4.12.0", "Referer": None},
        },
    ]
    events = streams_to_events(streams)
    assert len(events) == 4  # three provider groups plus done
    english = events[0]["result"]["links"][0]
    assert english["quality"] == "720p"
    assert english["lang"] == "English"
    assert english["url"].endswith("&Signature=signed")
    assert english["request_headers"]["Origin"] == "https://player.vidzee.wtf/"
    hindi = events[1]["result"]["links"][0]
    assert hindi["quality"] == "480p"
    assert hindi["lang"] == "Hindi"
    assert hindi["langName"] == "Hindi"
    hevc = events[2]["result"]["links"][0]
    assert hevc["quality"] == "2160p"
    assert hevc["type"] == "file"
    assert hevc["request_headers"]["User-Agent"] == "okhttp/4.12.0"


def test_x8rr_tv_streams_normalize_to_descending_quality():
    from app.normalizer import normalize_events
    from app.schemas import SourceRequest

    streams = [
        {"url": "https://cdn.example/720/index.m3u8", "type": "hls",
         "provider": "vidzee", "providerName": "VidZee English"},
        {"url": "https://cdn.example/480/index.m3u8", "type": "hls",
         "provider": "vidrock", "providerName": "VidRock Vega (Hindi)"},
        {"url": "https://cdn.example/2160/movie.mp4", "type": "file",
         "quality": "2160p", "provider": "vidlink", "providerName": "VidLink"},
    ]
    request = SourceRequest(tmdbId="66732", mediaType="tv", season=1, episode=1)
    output = normalize_events(request, streams_to_events(streams))
    qualities = [v["quality"] for resolver in output["results"] for v in resolver["variants"]]
    assert qualities == ["720p", "480p"]
    vidlink = next(item for item in output["results"] if item["upstream_id"] == "vidlink")
    assert vidlink["variants"] == []
    assert vidlink["success"] is False
    assert output["request"]["mediaType"] == "tv"
    assert output["request"]["season"] == 1
    assert output["request"]["episode"] == 1


def test_x8rr_cms_4k_path_is_exposed_as_2160p_in_tv_catalogue():
    from app.normalizer import normalize_events
    from app.schemas import SourceRequest

    streams = [
        {
            "provider": "vidlink",
            "providerName": "VidLink (HEVC)",
            "url": "https://bcdn.hakunaymatata.com/cms_4k/29912a05bfd8f6a93b837c365d580d95.mp4?sign=abc&t=1796644514",
            "type": "file",
            "headers": {"User-Agent": "okhttp/4.12.0", "Referer": None},
        },
        {
            "provider": "vidlink",
            "providerName": "VidLink (HEVC)",
            "url": "https://bcdn.hakunaymatata.com/resource/h265/4b9b728fa2c9a7fa506b22cd4f9bac38.mp4?sign=abc",
            "type": "file",
            "quality": "1080p",
        },
    ]
    request = SourceRequest(tmdbId="171802", mediaType="tv", season=1, episode=1)
    output = normalize_events(request, streams_to_events(streams))

    vidlink = next(
        resolver for resolver in output["results"]
        if resolver["upstream_id"] == "vidlink"
    )
    assert vidlink["variants"] == []
    assert vidlink["success"] is False
    assert output["variants"] == []
    assert output["status"] == "empty"



def test_x8rr_infers_2160p_from_cms_4k_path_without_quality():
    streams = [
        {
            "url": "https://bcdn.example/cms_4k/episode.mp4?sign=abc",
            "provider": "vidlink",
            "providerName": "VidLink (HEVC)",
        }
    ]
    events = streams_to_events(streams)
    link = events[0]["result"]["links"][0]
    assert link["quality"] == "2160p"
    assert link["type"] == "file"
    assert link["url"] == streams[0]["url"]


def test_x8rr_accepts_whitespace_around_stream_urls():
    streams = [
        {
            "url": "  https://cdn.example/720/index.m3u8?token=abc  ",
            "provider": "vidzee",
            "providerName": "VidZee English",
        }
    ]
    events = streams_to_events(streams)
    assert events[0]["result"]["links"][0]["url"] == streams[0]["url"].strip()
    assert events[0]["result"]["links"][0]["quality"] == "720p"


def test_x8rr_infers_quality_from_filename_tokens_and_merges_duplicate_provider_urls():
    streams = [
        {"provider": "vidzee", "providerName": "VidZee Peak",
         "url": "https://img1.hscow.com/myhls_mps/2025/1/Sonic3_Eng_720/index_287.m3u8?Expires=1796672868"},
        {"provider": "vidzee", "providerName": "VidZee Hindi",
         "url": "https://img1.hscow.com/myhls_mps/2025/1/Sonic3_Eng_720/index_287.m3u8?Expires=1796672868"},
        {"provider": "vidzee", "providerName": "VidZee English",
         "url": "https://img1.hscow.com/myhls_mps/2025/1/Sonic3_Eng_720/index_287.m3u8?Expires=1796672868"},
    ]
    events = streams_to_events(streams)
    assert len(events) == 2
    result = events[0]["result"]
    assert result["id"] == "movies-x8rr-vidzee"
    assert len(result["links"]) == 1
    assert result["links"][0]["quality"] == "720p"
    assert set(result["links"][0]["multiLangs"]) >= {"English", "Hindi"}
    assert len(result["metadata"]["provider_names"]) == 3


def test_x8rr_keeps_same_url_when_request_headers_differ():
    streams = [
        {"provider": "vidzee", "providerName": "VidZee English",
         "url": "https://cdn.example/720/master.m3u8",
         "headers": {"Referer": "https://one.example"}},
        {"provider": "vidzee", "providerName": "VidZee Hindi",
         "url": "https://cdn.example/720/master.m3u8",
         "headers": {"Referer": "https://two.example"}},
    ]
    events = streams_to_events(streams)
    assert len(events[0]["result"]["links"]) == 2
