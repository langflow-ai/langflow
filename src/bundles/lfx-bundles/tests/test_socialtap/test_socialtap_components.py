"""Unit tests for the SocialTap components with mocked HTTP calls.

Requests are intercepted at ``httpx.AsyncClient.get``, so the tests exercise the real
paths, headers, query parameters and error handling of the client.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.socialtap.socialtap_comments import SocialTapCommentsComponent
from lfx_bundles.socialtap.socialtap_common import API_BASE_URL
from lfx_bundles.socialtap.socialtap_posts import SocialTapPostsComponent
from lfx_bundles.socialtap.socialtap_profile import SocialTapProfileComponent
from lfx_bundles.socialtap.socialtap_search import SocialTapSearchPostsComponent
from lfx_bundles.socialtap.socialtap_transcript import SocialTapTranscriptComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "st_live_test_placeholder_key"  # pragma: allowlist secret

ALL_COMPONENTS = [
    SocialTapProfileComponent,
    SocialTapPostsComponent,
    SocialTapCommentsComponent,
    SocialTapTranscriptComponent,
    SocialTapSearchPostsComponent,
]

PROFILE = {"platform": "tiktok", "username": "nasa", "display_name": "NASA", "bio": "Explore the universe."}
TRANSCRIPT = {"platform": "youtube", "id": "jNQXAC9IVRw", "language": "en", "text": "All right, so here we are."}
POSTS = [
    {"platform": "tiktok", "id": "1", "text": "First post", "metrics": {"like_count": 10}},
    {"platform": "tiktok", "id": "2", "text": None, "metrics": {"like_count": None}},
]
PAGE = {"has_more": True, "next_cursor": "next-page", "next_cursor_expires_at": None, "end_reason": None}


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _ok(data: Any, page: dict | None = None) -> httpx.Response:
    body: dict[str, Any] = {"data": data, "meta": {"credits_charged": 1, "credits_remaining": 99}}
    if page is not None:
        body["page"] = page
    return _response(json_body=body)


def _error(status_code: int, code: str, message: str) -> httpx.Response:
    return _response(status_code, json_body={"error": {"code": code, "message": message, "retryable": False}})


def _component(component_class, **values):
    component = component_class()
    component.set(**{"api_key": API_KEY, **values})
    component._pre_run_setup()
    return component


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
class TestMetadata:
    def test_inputs_do_not_shadow_component_attributes(self, component_class) -> None:
        shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
        assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"

    def test_metadata_and_required_key(self, component_class) -> None:
        component = component_class()
        assert component.icon == "SocialTap"
        assert component.documentation.startswith("https://socialtap.dev/docs/")
        api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
        assert api_key.required is True


@pytest.mark.unit
class TestProfile:
    async def test_returns_profile_and_sends_key_header(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_ok(PROFILE)) as get:
            result = await _component(SocialTapProfileComponent, platform="tiktok", handle=" @nasa ").get_profile()

        assert get.call_args.args[0] == f"{API_BASE_URL}/v1/tiktok/profile"
        assert get.call_args.kwargs["params"] == {"handle": "@nasa"}
        assert get.call_args.kwargs["headers"]["x-api-key"] == API_KEY
        assert result.data == PROFILE

    @pytest.mark.parametrize(
        ("values", "message"),
        [
            ({"platform": "myspace", "handle": "nasa"}, "Choose a platform"),
            ({"platform": "tiktok", "handle": "  "}, "Enter a handle"),
            ({"platform": "tiktok", "handle": "nasa", "api_key": ""}, "Enter a SocialTap API key"),
        ],
    )
    async def test_bad_input_sends_no_request(self, values, message) -> None:
        with patch("httpx.AsyncClient.get") as get:
            result = await _component(SocialTapProfileComponent, **values).get_profile()

        get.assert_not_called()
        assert message in result.data["error"]


@pytest.mark.unit
class TestTranscript:
    async def test_returns_transcript_text(self) -> None:
        url = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
        with patch("httpx.AsyncClient.get", return_value=_ok(TRANSCRIPT)) as get:
            result = await _component(SocialTapTranscriptComponent, platform="youtube", url=url).get_transcript()

        assert get.call_args.args[0] == f"{API_BASE_URL}/v1/youtube/transcript"
        assert get.call_args.kwargs["params"] == {"url": url}
        assert result.text == TRANSCRIPT["text"]


@pytest.mark.unit
class TestLists:
    @pytest.mark.parametrize(
        ("component_class", "values", "method", "path", "params"),
        [
            (
                SocialTapPostsComponent,
                {"platform": "tiktok", "handle": "nasa"},
                "get_posts",
                "/v1/tiktok/posts",
                {"handle": "nasa"},
            ),
            (
                SocialTapCommentsComponent,
                {"platform": "youtube", "url": "https://youtu.be/jNQXAC9IVRw", "cursor": "c2"},
                "get_comments",
                "/v1/youtube/comments",
                {"url": "https://youtu.be/jNQXAC9IVRw", "cursor": "c2"},
            ),
            (
                SocialTapSearchPostsComponent,
                {"platform": "reddit", "query": "langflow"},
                "search_posts",
                "/v1/reddit/search_posts",
                {"query": "langflow"},
            ),
        ],
    )
    async def test_requests_one_page(self, component_class, values, method, path, params) -> None:
        with patch("httpx.AsyncClient.get", return_value=_ok(POSTS, PAGE)) as get:
            rows = await getattr(_component(component_class, **values), method)()

        assert get.call_args.args[0] == f"{API_BASE_URL}{path}"
        assert get.call_args.kwargs["params"] == params
        assert list(rows["text"]) == ["First post", None]

    async def test_page_info_shares_the_request_with_the_rows(self) -> None:
        component = _component(SocialTapPostsComponent, platform="tiktok", handle="nasa")
        with patch("httpx.AsyncClient.get", return_value=_ok(POSTS, PAGE)) as get:
            await component.get_posts()
            info = await component.get_page_info()

        assert get.call_count == 1
        assert info.data == {"next_cursor": "next-page", "has_more": True}

    async def test_new_inputs_and_new_runs_fetch_again(self) -> None:
        component = _component(SocialTapPostsComponent, platform="tiktok", handle="nasa")
        with patch("httpx.AsyncClient.get", return_value=_ok(POSTS, PAGE)) as get:
            await component.get_posts()
            component.set(cursor="next-page")
            await component.get_posts()
            component._pre_run_setup()
            await component.get_posts()

        assert get.call_count == 3
        assert get.call_args_list[1].kwargs["params"]["cursor"] == "next-page"

    async def test_page_info_shares_a_failed_request_with_the_rows(self) -> None:
        component = _component(SocialTapPostsComponent, platform="tiktok", handle="nasa")
        failed = _error(502, "upstream_error", "The platform did not answer.")
        with patch("httpx.AsyncClient.get", side_effect=[failed, _ok(POSTS, PAGE)]) as get:
            rows = await component.get_posts()
            info = await component.get_page_info()

        assert get.call_count == 1
        assert rows["error"][0] == info.data["error"]

    @pytest.mark.parametrize(
        ("component_class", "values", "method"),
        [
            (SocialTapPostsComponent, {"platform": "tiktok", "handle": "nasa"}, "get_posts"),
            (SocialTapCommentsComponent, {"platform": "youtube", "url": "https://youtu.be/1"}, "get_comments"),
            (SocialTapSearchPostsComponent, {"platform": "reddit", "query": "langflow"}, "search_posts"),
        ],
    )
    async def test_agent_tool_copy_fetches_without_run_setup(self, component_class, values, method) -> None:
        # Agent tools call the output on a deep copy that never ran _pre_run_setup.
        component = deepcopy(_component(component_class, **values))
        with patch("httpx.AsyncClient.get", return_value=_ok(POSTS, PAGE)):
            rows = await getattr(component, method)()

        assert list(rows["text"]) == ["First post", None]

    async def test_answer_without_a_list_is_an_error(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_ok(PROFILE)):
            rows = await _component(SocialTapPostsComponent, platform="tiktok", handle="nasa").get_posts()

        assert "without a list of items" in rows["error"][0]


@pytest.mark.unit
class TestErrors:
    @pytest.mark.parametrize(
        ("response", "expected"),
        [
            (_error(401, "unauthorized", "The API key is missing or invalid."), "(401): unauthorized: The API key"),
            (_error(402, "insufficient_credits", "Not enough credits."), "(402): insufficient_credits"),
            (_error(404, "not_found", "The item does not exist or was deleted."), "(404): not_found"),
            (_response(502, text="Bad Gateway"), "(502): Bad Gateway"),
            (_response(200, text="<html>"), "not JSON"),
            (_response(200, json_body={"meta": {}}), "without data"),
        ],
    )
    async def test_failures_come_back_as_error_data(self, response, expected) -> None:
        with patch("httpx.AsyncClient.get", return_value=response):
            result = await _component(SocialTapProfileComponent, platform="tiktok", handle="nasa").get_profile()

        assert expected in result.data["error"]
        assert result.text == result.data["error"]

    async def test_timeout(self) -> None:
        with patch("httpx.AsyncClient.get", side_effect=httpx.ReadTimeout("slow")):
            component = _component(SocialTapTranscriptComponent, url="https://youtu.be/x", timeout=5)
            result = await component.get_transcript()

        assert result.data["error"] == "SocialTap request timed out after 5 seconds."

    async def test_api_key_is_redacted_from_errors(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(500, text=f"key {API_KEY} rejected")):
            result = await _component(SocialTapProfileComponent, handle="nasa").get_profile()

        assert API_KEY not in result.data["error"]
        assert "***" in result.data["error"]
