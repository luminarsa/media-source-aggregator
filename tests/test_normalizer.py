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
         "success": True, "links": [{"url": "https://cdn.example/one.m3u8", "quality": "1080p", "lang": "en"}, {"url": "https://cdn.example/two.m3u8", "quality": "720p", "lang": "en"}]}},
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


def test_zxc_resolver_proxy_is_preserved_alongside_direct_candidate():
    raw = "/api/stream/proxy?url=https%3A%2F%2Fmb.streamrip.fun%2Fm%2Fopaque%3Ff%3D.m3u8"
    info = describe_url(raw)
    assert info["original_url"] == raw
    assert info["proxy_url"] == "https://zxcstream-mirror.ai.studio" + raw
    assert info["resolver_proxy_url"] == info["proxy_url"]
    assert info["msa_proxy_url"] is None
    assert info["upstream_url"] == "https://mb.streamrip.fun/m/opaque?f=.m3u8"
    assert info["requires_proxy"] is True
    assert info["playback_candidates"] == [
        {"url": info["proxy_url"], "kind": "resolver_proxy"},
        {"url": "https://mb.streamrip.fun/m/opaque?f=.m3u8", "kind": "direct"},
    ]



def test_resolver_owned_proxy_url_and_required_flag_are_preserved():
    request = SourceRequest(tmdbId="128", mediaType="movie")
    events = [{
        "type": "result",
        "result": {
            "id": "x8rr-vidrock",
            "success": True,
            "links": [{
                "url": "https://cdn.example/master.m3u8",
                "proxy_url": "https://movies-x8rr.example/api/proxy?url=https%3A%2F%2Fcdn.example%2Fmaster.m3u8",
                "requires_proxy": True,
                "request_headers": {"Referer": "https://vidrock.example/"},
                "quality": "1080p",
            }],
        },
    }]
    output = normalize_events(request, events)
    variant = output["results"][0]["variants"][0]
    assert variant["url"] == "https://cdn.example/master.m3u8"
    assert variant["proxy_url"].startswith("https://movies-x8rr.example/api/proxy?")
    assert variant["resolver_proxy_url"] == variant["proxy_url"]
    assert variant["requires_proxy"] is True
    assert variant["request_headers"]["Referer"] == "https://vidrock.example/"
    assert variant["url_details"]["playback_candidates"][0]["kind"] == "resolver_proxy"
    assert variant["url_details"]["playback_candidates"][1]["kind"] == "direct"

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
    assert variant["url"] == "https://cdn.example/master.m3u8"
    assert variant["url_details"]["upstream_url"] == "https://cdn.example/master.m3u8"
    assert variant["url_details"]["proxy_url"].startswith("https://zxcstream-mirror.ai.studio/api/stream/proxy?")
    assert variant["url_details"]["requires_proxy"] is True
    assert variant["url_details"]["msa_proxy_url"] is None
    assert variant["subtitles"][0]["url"] == "https://cdn.example/en.vtt"
    assert variant["language_code"] == "en"
    assert variant["subtitles"][0]["language_code"] == "en"
    assert variant["subtitles"][0]["url_details"]["upstream_url"] == "https://cdn.example/en.vtt"
    assert output["english_variants"] == 1
    assert output["variants_with_subtitles"] == 1


def test_tv_multi_audio_and_resolver_subtitles_are_preserved():
    request = SourceRequest(tmdbId="66732", mediaType="tv", season=1, episode=1)
    events = [
        {"type": "result", "result": {
            "id": "nx-orion", "resolveEngine": "nxsha", "success": True,
            "links": [
                {"link": "/api/stream/proxy?url=https%3A%2F%2Fcdn.test%2Fhi.m3u8",
                 "type": "hls", "quality": "480p", "lang": "hi"},
                {"link": "/api/stream/proxy?url=https%3A%2F%2Fcdn.test%2Fen.m3u8",
                 "type": "hls", "quality": "480p", "lang": "en"},
            ],
            "sources": [{
                "id": "orion-1", "url": "/api/stream/proxy?url=https%3A%2F%2Fcdn.test%2Fmaster.m3u8",
                "lang": "hi", "langName": "Hindi", "multiLangs": ["hi", "en"],
            }],
            "dubs": [
                {"lang": "hi", "name": "Hindi dub"},
                {"lang": "en", "name": "English dub"},
            ],
            "subtitles": [
                {"language": "English", "url": "/api/stream/proxy?url=https%3A%2F%2Fcdn.test%2Fresolver-en.srt"},
                {"language": "Français", "url": "/api/stream/proxy?url=https%3A%2F%2Fcdn.test%2Fresolver-fr.srt"},
            ],
        }},
        {"type": "subtitles", "subtitles": [
            {"id": "episode-en-0", "language": "English", "url": "https://subs.test/episode-en.srt"},
            {"id": "episode-fr-1", "language": "French", "url": "https://subs.test/episode-fr.srt"},
        ]},
        {"type": "done", "total": 1, "resolvedCount": 1},
    ]
    output = normalize_events(request, events)
    resolver = output["results"][0]
    assert resolver["capabilities"]["has_english"] is True
    assert {"hi", "en"}.issubset(set(resolver["capabilities"]["languages"]))
    assert len(resolver["subtitles"]) == 2
    assert resolver["variants"][0]["has_subtitles"] is False
    assert resolver["variants"][1]["has_subtitles"] is True
    assert [s["language_code"] for s in resolver["variants"][1]["available_subtitles"]] == ["en"]
    assert resolver["variants"][0]["resolver_subtitles"][0]["origin"] == "resolver"
    assert output["english_variants"] == 2
    assert len(output["global_subtitles"]) == 2
    assert len(output["subtitles"]) == 4
    assert len(output["english_subtitles"]) == 2
    assert output["upstream_done"]["resolvedCount"] == 1


def test_variant_level_resolver_subtitles_are_preserved_and_merged():
    request = SourceRequest(tmdbId="128", mediaType="movie")
    events = [{
        "type": "result",
        "result": {
            "id": "resolver-with-mixed-subtitles",
            "success": True,
            "links": [{
                "url": "https://cdn.test/movie.m3u8",
                "quality": "1080p",
                "lang": "en",
                "subtitles": [{
                    "language": "English",
                    "url": "https://subs.test/variant-en.vtt",
                }],
                "resolver_subtitles": [{
                    "language": "French",
                    "url": "https://subs.test/resolver-fr.srt",
                }],
            }],
            "subtitles": [{
                "language": "Spanish",
                "url": "https://subs.test/resolver-es.srt",
            }],
        },
    }]
    output = normalize_events(request, events)
    variant = output["results"][0]["variants"][0]
    assert {track["language_code"] for track in variant["available_subtitles"]} == {"en"}
    assert variant["has_subtitles"] is True
    assert {track["origin"] for track in variant["available_subtitles"]} == {"variant"}


def test_global_subtitle_event_is_retained_independently_of_resolver_tracks():
    request = SourceRequest(tmdbId="66732", mediaType="tv", season=1, episode=1)
    events = [
        {"type": "subtitles", "subtitles": [{
            "id": "episode-en", "language": "English",
            "url": "https://subs.test/episode-en.srt",
        }]},
        {"type": "result", "result": {
            "id": "episode-source", "success": True,
            "links": [{
                "url": "https://cdn.test/episode.m3u8",
                "quality": "1080p", "lang": "en",
            }],
        }},
        {"type": "done", "total": 1},
    ]
    output = normalize_events(request, events)
    assert len(output["global_subtitles"]) == 1
    assert output["global_subtitles"][0]["language_code"] == "en"
    assert output["global_subtitles"][0]["origin"] == "global"
    # Independent global English subtitles are offered alongside every
    # English-capable video variant, even when they came in another event.
    variant = output["results"][0]["variants"][0]
    assert variant["has_subtitles"] is True
    assert variant["available_subtitles"][0]["url"] == "https://subs.test/episode-en.srt"
    assert output["english_subtitles"][0]["url"] == "https://subs.test/episode-en.srt"


def test_quality_is_inferred_from_resolver_metadata_label_when_quality_is_generic():
    request = SourceRequest(tmdbId="128", mediaType="movie")
    events = [{
        "type": "result",
        "result": {
            "id": "zxc-vidlink",
            "resolveEngine": "stream",
            "success": True,
            "links": [{
                "url": "https://cdn.example/master.m3u8",
                "quality": "watchout",
                "type": "hls",
                "metadata": {"label": "VidLink | 2160p HEVC"},
            }],
        },
    }]
    output = normalize_events(request, events)
    variant = output["results"][0]["variants"][0]
    assert variant["quality"] == "2160p"
    assert output["variants"][0]["quality"] == "2160p"


def test_quality_inference_uses_filename_but_not_signed_expiry_query():
    from app.normalizer import infer_quality

    assert infer_quality(
        "https://cdn.example/Sonic3_Eng_720/index_287.m3u8?Expires=1796672868"
    ) == "720p"
    assert infer_quality(
        "https://cdn.example/master.m3u8?Expires=1796672868"
    ) is None


def test_media_container_is_inferred_but_unsupported_provider_is_retained_empty():
    request = SourceRequest(tmdbId="306520", mediaType="tv", season=1, episode=1)
    output = normalize_events(request, [{
        "type": "result",
        "result": {
            "id": "vidlink", "label": "VidLink", "success": True,
            "metadata": {"provider": "VidLink", "resolverTag": "vidlink-main"},
            "links": [{
                "url": "https://cdn.example/episode.mp4?token=abc",
                "type": "file", "lang": "HEVC", "quality": "480p",
            }],
        },
    }])
    resolver = output["results"][0]
    assert resolver["id"] == "vidlink"
    assert resolver["label"] == "VidLink"
    assert resolver["metadata"]["metadata"]["provider"] == "VidLink"
    assert resolver["success"] is False
    assert resolver["variants"] == []
    assert resolver["capabilities"]["formats"] == []
    assert output["total_resolvers"] == 1
    assert output["total_variants"] == 0
    assert output["status"] == "empty"


def test_only_hls_and_dash_links_survive_without_losing_provider_metadata():
    request = SourceRequest(tmdbId="306520", mediaType="tv", season=1, episode=1)
    output = normalize_events(request, [{
        "type": "result",
        "result": {
            "id": "vidlink", "label": "VidLink", "resolveEngine": "vidlink",
            "success": True, "metadata": {"provider": "VidLink"},
            "links": [
                {"url": "https://cdn.example/master.m3u8", "quality": "1080p",
                 "headers": {"Referer": "https://provider.example/"},
                 "proxy_url": "https://provider.example/api/proxy?id=1"},
                {"url": "https://cdn.example/manifest.mpd", "quality": "720p",
                 "type": "application/dash+xml"},
                {"url": "https://cdn.example/video.mp4", "type": "mp4"},
                {"url": "https://cdn.example/video.m4v", "type": "m4v"},
                {"url": "https://cdn.example/video.webm", "type": "webm"},
                {"url": "https://cdn.example/video.mkv", "type": "mkv"},
            ],
        },
    }])
    resolver = output["results"][0]
    assert resolver["id"] == "vidlink"
    assert resolver["metadata"]["metadata"]["provider"] == "VidLink"
    assert [variant["type"] for variant in resolver["variants"]] == ["hls", "dash"]
    assert resolver["variants"][0]["request_headers"]["Referer"] == "https://provider.example/"
    assert resolver["variants"][0]["provider_proxy_url"] == "https://provider.example/api/proxy?id=1"
    assert output["total_variants"] == 2
    assert output["status"] == "ok"
    assert output["results"][0]["capabilities"]["formats"] == ["hls", "dash"]


def test_hls_or_dash_format_is_detected_inside_zxc_proxy_url():
    request = SourceRequest(tmdbId="128", mediaType="movie")
    output = normalize_events(request, [{
        "type": "result",
        "result": {"id": "zxc-proxy", "success": True, "links": [{
            "url": "/api/stream/proxy?url=https%3A%2F%2Fcdn.example%2Fmanifest.mpd",
        }]},
    }])
    assert output["results"][0]["variants"][0]["type"] == "dash"


def test_m4v_webm_and_mkv_extensions_are_not_mislabelled():
    from app.normalizer import infer_media_type
    assert infer_media_type("https://cdn.example/movie.m4v?token=1", "file") == "m4v"
    assert infer_media_type("https://cdn.example/movie.webm", "mp4") == "webm"
    assert infer_media_type("https://cdn.example/movie.mkv", "mp4") == "mkv"


def test_obvious_non_media_slowdown_endpoint_is_rejected():
    request = SourceRequest(tmdbId="306520", mediaType="tv", season=1, episode=1)
    output = normalize_events(request, [{
        "type": "result",
        "result": {"id": "spam", "success": True, "links": [{
            "url": "https://st.111477.xyz/slowdown", "type": "mp4",
        }]},
    }])
    assert output["results"][0]["success"] is False
    assert output["results"][0]["variants"] == []
    assert output["total_variants"] == 0


def test_provider_owned_proxy_url_is_passed_through_without_lumina_proxy():
    provider_url = "https://www.chillflix.pw/api/cinepro/proxy?px=abc"
    info = describe_url(provider_url, headers={"Referer": "https://www.chillflix.pw/"}, requires_proxy=True)
    assert info["original_url"] == provider_url
    assert info["proxy_url"] is None
    assert info["resolver_proxy_url"] is None
    assert info["msa_proxy_url"] is None
    assert info["requires_proxy"] is False
    assert info["url_kind"] == "provider_proxy"
    assert info["playback_candidates"] == [{"url": provider_url, "kind": "provider_proxy"}]


def test_provider_proxy_is_preserved_alongside_the_direct_media_url():
    provider_url = "https://provider.example/api/proxy?id=123"
    direct_url = "https://cdn.example/video.m3u8"
    info = describe_url(
        direct_url,
        provider_proxy_url=provider_url,
        requires_proxy=True,
    )
    assert info["proxy_url"] == provider_url
    assert info["provider_proxy_url"] == provider_url
    assert info["resolver_proxy_url"] is None
    assert info["requires_proxy"] is True
    assert info["playback_candidates"] == [
        {"url": direct_url, "kind": "direct"},
        {"url": provider_url, "kind": "provider_proxy"},
    ]
