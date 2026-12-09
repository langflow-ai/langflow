"""Unit tests for the Tapline components with mocked HTTP calls.

Requests are intercepted at ``httpx.AsyncClient.get``, so the tests exercise the real
paths, headers, query parameters and error handling of the client.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.tapline.tapline_common import API_BASE_URL, USER_AGENT
from lfx_bundles.tapline.tapline_google_maps_reviews import TaplineGoogleMapsReviewsComponent
from lfx_bundles.tapline.tapline_google_maps_search import TaplineGoogleMapsSearchComponent
from lfx_bundles.tapline.tapline_linkedin import TaplineLinkedInComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "tapline_test_placeholder_key"  # pragma: allowlist secret

ALL_COMPONENTS = [TaplineGoogleMapsSearchComponent, TaplineGoogleMapsReviewsComponent, TaplineLinkedInComponent]

FEATURE_ID = "0x8644ca6bc309e81b:0x1f1a903bbb66839"
SEARCH_PAGE = {
    "query": {"text": "coffee in Austin TX", "limit": 2},
    "results": [
        {"feature_id": FEATURE_ID, "name": "Epoch Coffee", "address": "221 W N Loop Blvd, Austin, TX 78751"},
        {"feature_id": "0x1:0x2", "name": "No Address Cafe", "address": None},
    ],
    "results_meta": {"result_count": 2},
    "pagination": {"next_cursor": "next-page-token", "completion": None},
}
LAST_SEARCH_PAGE = {**SEARCH_PAGE, "pagination": {"next_cursor": None, "completion": None}}
REVIEWS_PAGE = {
    "rating": 4.5,
    "review_count": 2548,
    "reviews": [
        {"review_id": "r1", "text": "Good coffee and Wi-Fi.", "rating": 4},
        {"review_id": "r2", "text": None, "rating": 5},
    ],
    "pagination": {"next_cursor": "next-reviews-token", "completion": None},
}
COMPANY = {
    "id": "76529468",
    "url": "https://www.linkedin.com/company/langflow",
    "name": "Langflow",
    "description": "Langflow is a new, visual way to build, iterate and deploy AI apps.",
    "followers": 17036,
}
PROFILE = {"name": "Ada Lovelace", "headline": "Mathematician", "about": None}


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _error(status_code: int, code: str, message: str) -> httpx.Response:
    return _response(status_code, json_body={"code": code, "message": message, "request_id": "req_1"})


def _search(**values) -> TaplineGoogleMapsSearchComponent:
    component = TaplineGoogleMapsSearchComponent()
    component.set(**{"api_key": API_KEY, "query": "coffee in Austin TX", **values})
    return component


def _reviews(**values) -> TaplineGoogleMapsReviewsComponent:
    component = TaplineGoogleMapsReviewsComponent()
    component.set(**{"api_key": API_KEY, "feature_id": FEATURE_ID, **values})
    return component


def _linkedin(**values) -> TaplineLinkedInComponent:
    component = TaplineLinkedInComponent()
    component.set(**{"api_key": API_KEY, "page_type": "company", "url": COMPANY["url"], **values})
    return component


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
class TestMetadata:
    def test_inputs_do_not_shadow_component_attributes(self, component_class) -> None:
        shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
        assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"

    def test_metadata_and_required_key(self, component_class) -> None:
        component = component_class()
        assert component.icon == "Tapline"
        assert "tapline.sh" in component.documentation
        api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
        assert api_key.required is True


@pytest.mark.unit
class TestGoogleMapsSearch:
    async def test_returns_places_and_sends_key_and_user_agent(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=SEARCH_PAGE)) as get:
            places = await _search(limit=2).get_places()

        assert get.call_args.args[0] == f"{API_BASE_URL}/v1/google-maps/search"
        assert get.call_args.kwargs["params"] == {"query": "coffee in Austin TX", "limit": 2, "hl": "en", "gl": "us"}
        headers = get.call_args.kwargs["headers"]
        assert headers["X-API-Key"] == API_KEY
        assert headers["User-Agent"] == USER_AGENT
        assert list(places["text"]) == ["Epoch Coffee, 221 W N Loop Blvd, Austin, TX 78751", "No Address Cafe"]
        assert list(places["feature_id"]) == [FEATURE_ID, "0x1:0x2"]

    async def test_cursor_is_sent_when_set(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=SEARCH_PAGE)) as get:
            await _search(cursor=" next-page-token ").get_places()

        assert get.call_args.kwargs["params"]["cursor"] == "next-page-token"

    async def test_page_info_has_cursor_and_has_more(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=SEARCH_PAGE)):
            info = await _search().get_page_info()

        assert info.data == {"cursor": "next-page-token", "has_more": True}

    async def test_last_page_has_no_more(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=LAST_SEARCH_PAGE)):
            info = await _search().get_page_info()

        assert info.data == {"cursor": None, "has_more": False}

    async def test_both_outputs_share_one_request(self) -> None:
        component = _search()
        component._pre_run_setup()
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=SEARCH_PAGE)) as get:
            await component.get_places()
            await component.get_page_info()

        assert get.call_count == 1

    async def test_new_inputs_fetch_again(self) -> None:
        component = _search()
        component._pre_run_setup()
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=SEARCH_PAGE)) as get:
            await component.get_places()
            component.set(query="tea in Austin TX")
            await component.get_places()

        assert get.call_count == 2

    @pytest.mark.parametrize("values", [{"query": "  "}, {"limit": 0}, {"limit": 101}])
    async def test_bad_input_sends_no_request(self, values) -> None:
        with patch("httpx.AsyncClient.get") as get:
            places = await _search(**values).get_places()

        get.assert_not_called()
        assert "error" in places.columns


@pytest.mark.unit
class TestGoogleMapsReviews:
    async def test_returns_reviews_from_the_place_path(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=REVIEWS_PAGE)) as get:
            reviews = await _reviews(sort="newest", limit=2).get_reviews()

        assert get.call_args.args[0] == f"{API_BASE_URL}/v1/google-maps/places/{FEATURE_ID}/reviews"
        assert get.call_args.kwargs["params"] == {"sort": "newest", "limit": 2, "hl": "en"}
        assert list(reviews["text"]) == ["Good coffee and Wi-Fi.", ""]
        assert list(reviews["rating"]) == [4, 5]

    async def test_page_info_has_cursor(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=REVIEWS_PAGE)):
            info = await _reviews().get_page_info()

        assert info.data == {"cursor": "next-reviews-token", "has_more": True}

    @pytest.mark.parametrize(
        "values",
        [
            {"feature_id": "ChIJG-gJw2vKRIYROWi2uwOp8QE"},
            {"feature_id": "0x1:0x2/../x"},
            {"sort": "oldest"},
            {"limit": 61},
        ],
    )
    async def test_bad_input_sends_no_request(self, values) -> None:
        with patch("httpx.AsyncClient.get") as get:
            reviews = await _reviews(**values).get_reviews()

        get.assert_not_called()
        assert "error" in reviews.columns

    async def test_answer_without_reviews_is_an_error(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body={"rating": 4.5})):
            reviews = await _reviews().get_reviews()

        assert "without a list of reviews" in reviews["error"][0]


@pytest.mark.unit
class TestLinkedIn:
    async def test_returns_company_with_description_as_text(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=COMPANY)) as get:
            page = await _linkedin().get_page()

        assert get.call_args.args[0] == f"{API_BASE_URL}/v1/linkedin/company"
        assert get.call_args.kwargs["params"] == {"url": COMPANY["url"]}
        assert page.text == COMPANY["description"]
        assert page.data["followers"] == 17036

    async def test_profile_falls_back_to_headline(self) -> None:
        url = "https://www.linkedin.com/in/ada"
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=PROFILE)) as get:
            page = await _linkedin(page_type="profile", url=url).get_page()

        assert get.call_args.args[0] == f"{API_BASE_URL}/v1/linkedin/profile"
        assert page.text == "Mathematician"

    @pytest.mark.parametrize(
        "values",
        [
            {"url": "https://example.com/in/ada"},
            {"url": "https://linkedin.com.evil.test/in/ada"},
            {"url": "ftp://www.linkedin.com/in/ada"},
            {"url": "https://[www.linkedin.com/in/ada"},
            {"page_type": "group"},
        ],
    )
    async def test_bad_input_sends_no_request(self, values) -> None:
        with patch("httpx.AsyncClient.get") as get:
            page = await _linkedin(**values).get_page()

        get.assert_not_called()
        assert "error" in page.data


@pytest.mark.unit
class TestErrors:
    async def test_missing_key_sends_no_request(self) -> None:
        with patch("httpx.AsyncClient.get") as get:
            page = await _linkedin(api_key="").get_page()

        get.assert_not_called()
        assert "Enter a Tapline API key" in page.data["error"]

    @pytest.mark.parametrize(
        ("status_code", "label"),
        [
            (401, "rejected the API key"),
            (402, "out of credits"),
            (404, "found nothing"),
            (429, "rate limit"),
            (500, "Tapline API error (500)"),
        ],
    )
    async def test_status_errors_are_labelled(self, status_code, label) -> None:
        with patch("httpx.AsyncClient.get", return_value=_error(status_code, "some_code", "Some message.")):
            page = await _linkedin().get_page()

        assert label in page.data["error"]
        assert "Some message." in page.data["error"]

    async def test_key_is_redacted_from_error_text(self) -> None:
        echoed = _error(401, "unauthenticated", f"Key {API_KEY} is invalid.")
        with patch("httpx.AsyncClient.get", return_value=echoed):
            page = await _linkedin().get_page()

        assert API_KEY not in page.data["error"]
        assert "***" in page.data["error"]

    async def test_timeout_is_reported(self) -> None:
        with patch("httpx.AsyncClient.get", side_effect=httpx.ReadTimeout("slow")):
            page = await _linkedin(timeout=5).get_page()

        assert "timed out after 5 seconds" in page.data["error"]

    async def test_transport_error_is_reported(self) -> None:
        with patch("httpx.AsyncClient.get", side_effect=httpx.ConnectError("refused")):
            page = await _linkedin().get_page()

        assert "Could not reach the Tapline API: ConnectError" in page.data["error"]

    async def test_non_json_answer_is_reported(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(text="<html>")):
            page = await _linkedin().get_page()

        assert "not JSON" in page.data["error"]

    async def test_non_object_answer_is_reported(self) -> None:
        with patch("httpx.AsyncClient.get", return_value=_response(json_body=[1, 2])):
            page = await _linkedin().get_page()

        assert "unexpected response shape" in page.data["error"]
