from urllib.parse import urlsplit

from app.proxy import _decode, _rewrite_manifest, build_proxy_url


def test_build_proxy_url_signs_original_url_and_headers(monkeypatch):
    monkeypatch.setenv("STREAM_PROXY_SECRET", "test-secret")
    monkeypatch.setenv("STREAM_PROXY_BASE_URL", "https://msa.example.test")
    original = "https://cdn.example.test/master.m3u8"
    headers = {"Referer": "https://provider.example.test/", "Authorization": "Bearer test"}
    proxy_url = build_proxy_url(original, headers)

    assert proxy_url.startswith("https://msa.example.test/api/proxy/stream/")
    token = urlsplit(proxy_url).path.rsplit("/", 1)[-1]
    payload = _decode(token)
    assert payload["url"] == original
    assert payload["headers"] == headers


def test_build_proxy_url_is_disabled_without_secret(monkeypatch):
    monkeypatch.delenv("STREAM_PROXY_SECRET", raising=False)
    assert build_proxy_url("https://cdn.example.test/video.m3u8") is None


def test_hls_manifest_rewrites_relative_segments_and_uri_attributes(monkeypatch):
    monkeypatch.setenv("STREAM_PROXY_SECRET", "test-secret")
    monkeypatch.setenv("STREAM_PROXY_BASE_URL", "https://msa.example.test")
    manifest = (
        "#EXTM3U\n"
        '#EXT-X-KEY:METHOD=AES-128,URI="keys/key.bin"\n'
        "#EXTINF:6.0,\n"
        "segments/0001.ts\n"
    )
    rewritten = _rewrite_manifest(
        manifest,
        "https://cdn.example.test/path/master.m3u8",
        {"Referer": "https://provider.example.test/"},
    )

    assert "https://msa.example.test/api/proxy/stream/" in rewritten
    assert "keys/key.bin" not in rewritten
    assert "segments/0001.ts" not in rewritten
    assert "#EXTM3U" in rewritten
