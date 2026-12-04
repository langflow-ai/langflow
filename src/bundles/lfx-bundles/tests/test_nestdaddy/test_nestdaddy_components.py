"""Unit tests for the NestDaddy components with mocked HTTP calls.

Requests are intercepted at ``httpx.Client.request``, so the tests exercise the
real URLs, headers, query parameters and error handling of the client.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.nestdaddy.nestdaddy_common import API_BASE_URL, MAX_RESULTS_LIMIT
from lfx_bundles.nestdaddy.nestdaddy_news_search import NestDaddyNewsSearchComponent
from lfx_bundles.nestdaddy.nestdaddy_search import NestDaddySearchComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "nd_test-nestdaddy-api-key-placeholder"  # pragma: allowlist secret

WEB_RESULTS = [
    {
        "title": "What is Langflow?",
        "url": "https://docs.langflow.org/",
        "snippet": "Langflow is an open-source, Python-based framework for building AI applications.",
        "domain": "docs.langflow.org",
        "published_date": "",
        "language": "en",
        "type": "web",
        "score": 348.49,
    },
    {"title": "Only a title", "url": "https://example.com/", "snippet": "", "domain": "example.com"},
]

NEWS_RESULTS = [
    {
        "title": "Chip makers report record demand",
        "url": "https://news.example.com/chips",
        "description": "Demand for AI chips rose again this quarter.",
        "source_domain": "news.example.com",
        "published_timestamp": "2026-12-04T09:12:24+08:00",
        "country": "US",
        "category": "business",
        "score": 0.55,
        "image_url": None,
    }
]


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _search(**values) -> NestDaddySearchComponent:
    component = NestDaddySearchComponent()
    component.set(**{"api_key": API_KEY, "query": "langflow agents", **values})
    return component


def _news(**values) -> NestDaddyNewsSearchComponent:
    component = NestDaddyNewsSearchComponent()
    component.set(**{"api_key": API_KEY, "query": "ai chips", **values})
    return component


@pytest.mark.unit
@pytest.mark.parametrize("component_class", [NestDaddySearchComponent, NestDaddyNewsSearchComponent])
def test_input_names_do_not_shadow_component_attributes(component_class: type[Component]) -> None:
    shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"


@pytest.mark.unit
@pytest.mark.parametrize("component_class", [NestDaddySearchComponent, NestDaddyNewsSearchComponent])
def test_metadata(component_class: type[Component]) -> None:
    component = component_class()
    assert component.icon == "Bird"
    assert component.documentation.startswith("https://nestdaddy.com/")
    api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
    assert api_key.required is True
    query = next(inp for inp in component_class.inputs if inp.name == "query")
    assert query.tool_mode is True


@pytest.mark.unit
class TestNestDaddySearch:
    def test_search_sends_get_with_key_header(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"results": WEB_RESULTS})) as request:
            data = _search(api_key=f"  {API_KEY}  ").search()

        method, url = request.call_args.args
        assert method == "GET"
        assert url == f"{API_BASE_URL}/api/v1/search"
        assert request.call_args.kwargs["params"] == {"q": "langflow agents", "limit": 5}
        headers = request.call_args.kwargs["headers"]
        assert headers["X-API-Key"] == API_KEY
        assert API_KEY not in url
        assert [item.text for item in data] == [WEB_RESULTS[0]["snippet"], "Only a title"]

    def test_rows_keep_useful_fields_only(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"results": WEB_RESULTS})):
            data = _search().search()

        row = {name: value for name, value in data[0].data.items() if name != "text"}
        assert row == {
            "title": "What is Langflow?",
            "url": "https://docs.langflow.org/",
            "snippet": WEB_RESULTS[0]["snippet"],
            "domain": "docs.langflow.org",
            "language": "en",
        }
        assert "score" not in data[0].data

    @pytest.mark.parametrize(("value", "expected"), [(500, MAX_RESULTS_LIMIT), (0, 1), (-3, 1), (12, 12)])
    def test_max_results_is_clamped(self, value: int, expected: int) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"results": []})) as request:
            _search(max_results=value).search()

        assert request.call_args.kwargs["params"]["limit"] == expected

    def test_empty_query_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            data = _search(query="   ").search()

        request.assert_not_called()
        assert data[0].data["error"] == "Enter a search query."

    def test_missing_key_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            data = _search(api_key="").search()

        request.assert_not_called()
        assert "Enter a NestDaddy API key" in data[0].data["error"]

    def test_bad_key_error_is_returned_and_key_is_redacted(self) -> None:
        body = {"error": "Invalid API key", "message": f"API key {API_KEY} not found"}
        with patch("httpx.Client.request", return_value=_response(401, json_body=body)):
            data = _search().search()

        error = data[0].data["error"]
        assert "rejected the API key (401)" in error
        assert "Invalid API key" in error
        assert API_KEY not in error

    def test_key_cut_at_the_detail_limit_is_still_redacted(self) -> None:
        body = {"message": "x" * 290 + API_KEY}
        with patch("httpx.Client.request", return_value=_response(500, json_body=body)):
            data = _search().search()

        assert API_KEY[:8] not in data[0].data["error"]

    def test_quota_error(self) -> None:
        body = {"error": "Quota exceeded", "message": "Monthly quota reached"}
        with patch("httpx.Client.request", return_value=_response(429, json_body=body)):
            data = _search().search()

        assert "quota reached (429)" in data[0].data["error"]

    def test_non_json_body(self) -> None:
        with patch("httpx.Client.request", return_value=_response(200, text="<html>oops</html>")):
            data = _search().search()

        assert data[0].data["error"] == "NestDaddy API returned a response that is not JSON."

    def test_body_without_results_list(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"results": None})):
            data = _search().search()

        assert "without a results list" in data[0].data["error"]

    def test_timeout(self) -> None:
        with patch("httpx.Client.request", side_effect=httpx.ReadTimeout("slow")):
            data = _search(timeout=2).search()

        assert data[0].data["error"] == "NestDaddy request timed out after 2 seconds."

    def test_transport_error_redacts_key(self) -> None:
        with patch("httpx.Client.request", side_effect=httpx.ConnectError(f"failed with {API_KEY}")):
            data = _search().search()

        error = data[0].data["error"]
        assert error.startswith("Could not reach the NestDaddy API: ConnectError")
        assert API_KEY not in error

    def test_dataframe_output(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"results": WEB_RESULTS})):
            frame = _search().search_dataframe()

        assert list(frame["url"]) == ["https://docs.langflow.org/", "https://example.com/"]


@pytest.mark.unit
class TestNestDaddyNewsSearch:
    def test_news_search_sends_filters(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"results": NEWS_RESULTS})) as request:
            data = _news(country=" gb ", days=7, max_results=3).search()

        method, url = request.call_args.args
        assert method == "GET"
        assert url == f"{API_BASE_URL}/api/v1/news/search"
        assert request.call_args.kwargs["params"] == {"q": "ai chips", "country": "GB", "days": 7, "limit": 3}
        assert data[0].text == NEWS_RESULTS[0]["description"]
        assert data[0].data["source_domain"] == "news.example.com"
        assert "score" not in data[0].data
        assert "image_url" not in data[0].data

    def test_country_is_optional_and_not_sent_when_empty(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"results": []})) as request:
            _news().search()

        assert request.call_args.kwargs["params"] == {"q": "ai chips", "days": 30, "limit": 5}

    @pytest.mark.parametrize(("value", "expected"), [(0, 30), (500, 120), (-1, 1)])
    def test_days_is_clamped(self, value: int, expected: int) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"results": []})) as request:
            _news(days=value).search()

        assert request.call_args.kwargs["params"]["days"] == expected

    @pytest.mark.parametrize("country", ["USA", "U", "1A", "u s"])
    def test_invalid_country_makes_no_request(self, country: str) -> None:
        with patch("httpx.Client.request") as request:
            data = _news(country=country).search()

        request.assert_not_called()
        assert data[0].data["error"] == "Country must be a two-letter code, such as US or GB."

    def test_empty_query_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            data = _news(query="").search()

        request.assert_not_called()
        assert data[0].data["error"] == "Enter a search query."

    def test_plan_error(self) -> None:
        body = {"error": "Endpoint not in your plan", "message": "Upgrade to use this endpoint"}
        with patch("httpx.Client.request", return_value=_response(403, json_body=body)):
            data = _news().search()

        assert "does not include this endpoint (403)" in data[0].data["error"]
