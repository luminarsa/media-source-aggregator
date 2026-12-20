import asyncio
import json

from app.schemas import SourceRequest
from app.zxc_client import iter_zxc_events


class FakeResponse:
    status_code = 200
    headers = {"content-type": "application/x-ndjson"}

    def __init__(self, lines):
        self.lines = lines

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def aread(self):
        return b""

    def aiter_lines(self):
        async def generate():
            for line in self.lines:
                yield line
        return generate()


class FakeClient:
    def __init__(self, *args, **kwargs):
        self.response = FakeResponse([
            json.dumps({
                "type": "result",
                "result": {
                    "id": "resolver-one",
                    "success": True,
                    "links": [{
                        "url": "https://media.example/one.m3u8",
                        "quality": "1080p",
                        "lang": "en",
                    }],
                },
            }),
            json.dumps({
                "type": "subtitles",
                "subtitles": [{
                    "url": "https://media.example/en.vtt",
                    "language": "English",
                }],
            }),
            json.dumps({
                "type": "result",
                "result": {
                    "id": "resolver-two",
                    "success": False,
                    "error": "No source",
                    "links": [],
                },
            }),
            json.dumps({"type": "done", "total": 2}),
        ])

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def stream(self, *args, **kwargs):
        return self.response


def test_zxc_events_are_forwarded_incrementally(monkeypatch):
    async def run_test():
        request = SourceRequest(tmdbId="155", mediaType="movie")

        stream = iter_zxc_events(request)
        first = await anext(stream)
        assert first["type"] == "resolver_result"
        assert first["result"]["id"] == "resolver-one"
        assert first["result"]["variants"][0]["quality"] == "1080p"

        second = await anext(stream)
        assert second["type"] == "subtitle_update"
        assert second["tracks"][0]["language_code"] == "en"

        third = await anext(stream)
        assert third["type"] == "resolver_result"
        assert third["result"]["id"] == "resolver-two"
        assert third["result"]["success"] is False

        fourth = await anext(stream)
        assert fourth["type"] == "upstream_complete"
        await stream.aclose()

    monkeypatch.setattr("app.zxc_client.httpx.AsyncClient", FakeClient)
    asyncio.run(run_test())
