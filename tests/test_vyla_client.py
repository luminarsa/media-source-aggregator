from app.normalizer import normalize_events
from app.schemas import SourceRequest
from app.vyla_client import streams_to_events


def test_vyla_sources_are_grouped_as_individual_msa_resolvers():
    events = streams_to_events([
        {
            "source": "4khdhub",
            "label": "4KHDHub",
            "success": True,
            "durationMs": 2161,
            "streams": [
                {
                    "url": "https://cdn.example/movie-2160.mkv",
                    "server": "4KHDHub - Direct R2 2160p",
                    "quality": "2160p",
                    "language": "English",
                    "audioLanguage": "English",
                    "languageSource": "label",
                    "audioLanguages": ["English", "Hindi", "Tamil"],
                    "headers": {"Referer": "https://4khdhub.example/"},
                },
                {
                    "url": "https://hubcloud.example/resolve/abc",
                    "server": "4KHDHub - HubCloud 1080p",
                    "quality": "1080p",
                    "headers": {},
                },
            ],
        },
        {
            "source": "4movies",
            "label": "4Movies",
            "success": True,
            "durationMs": 801,
            "streams": [{
                "url": "https://cdn.example/index.m3u8",
                "server": "4Movies - Multi-Audio [Hindi] · 720p",
                "quality": "720p",
                "type": "hls",
                "language": "Hindi",
                "audioLanguage": "Hindi",
                "audioLanguages": ["Hindi"],
                "headers": {
                    "User-Agent": "Lumina test",
                    "Referer": "https://4movie.example/",
                    "Origin": "https://4movie.example",
                },
                "subtitles": [],
                "subtitleLanguages": ["English"],
                "subtitleSource": "label",
            }],
        },
        {
            "source": "02movie",
            "label": "02Movie",
            "success": False,
            "durationMs": 2652,
            "streams": [],
            "error": "No stream candidates returned",
        },
    ])

    assert len(events) == 4
    assert events[0]["result"]["id"] == "vyla-4khdhub"
    assert events[0]["result"]["resolveEngine"] == "vyla-sdk"
    assert len(events[0]["result"]["links"]) == 2
    assert events[2]["result"]["success"] is False
    assert events[-1] == {"type": "done", "total": 3}

    request = SourceRequest(tmdbId="155", mediaType="movie")
    output = normalize_events(request, events)
    hub = next(item for item in output["results"] if item["upstream_id"] == "4khdhub")
    direct = hub["variants"][0]
    assert direct["quality"] == "2160p"
    assert direct["language"] == "English"
    assert set(direct["multi_languages"]) == {"en", "hi", "ta"}
    assert direct["metadata"]["request_headers"]["Referer"] == "https://4khdhub.example/"
    assert direct["metadata"]["languageSource"] == "label"

    movies = next(item for item in output["results"] if item["upstream_id"] == "4movies")
    hindi = movies["variants"][0]
    assert hindi["language_code"] == "hi"
    assert hindi["metadata"]["request_headers"]["Origin"] == "https://4movie.example"
    assert hindi["metadata"]["subtitleLanguages"] == ["English"]
    # A language hint is not an actual subtitle track URL.
    assert hindi["has_subtitles"] is False



def test_vyla_provider_proxy_metadata_is_forwarded_without_becoming_a_resolver_proxy():
    proxy = "https://vidlink.example/api/proxy?token=source-token"
    direct = "https://cdn.example/video.m3u8"
    events = streams_to_events([{
        "source": "vidlink",
        "label": "VidLink",
        "success": True,
        "streams": [{
            "url": direct,
            "proxy_url": proxy,
            "proxy_required": True,
            "headers": {"Referer": "https://vidlink.example/"},
        }],
    }])
    link = events[0]["result"]["links"][0]
    assert link["url"] == direct
    assert link["proxy_url"] == proxy
    assert link["provider_proxy_url"] == proxy
    assert "resolver_proxy_url" not in link
    assert link["requires_proxy"] is True
    output = normalize_events(SourceRequest(tmdbId="155", mediaType="movie"), events)
    variant = output["results"][0]["variants"][0]
    assert variant["url"] == direct
    assert variant["proxy_url"] == proxy
    assert variant["provider_proxy_url"] == proxy
    assert variant["resolver_proxy_url"] is None
    assert variant["url_details"]["playback_candidates"] == [
        {"url": direct, "kind": "direct"},
        {"url": proxy, "kind": "provider_proxy"},
    ]


def test_vyla_does_not_invent_proxy_when_source_only_returns_direct_url_and_headers():
    direct = "https://cdn.example/video.mp4"
    events = streams_to_events([{
        "source": "fusionmovies",
        "label": "FusionMovies",
        "success": True,
        "streams": [{
            "url": direct,
            "headers": {
                "Referer": "https://fusionmovies.example/",
                "Origin": "https://fusionmovies.example",
            },
        }],
    }])
    link = events[0]["result"]["links"][0]
    assert link["url"] == direct
    assert "proxy_url" not in link
    assert "provider_proxy_url" not in link
    assert "resolver_proxy_url" not in link
    output = normalize_events(SourceRequest(tmdbId="155", mediaType="movie"), events)
    variant = output["results"][0]["variants"][0]
    assert variant["url"] == direct
    assert variant["proxy_url"] is None
    assert variant["provider_proxy_url"] is None
    assert variant["resolver_proxy_url"] is None
    assert variant["url_details"]["playback_candidates"] == [
        {"url": direct, "kind": "direct"}
    ]

def test_vyla_does_not_drop_candidates_with_empty_headers_or_intermediate_urls():
    events = streams_to_events([{
        "source": "4khdhub",
        "label": "4KHDHub",
        "success": True,
        "streams": [
            {
                "url": "https://hubcloud.mov/gpq/example",
                "server": "HubCloud 1080p",
                "quality": "1080p",
                "headers": {},
            },
            {
                "url": "https://cdn.example/video.m3u8",
                "server": "Direct HLS",
                "type": "hls",
                "headers": {"User-Agent": "test"},
            },
        ],
    }])
    links = events[0]["result"]["links"]
    assert len(links) == 2
    assert links[0]["request_headers"] == {}
    assert links[1]["request_headers"]["User-Agent"] == "test"
    assert links[1]["type"] == "hls"


def test_vyla_empty_sources_are_kept_as_failed_resolvers():
    events = streams_to_events([{
        "source": "02movie",
        "label": "02Movie",
        "success": False,
        "streams": [],
        "error": "No stream candidates returned",
    }])
    assert events[0]["result"]["success"] is False
    assert events[0]["result"]["error"] == "No stream candidates returned"
    assert events[0]["result"]["links"] == []
