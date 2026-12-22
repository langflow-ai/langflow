"""Unit tests for the TinyFish components with mocked HTTP calls.

Requests are intercepted at ``httpx.Client.request``, so the tests exercise the
real URLs, headers, payloads and error handling of the client.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.tinyfish.tinyfish_common import CLIENT_NAME, FETCH_URL, SEARCH_URL
from lfx_bundles.tinyfish.tinyfish_fetch import MAX_URLS, TinyFishFetchComponent
from lfx_bundles.tinyfish.tinyfish_search import TinyFishSearchComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "test-tinyfish-api-key-placeholder"  # pragma: allowlist secret

SEARCH_RESULTS = [
    {
        "position": 1,
        "site_name": "www.langflow.org",
        "title": "Langflow",
        "url": "https://www.langflow.org/",
        "snippet": "Langflow is a low-code tool for building AI agents.",
        "date": "2026-11-02",
    },
    {"position": 2, "site_name": "example.com", "title": "Only a title", "url": "https://example.com/", "snippet": ""},
]

FETCH_BODY = {
    "results": [
        {
            "url": "https://www.langflow.org/",
            "title": "Langflow",
            "text": "# Langflow\n\nBuild agents.",
            "format": "markdown",
        }
    ],
    "errors": [{"url": "https://example.com/missing", "error": "page_not_found"}],
}


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", SEARCH_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _search(**values) -> TinyFishSearchComponent:
    component = TinyFishSearchComponent()
    component.set(**{"api_key": API_KEY, "query": "langflow agents", **values})
    return component


def _fetch(**values) -> TinyFishFetchComponent:
    component = TinyFishFetchComponent()
    component.set(**{"api_key": API_KEY, "urls": "https://www.langflow.org/", **values})
    return component


@pytest.mark.unit
@pytest.mark.parametrize("component_class", [TinyFishSearchComponent, TinyFishFetchComponent])
def test_input_names_do_not_shadow_component_attributes(component_class: type[Component]) -> None:
    shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"


@pytest.mark.unit
@pytest.mark.parametrize("component_class", [TinyFishSearchComponent, TinyFishFetchComponent])
def test_metadata(component_class: type[Component]) -> None:
    component = component_class()
    assert component.icon == "TinyFish"
    assert "docs.tinyfish.ai" in component.documentation
    api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
    assert api_key.required is True


@pytest.mark.unit
class TestTinyFishSearch:
    def test_search_sends_query_key_and_client_name(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"results": SEARCH_RESULTS})) as request:
            data = _search().search()

        method, url = request.call_args.args
        assert method == "GET"
        assert url == SEARCH_URL
        assert request.call_args.kwargs["params"] == {"query": "langflow agents"}
        headers = request.call_args.kwargs["headers"]
        assert headers["X-API-Key"] == API_KEY
        assert headers["X-TF-Client-Name"] == CLIENT_NAME
        assert [item.data["url"] for item in data] == [r["url"] for r in SEARCH_RESULTS]
        assert data[0].text == SEARCH_RESULTS[0]["snippet"]
        assert data[1].text == "Only a title"

    def test_optional_filters_are_sent_only_when_set(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"results": []})) as request:
            _search(
                location=" US ",
                language="en",
                include_domains="docs.python.org,\n peps.python.org ,",
                exclude_domains="",
            ).search()

        assert request.call_args.kwargs["params"] == {
            "query": "langflow agents",
            "location": "US",
            "language": "en",
            "include_domains": "docs.python.org,peps.python.org",
        }

    def test_empty_query_is_an_error_without_a_request(self) -> None:
        with patch("httpx.Client.request") as request:
            data = _search(query="  ").search()

        request.assert_not_called()
        assert data[0].data["error"] == "Enter a search query."

    def test_missing_key_is_an_error_without_a_request(self) -> None:
        with patch("httpx.Client.request") as request:
            data = _search(api_key="").search()

        request.assert_not_called()
        assert data[0].data["error"].startswith("Enter a TinyFish API key.")

    @pytest.mark.parametrize("key", ["SECRET\nKEY", "SECRET\x7fKEY", "SECRET\u00e9KEY"])
    def test_malformed_key_is_an_error_without_a_request(self, key: str) -> None:
        with patch("httpx.Client.request") as request:
            data = _search(api_key=key).search()

        request.assert_not_called()
        assert data[0].data["error"] == "The TinyFish API key contains invalid characters. Copy it again."

    def test_api_error_message_is_returned(self) -> None:
        body = {"error": {"code": "INVALID_INPUT", "message": "query is required"}, "request_id": "r1"}
        with patch("httpx.Client.request", return_value=_response(400, json_body=body)):
            data = _search().search()

        assert data[0].data["error"] == "TinyFish API error (400): query is required"

    def test_key_cut_at_the_detail_limit_is_still_redacted(self) -> None:
        # The key straddles the 300-character cap on the echoed detail.
        body = {"error": {"message": "x" * 290 + API_KEY}}
        with patch("httpx.Client.request", return_value=_response(500, json_body=body)):
            data = _search().search()

        assert API_KEY[:10] not in data[0].data["error"]

    def test_response_without_results_is_an_error(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"query": "x"})):
            data = _search().search()

        assert "without a results list" in data[0].data["error"]

    def test_non_json_response_is_an_error(self) -> None:
        with patch("httpx.Client.request", return_value=_response(text="<html>bad gateway</html>")):
            data = _search().search()

        assert "not JSON" in data[0].data["error"]

    def test_timeout_is_an_error(self) -> None:
        with patch("httpx.Client.request", side_effect=httpx.ReadTimeout("slow")):
            data = _search(timeout=2.5).search()

        assert data[0].data["error"] == "TinyFish request timed out after 2.5 seconds."

    def test_dataframe_output_has_one_row_per_result(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"results": SEARCH_RESULTS})):
            frame = _search().search_dataframe()

        assert len(frame) == len(SEARCH_RESULTS)
        assert list(frame["url"]) == [item["url"] for item in SEARCH_RESULTS]


@pytest.mark.unit
class TestTinyFishFetch:
    def test_fetch_posts_urls_and_returns_pages_and_errors(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=FETCH_BODY)) as request:
            data = _fetch(urls="https://www.langflow.org/\nhttps://example.com/missing").fetch()

        method, url = request.call_args.args
        assert method == "POST"
        assert url == FETCH_URL
        assert request.call_args.kwargs["json"] == {
            "urls": ["https://www.langflow.org/", "https://example.com/missing"],
            "format": "markdown",
        }
        assert request.call_args.kwargs["headers"]["X-TF-Client-Name"] == CLIENT_NAME
        assert data[0].text == "# Langflow\n\nBuild agents."
        assert data[0].data["title"] == "Langflow"
        assert data[1].data["url"] == "https://example.com/missing"
        assert data[1].data["error"] == "page_not_found"

    def test_duplicate_urls_are_sent_once(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=FETCH_BODY)) as request:
            _fetch(urls="https://a.example/, https://a.example/,https://b.example/").fetch()

        assert request.call_args.kwargs["json"]["urls"] == ["https://a.example/", "https://b.example/"]

    def test_commas_inside_urls_are_kept(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=FETCH_BODY)) as request:
            _fetch(urls="https://a.example/report,a\nhttps://b.example/?ids=1,2").fetch()

        assert request.call_args.kwargs["json"]["urls"] == ["https://a.example/report,a", "https://b.example/?ids=1,2"]

    @pytest.mark.parametrize("body", [{}, {"results": None}, {"results": [], "errors": "oops"}])
    def test_malformed_response_is_an_error(self, body: dict) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=body)):
            data = _fetch().fetch()

        assert data[0].data["error"] == "TinyFish API returned a fetch response without a results list."

    def test_format_is_sent(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"results": [], "errors": []})) as request:
            _fetch(output_format="html").fetch()

        assert request.call_args.kwargs["json"]["format"] == "html"

    @pytest.mark.parametrize(
        "urls", ["", "example.com", "file:///etc/passwd", "ftp://example.com/x", "https://[example"]
    )
    def test_rejects_non_http_urls_without_a_request(self, urls: str) -> None:
        with patch("httpx.Client.request") as request:
            data = _fetch(urls=urls).fetch()

        request.assert_not_called()
        assert "http(s) URL" in data[0].data["error"]

    def test_rejects_more_than_the_url_limit(self) -> None:
        urls = ",".join(f"https://example.com/{i}" for i in range(MAX_URLS + 1))
        with patch("httpx.Client.request") as request:
            data = _fetch(urls=urls).fetch()

        request.assert_not_called()
        assert f"at most {MAX_URLS} URLs" in data[0].data["error"]

    def test_auth_error_is_returned(self) -> None:
        body = {"error": {"code": "UNAUTHORIZED", "message": "Invalid API key"}}
        with patch("httpx.Client.request", return_value=_response(401, json_body=body)):
            data = _fetch().fetch()

        assert data[0].data["error"] == "TinyFish rejected the API key (401): Invalid API key"

    def test_unreachable_api_is_an_error(self) -> None:
        with patch("httpx.Client.request", side_effect=httpx.ConnectError(f"failed {API_KEY}")):
            data = _fetch().fetch()

        assert data[0].data["error"] == "Could not reach the TinyFish API: ConnectError"

    def test_default_timeout_outlasts_the_api_ceiling(self) -> None:
        with patch("httpx.Client.request", side_effect=httpx.ReadTimeout("slow")):
            data = _fetch().fetch()

        assert data[0].data["error"] == "TinyFish request timed out after 150 seconds."

    def test_dataframe_output_has_one_row_per_url(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=FETCH_BODY)):
            frame = _fetch().fetch_dataframe()

        assert len(frame) == 2
        assert list(frame["url"]) == ["https://www.langflow.org/", "https://example.com/missing"]
