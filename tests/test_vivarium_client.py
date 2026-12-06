from app.schemas import SourceRequest
from app.vivarium_client import (
    _is_candidate_playlist_request,
    _is_hls_request,
    build_vivarium_page_url,
    parse_hls_master,
)


def test_vivarium_movie_page_url():
    request = SourceRequest(tmdbId="1400940", mediaType="movie")
    assert build_vivarium_page_url(request) == "https://vivarium.st/m/1400940?w=1"


def test_vivarium_tv_page_url():
    request = SourceRequest(tmdbId="46952", mediaType="tv", season=1, episode=1)
    assert build_vivarium_page_url(request) == "https://vivarium.st/s/j-46952?w=1&s=1&e=1"


def test_vivarium_media_request_detection():
    assert _is_hls_request(
        "https://abc.itsmeowenthankyouforyourservice.online/api/cs/token/master.m3u8"
    )
    assert _is_candidate_playlist_request(
        "https://abc.itsmeowenthankyouforyourservice.online/c?t=token"
    )
    assert not _is_candidate_playlist_request("https://example.com/c?t=token")


def test_parse_hls_master_quality_and_audio_metadata():
    playlist = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="English",LANGUAGE="en",DEFAULT=YES
#EXT-X-STREAM-INF:BANDWIDTH=8000000,RESOLUTION=3840x2160
4k/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=4000000,RESOLUTION=1920x1080
1080/index.m3u8
"""
    parsed = parse_hls_master(playlist)
    assert [item["height"] for item in parsed["available_qualities"]] == [2160, 1080]
    assert parsed["audio_tracks"][0]["language"] == "en"
    assert parsed["audio_tracks"][0]["default"] is True
