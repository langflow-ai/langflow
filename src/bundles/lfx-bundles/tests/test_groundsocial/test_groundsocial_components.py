"""Unit tests for the Groundsocial components with mocked HTTP calls.

Requests are intercepted at ``httpx.AsyncClient.get``, so the tests exercise the real
paths, headers, query parameters and error handling of the client.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch
from urllib.parse import quote

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.groundsocial.groundsocial_common import API_BASE_URL
from lfx_bundles.groundsocial.groundsocial_search import SEARCH_PLATFORMS, GroundsocialSearchComponent
from lfx_bundles.groundsocial.groundsocial_thread import GroundsocialThreadComponent
from lfx_bundles.groundsocial.groundsocial_transcript import GroundsocialTranscriptComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "gs_live_test_placeholder_key"  # pragma: allowlist secret

ALL_COMPONENTS = [GroundsocialSearchComponent, GroundsocialThreadComponent, GroundsocialTranscriptComponent]

LISTING = {"kind": "Listing", "data": {"children": [{"kind": "t3", "data": {"id": "abc", "title": "Pooling"}}]}}
THREAD = {"post": {"id": "1y1u285", "title": "A post"}, "comments": [{"id": "c1", "body": "First"}]}
TRANSCRIPT = {
    "kind": "youtube#transcript",
    "videoId": "dQw4w9WgXcQ",
    "languageCode": "en",
    "text": "Hello world. This is a test.",
    "segments": [{"startMs": 0, "durationMs": 2000, "text": "Hello world."}],
}


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _error(status_code: int, code: str, message: str, hint: str = "") -> httpx.Response:
    body = {"error": {"code": code, "message": message, "hint": hint, "retryable": False, "request_id": "req_1"}}
    return _response(status_code, json_body=body)


class _Recorder:
    """Stands in for ``AsyncClient.get``: records each call and answers from a queue."""

    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, _client: Any, url: str, *, params: Any = None, headers: Any = None) -> httpx.Response:
        self.calls.append({"url": url, "params": params or {}, "headers": headers or {}})
        answer = self.responses.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _patched(recorder: _Recorder):
    async def fake_get(client: Any, url: str, **kwargs: Any) -> httpx.Response:
        return await recorder(client, url, **kwargs)

    return patch.object(httpx.AsyncClient, "get", new=fake_get)


def _search(**values) -> GroundsocialSearchComponent:
    component = GroundsocialSearchComponent()
    component.set(**{"api_key": API_KEY, "platform": "reddit", "query": "postgres pooling", **values})
    return component


def _thread(**values) -> GroundsocialThreadComponent:
    component = GroundsocialThreadComponent()
    component.set(**{"api_key": API_KEY, "url": "https://www.reddit.com/r/Python/comments/1y1u285/", **values})
    return component


def _transcript(**values) -> GroundsocialTranscriptComponent:
    component = GroundsocialTranscriptComponent()
    component.set(**{"api_key": API_KEY, "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", **values})
    return component


# --- component metadata ---------------------------------------------------------------


@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_components_are_lfx_components_with_secret_key(component_class):
    component = component_class()
    assert isinstance(component, Component)
    assert component.icon == "Share2"
    assert component.documentation.startswith("https://groundsocial.dev")
    key_input = next(i for i in component.inputs if i.name == "api_key")
    assert key_input.required is True
    assert type(key_input).__name__ == "SecretStrInput"


@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_agent_inputs_are_tool_mode(component_class):
    component = component_class()
    tool_inputs = {i.name for i in component.inputs if getattr(i, "tool_mode", False)}
    assert tool_inputs
    assert "api_key" not in tool_inputs
    assert "timeout" not in tool_inputs


# --- search -------------------------------------------------------------------------


async def test_search_reddit_sends_bearer_key_query_and_limit():
    recorder = _Recorder(_response(json_body=LISTING))
    with _patched(recorder):
        result = await _search(limit=5).search()
    call = recorder.calls[0]
    assert call["url"] == f"{API_BASE_URL}/v1/reddit/search/posts"
    assert call["params"] == {"q": "postgres pooling", "limit": 5}
    assert call["headers"]["Authorization"] == f"Bearer {API_KEY}"
    assert result.data == LISTING


@pytest.mark.parametrize(
    ("platform", "path", "limit_param"),
    [
        ("youtube", "/v1/youtube/search", None),
        ("tiktok", "/v1/tiktok/search/videos", None),
        ("hackernews", "/v1/hackernews/search", "hitsPerPage"),
        ("bluesky", "/v1/bluesky/search/posts", "limit"),
        ("google", "/v1/google/search", "num"),
        ("google_news", "/v1/google/search/news", "num"),
    ],
)
async def test_search_routes_each_platform(platform, path, limit_param):
    recorder = _Recorder(_response(json_body={"items": []}))
    with _patched(recorder):
        await _search(platform=platform, limit=7).search()
    call = recorder.calls[0]
    assert call["url"] == f"{API_BASE_URL}{path}"
    expected = {"q": "postgres pooling"}
    if limit_param:
        expected[limit_param] = 7
    assert call["params"] == expected


def test_every_platform_is_routed():
    assert set(SEARCH_PLATFORMS) == {"reddit", "youtube", "tiktok", "hackernews", "bluesky", "google", "google_news"}


@pytest.mark.parametrize(
    ("platform", "limit", "sent"), [("google_news", 50, 10), ("reddit", 500, 100), ("reddit", -3, 1), ("reddit", 0, 1)]
)
async def test_search_clamps_limit_to_platform_range(platform, limit, sent):
    recorder = _Recorder(_response(json_body={}))
    with _patched(recorder):
        await _search(platform=platform, limit=limit).search()
    params = recorder.calls[0]["params"]
    assert sent in params.values()


async def test_search_rejects_unknown_platform_without_request():
    recorder = _Recorder()
    with _patched(recorder):
        result = await _search(platform="myspace").search()
    assert recorder.calls == []
    assert "Choose a platform" in result.data["error"]


async def test_search_rejects_empty_query_without_request():
    recorder = _Recorder()
    with _patched(recorder):
        result = await _search(query="   ").search()
    assert recorder.calls == []
    assert "search query" in result.data["error"]


# --- thread -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "path_template"),
    [
        ("https://www.reddit.com/r/Python/comments/1y1u285/", "/v1/reddit/posts/{}"),
        ("https://old.reddit.com/r/Python/comments/1y1u285/", "/v1/reddit/posts/{}"),
        ("https://redd.it/1y1u285", "/v1/reddit/posts/{}"),
        ("https://news.ycombinator.com/item?id=8863", "/v1/hackernews/items/{}/comments"),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "/v1/youtube/videos/{}/comments"),
        ("https://youtu.be/dQw4w9WgXcQ", "/v1/youtube/videos/{}/comments"),
        ("https://m.youtube.com/shorts/abc", "/v1/youtube/videos/{}/comments"),
        ("https://www.tiktok.com/@user/video/7300000000000000000", "/v1/tiktok/videos/{}/comments"),
    ],
)
async def test_thread_routes_by_host_and_encodes_url_as_id(url, path_template):
    recorder = _Recorder(_response(json_body=THREAD))
    with _patched(recorder):
        result = await _thread(url=url).get_thread()
    assert recorder.calls[0]["url"] == API_BASE_URL + path_template.format(quote(url, safe=""))
    assert result.data == THREAD


@pytest.mark.parametrize("url", ["https://example.com/post/1", "https://notreddit.com/r/x"])
async def test_thread_rejects_unsupported_hosts_without_request(url):
    recorder = _Recorder()
    with _patched(recorder):
        result = await _thread(url=url).get_thread()
    assert recorder.calls == []
    assert "is not one of them" in result.data["error"]


@pytest.mark.parametrize("url", ["", "reddit.com/r/x", "ftp://reddit.com/x", "http://[::1"])
async def test_thread_rejects_non_http_urls_without_request(url):
    recorder = _Recorder()
    with _patched(recorder):
        result = await _thread(url=url).get_thread()
    assert recorder.calls == []
    assert "absolute http(s) URL" in result.data["error"]


# --- transcript ---------------------------------------------------------------------


async def test_transcript_returns_text_and_sends_language():
    recorder = _Recorder(_response(json_body=TRANSCRIPT))
    url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    with _patched(recorder):
        result = await _transcript(language=" es ").get_transcript()
    call = recorder.calls[0]
    assert call["url"] == f"{API_BASE_URL}/v1/youtube/videos/{quote(url, safe='')}/transcript"
    assert call["params"] == {"language": "es"}
    assert result.text == TRANSCRIPT["text"]
    assert result.data["segments"] == TRANSCRIPT["segments"]


async def test_transcript_leaves_out_empty_language():
    recorder = _Recorder(_response(json_body=TRANSCRIPT))
    with _patched(recorder):
        await _transcript().get_transcript()
    assert recorder.calls[0]["params"] == {}


@pytest.mark.parametrize(
    ("url", "segment"),
    [
        ("https://www.tiktok.com/@user/video/7300000000000000000", "/v1/tiktok/videos/"),
        ("https://www.reddit.com/r/videos/comments/abc123/", "/v1/reddit/posts/"),
    ],
)
async def test_transcript_routes_tiktok_and_reddit(url, segment):
    recorder = _Recorder(_response(json_body={"text": "hi"}))
    with _patched(recorder):
        result = await _transcript(url=url).get_transcript()
    assert recorder.calls[0]["url"].startswith(API_BASE_URL + segment)
    assert recorder.calls[0]["url"].endswith("/transcript")
    assert result.text == "hi"


async def test_transcript_rejects_unsupported_host():
    recorder = _Recorder()
    with _patched(recorder):
        result = await _transcript(url="https://vimeo.com/123").get_transcript()
    assert recorder.calls == []
    assert "is not one of them" in result.data["error"]


# --- errors -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "code", "label"),
    [
        (401, "invalid_api_key", "rejected the API key (401)"),
        (402, "insufficient_credits", "out of credits (402)"),
        (404, "not_found", "Groundsocial API error (404)"),
        (429, "rate_limited", "rate limit exceeded (429)"),
        (500, "internal", "Groundsocial API error (500)"),
    ],
)
async def test_http_errors_become_error_data(status, code, label):
    recorder = _Recorder(_error(status, code, "Something happened.", "Try this."))
    with _patched(recorder):
        result = await _search().search()
    assert label in result.data["error"]
    assert "Something happened. Try this." in result.data["error"]
    assert result.text == result.data["error"]


async def test_missing_key_makes_no_request():
    recorder = _Recorder()
    with _patched(recorder):
        result = await _search(api_key="").search()
    assert recorder.calls == []
    assert "Enter a Groundsocial API key" in result.data["error"]


async def test_timeout_is_reported():
    recorder = _Recorder(httpx.ReadTimeout("slow"))
    with _patched(recorder):
        result = await _search(timeout=5).search()
    assert "timed out after 5 seconds" in result.data["error"]


async def test_transport_error_redacts_key():
    recorder = _Recorder(httpx.ConnectError(f"failed with {API_KEY}"))
    with _patched(recorder):
        result = await _search().search()
    assert API_KEY not in result.data["error"]
    assert "***" in result.data["error"]


async def test_error_detail_redacts_key_before_truncating():
    detail = "x" * 290 + API_KEY
    recorder = _Recorder(_error(400, "bad_request", detail))
    with _patched(recorder):
        result = await _search().search()
    assert "gs_live_test" not in result.data["error"]


async def test_non_json_answer_is_an_error():
    recorder = _Recorder(_response(text="<html>oops</html>"))
    with _patched(recorder):
        result = await _search().search()
    assert "not JSON" in result.data["error"]


async def test_non_object_answer_is_an_error():
    recorder = _Recorder(_response(json_body=[1, 2, 3]))
    with _patched(recorder):
        result = await _search().search()
    assert "not a JSON object" in result.data["error"]
