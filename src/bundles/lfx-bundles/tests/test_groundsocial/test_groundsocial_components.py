"""Unit tests for the Groundsocial components with mocked HTTP calls.

Requests are intercepted at ``httpx.AsyncClient.get``, so the tests exercise the real
paths, headers, query parameters and error handling of the client.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.groundsocial.groundsocial_common import API_BASE_URL
from lfx_bundles.groundsocial.groundsocial_profile import GroundsocialProfileComponent
from lfx_bundles.groundsocial.groundsocial_request import GroundsocialRequestComponent
from lfx_bundles.groundsocial.groundsocial_search import GroundsocialSearchComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "gs_live_test_placeholder_key"  # pragma: allowlist secret

ALL_COMPONENTS = [GroundsocialSearchComponent, GroundsocialProfileComponent, GroundsocialRequestComponent]

SEARCH = {
    "query": "notion alternative",
    "count": 2,
    "results": [
        {
            "platform": "reddit",
            "id": "1y3vyix",
            "url": "https://www.reddit.com/r/productivity/comments/1y3vyix/",
            "title": "Looking for a Notion alternative",
            "text": None,
            "author": "someone",
            "created_at": "2026-11-23T22:15:06.000Z",
            "likes": 12,
            "comments": 30,
        },
        {
            "platform": "hackernews",
            "id": "42",
            "url": "https://news.ycombinator.com/item?id=42",
            "title": None,
            "text": "We moved off Notion last year.",
            "author": "pg",
            "created_at": "2026-11-20T10:00:00.000Z",
            "likes": 3,
            "comments": 0,
        },
    ],
    "legs": [{"platform": "reddit", "status": "ok", "credits": 2}],
    "credits_used": 3,
    "failed": [],
}
X_PROFILE = {"data": {"id": "11348282", "username": "NASA", "description": "Explore the universe.", "verified": True}}
LINKEDIN_COMPANY = {"universal_name": "microsoft", "name": "Microsoft", "description": "Every company has a mission."}
REDDIT_POST = {"post": {"kind": "t3", "data": {"id": "1y1u285", "title": "Hello"}}, "comments": []}


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _error(status_code: int, code: str, message: str, hint: str = "") -> httpx.Response:
    body = {"error": {"code": code, "message": message, "hint": hint, "retryable": False}}
    return _response(status_code, json_body=body)


def _search(**values) -> GroundsocialSearchComponent:
    component = GroundsocialSearchComponent()
    component.set(**{"api_key": API_KEY, "query": "notion alternative", **values})
    return component


def _profile(**values) -> GroundsocialProfileComponent:
    component = GroundsocialProfileComponent()
    component.set(**{"api_key": API_KEY, "platform": "x", "handle": "NASA", **values})
    return component


def _request(**values) -> GroundsocialRequestComponent:
    component = GroundsocialRequestComponent()
    component.set(**{"api_key": API_KEY, "path": "/v1/reddit/posts/1y1u285", **values})
    return component


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
class TestMetadata:
    def test_inputs_do_not_shadow_component_attributes(self, component_class) -> None:
        shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
        assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"

    def test_metadata_and_required_key(self, component_class) -> None:
        component = component_class()
        assert component.icon == "Share2"
        assert "groundsocial.dev" in component.documentation
        api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
        assert api_key.required is True


@pytest.mark.unit
class TestSearch:
    async def test_returns_one_row_per_result_and_sends_bearer_key(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=SEARCH)) as get:
            result = await _search().search()

        assert get.call_args.args[0] == f"{API_BASE_URL}/v1/search/everywhere"
        assert get.call_args.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
        params = get.call_args.kwargs["params"]
        assert params["query"] == "notion alternative"
        assert params["platforms"] == "reddit,hackernews,bluesky,threads,youtube"
        assert params["sort"] == "relevance"
        assert params["limit"] == 25
        assert "since" not in params
        assert len(result) == 2
        assert list(result["text"]) == ["Looking for a Notion alternative", "We moved off Notion last year."]
        assert list(result["platform"]) == ["reddit", "hackernews"]

    async def test_since_sort_platforms_and_limit_are_sent(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=SEARCH)) as get:
            await _search(since="2026-11-01", sort="date", platforms=["x", "threads"], limit=900).search()

        params = get.call_args.kwargs["params"]
        assert params["since"] == "2026-11-01"
        assert params["sort"] == "date"
        assert params["platforms"] == "x,threads"
        assert params["limit"] == 500

    async def test_unknown_platform_makes_no_request(self) -> None:
        with patch("httpx.AsyncClient.get") as get:
            result = await _search(platforms=["reddit", "myspace"]).search()

        get.assert_not_called()
        assert "Unknown platforms: myspace" in result["text"][0]

    async def test_empty_query_makes_no_request(self) -> None:
        with patch("httpx.AsyncClient.get") as get:
            result = await _search(query="  ").search()

        get.assert_not_called()
        assert "Enter a search query" in result["text"][0]

    async def test_answer_without_results_is_an_error(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body={"count": 0})):
            result = await _search().search()

        assert "without a list of results" in result["text"][0]


@pytest.mark.unit
class TestProfile:
    async def test_returns_profile_with_bio_as_text(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=X_PROFILE)) as get:
            result = await _profile(handle="@NASA").get_profile()

        assert get.call_args.args[0] == f"{API_BASE_URL}/v1/x/users/NASA"
        assert get.call_args.kwargs["params"] == {}
        assert result.text == "Explore the universe."
        assert result.data["data"]["username"] == "NASA"

    async def test_profile_url_becomes_its_last_segment(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=LINKEDIN_COMPANY)) as get:
            result = await _profile(
                platform="linkedin_company", handle="https://www.linkedin.com/company/microsoft/"
            ).get_profile()

        assert get.call_args.args[0] == f"{API_BASE_URL}/v1/linkedin/companies/microsoft"
        assert result.text == "Every company has a mission."

    @pytest.mark.parametrize(
        ("handle", "expected"),
        [
            ("https://x.com/NASA#bio", "NASA"),
            ("https://x.com/NASA?lang=en", "NASA"),
            ("x.com/NASA/", "NASA"),
            ("NASA#bio", "NASA"),
        ],
    )
    async def test_query_and_fragment_are_dropped_from_handles(self, handle: str, expected: str) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=X_PROFILE)) as get:
            await _profile(handle=handle).get_profile()

        assert get.call_args.args[0] == f"{API_BASE_URL}/v1/x/users/{expected}"

    @pytest.mark.parametrize("handle", ["..", "."])
    async def test_traversal_handles_make_no_request(self, handle: str) -> None:
        with patch("httpx.AsyncClient.get") as get:
            result = await _profile(handle=handle).get_profile()

        get.assert_not_called()
        assert "error" in result.data

    async def test_unknown_platform_makes_no_request(self) -> None:
        with patch("httpx.AsyncClient.get") as get:
            result = await _profile(platform="myspace").get_profile()

        get.assert_not_called()
        assert "Choose a platform" in result.data["error"]

    async def test_not_found_is_labelled_as_not_charged(self) -> None:
        with patch(
            "httpx.AsyncClient.get",
            return_value=_error(404, "target_not_found", "X account @nope does not exist.", "Nothing was charged."),
        ):
            result = await _profile(handle="nope").get_profile()

        assert result.data["error"] == (
            "Groundsocial found nothing for this target (404, not charged): "
            "X account @nope does not exist. Nothing was charged."
        )


@pytest.mark.unit
class TestRequest:
    async def test_calls_the_path_with_flattened_params(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=REDDIT_POST)) as get:
            result = await _request(
                params={"sort": "top", "limit": 5, "expand": True, "ids": ["a", "b"]}
            ).call_endpoint()

        assert get.call_args.args[0] == f"{API_BASE_URL}/v1/reddit/posts/1y1u285"
        assert get.call_args.kwargs["params"] == {"sort": "top", "limit": 5, "expand": "true", "ids": "a,b"}
        assert result.data["post"]["data"]["id"] == "1y1u285"

    async def test_path_without_leading_slash_is_accepted(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=REDDIT_POST)) as get:
            await _request(path="v1/reddit/posts/1y1u285").call_endpoint()

        assert get.call_args.args[0] == f"{API_BASE_URL}/v1/reddit/posts/1y1u285"

    @pytest.mark.parametrize(
        "path",
        [
            "",
            "/v2/anything",
            "https://evil.example/v1/x",
            "/v1/../admin",
            "/v1/reddit/%2e%2e/admin",
            "/v1/reddit/posts?x=1",
            "//evil.example/v1",
        ],
    )
    async def test_paths_off_the_api_make_no_request(self, path: str) -> None:
        with patch("httpx.AsyncClient.get") as get:
            result = await _request(path=path).call_endpoint()

        get.assert_not_called()
        assert "starts with /v1/" in result.data["error"]

    async def test_nested_param_values_are_refused(self) -> None:
        with patch("httpx.AsyncClient.get") as get:
            result = await _request(params={"filter": {"a": 1}}).call_endpoint()

        get.assert_not_called()
        assert "filter" in result.data["error"]

    async def test_missing_key_makes_no_request(self) -> None:
        with patch("httpx.AsyncClient.get") as get:
            result = await _request(api_key="").call_endpoint()

        get.assert_not_called()
        assert "Enter a Groundsocial API key" in result.data["error"]

    async def test_out_of_credits_has_a_clear_label(self) -> None:
        with patch(
            "httpx.AsyncClient.get",
            return_value=_error(402, "insufficient_credits", "Not enough credits.", "Top up in the dashboard."),
        ):
            result = await _request().call_endpoint()

        assert result.data["error"].startswith("Groundsocial account is out of credits or hit a spend cap (402)")

    async def test_key_is_redacted_from_error_text(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(500, text=f"boom {API_KEY}")):
            result = await _request().call_endpoint()

        assert API_KEY not in result.data["error"]
        assert "***" in result.data["error"]

    async def test_timeout_is_reported(self) -> None:
        with patch("httpx.AsyncClient.get", side_effect=httpx.ReadTimeout("slow")):
            result = await _request(timeout=5).call_endpoint()

        assert result.data["error"] == "Groundsocial request timed out after 5 seconds."

    async def test_non_json_answer_is_an_error(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(text="<html>")):
            result = await _request().call_endpoint()

        assert "not JSON" in result.data["error"]
