"""Unit tests for the Spicrawl components with mocked HTTP calls.

Requests are intercepted at ``httpx.Client.request``, so the tests exercise the
real endpoints, headers, payloads and error handling of the client.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.spicrawl import spicrawl_crawl
from lfx_bundles.spicrawl.spicrawl_common import API_BASE_URL
from lfx_bundles.spicrawl.spicrawl_crawl import SpicrawlCrawlComponent
from lfx_bundles.spicrawl.spicrawl_map import SpicrawlMapComponent
from lfx_bundles.spicrawl.spicrawl_scrape import SpicrawlScrapeComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "test-spicrawl-api-key-placeholder"  # pragma: allowlist secret

ALL_COMPONENTS = [SpicrawlScrapeComponent, SpicrawlMapComponent, SpicrawlCrawlComponent]

ENVELOPE = {
    "url": "https://example.com",
    "final_url": "https://example.com/",
    "status": 200,
    "content": "# Example",
    "headers": {},
    "truncated": False,
    "credits": 1,
    "proxy_source": "pool",
    "warnings": [],
}


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _problem(status_code: int, code: str, detail: str, *, retryable: bool = False) -> httpx.Response:
    body = {"status": status_code, "code": code, "detail": detail, "retryable": retryable}
    return _response(status_code, json_body=body)


def _make(component_class: type[Component], **values) -> Any:
    component = component_class()
    component.set(**{"api_key": API_KEY, **values})
    return component


def _crawl(status: str, error: str | None = None) -> httpx.Response:
    return _response(json_body={"id": "c1", "status": status, "error": error})


def _pages(*urls: str, cursor: str | None = None, target_status: int = 200) -> httpx.Response:
    pages = [
        {
            "url": url,
            "depth": 1,
            "status": "done",
            "target_status": target_status,
            "content": f"# {url}",
            "metadata": {"title": "Title"},
        }
        for url in urls
    ]
    return _response(json_body={"data": pages, "next_cursor": cursor})


def _calls(request) -> list[tuple[str, str]]:
    return [(call.args[0], call.args[1].removeprefix(API_BASE_URL)) for call in request.call_args_list]


@pytest.fixture
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Make sleeping advance a fake clock, so polling and deadlines run instantly."""
    clock = [0.0]
    monkeypatch.setattr(spicrawl_crawl.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(spicrawl_crawl.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    return clock


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_metadata_and_input_names(component_class: type[Component]) -> None:
    assert not [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
    assert component_class.icon == "Spicrawl"
    assert component_class.documentation.startswith("https://docs.spicrawl.com/")
    assert next(inp for inp in component_class.inputs if inp.name == "api_key").required is True


@pytest.mark.unit
class TestSpicrawlScrape:
    def test_success(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=ENVELOPE)) as request:
            data = _make(SpicrawlScrapeComponent, url=" https://example.com ").scrape_page()

        assert request.call_args.args == ("POST", f"{API_BASE_URL}/v1/scrape")
        assert request.call_args.kwargs["headers"] == {"Authorization": f"Bearer {API_KEY}"}
        assert request.call_args.kwargs["json"] == {"url": "https://example.com", "response_format": "json"}
        assert data.text == "# Example"
        assert data.data["markdown"] == "# Example"
        assert data.data["final_url"] == "https://example.com/"
        assert data.data["status_code"] == 200

    def test_options_are_sent(self) -> None:
        component = _make(SpicrawlScrapeComponent, url="https://example.com", render_js=True, main_content_only=False)
        with patch("httpx.Client.request", return_value=_response(json_body=ENVELOPE)) as request:
            component.scrape_page()

        assert request.call_args.kwargs["json"]["js_render"] is True
        assert request.call_args.kwargs["json"]["main_content_only"] is False

    @pytest.mark.parametrize("target_status", [403, 404, 500])
    def test_target_error_status_is_not_content(self, target_status: int) -> None:
        body = {**ENVELOPE, "status": target_status, "content": "Access denied"}
        with patch("httpx.Client.request", return_value=_response(json_body=body)):
            data = _make(SpicrawlScrapeComponent, url="https://example.com").scrape_page()

        assert data.data["status_code"] == target_status
        assert f"HTTP {target_status}" in data.data["error"]
        assert "Access denied" not in data.text
        assert "markdown" not in data.data
        assert data.data["credits"] == 1

    def test_negative_timeout_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            data = _make(SpicrawlScrapeComponent, url="https://example.com", timeout=-1).scrape_page()

        request.assert_not_called()
        assert "timeout greater than 0" in data.data["error"]

    def test_key_that_cannot_be_a_header_is_an_error(self) -> None:
        # Not mocked: httpx refuses the header while building the request, before any connection.
        data = _make(SpicrawlScrapeComponent, url="https://example.com", api_key="clé-secrète").scrape_page()

        assert "Could not send the request" in data.data["error"]
        assert "secrète" not in data.text

    def test_bad_key_is_reported_and_redacted(self) -> None:
        response = _problem(401, "ERR::AUTH::INVALID_KEY", f"Unknown key {API_KEY}")
        with patch("httpx.Client.request", return_value=response):
            data = _make(SpicrawlScrapeComponent, url="https://example.com").scrape_page()

        assert "rejected the API key (401)" in data.data["error"]
        assert "ERR::AUTH::INVALID_KEY" in data.data["error"]
        assert API_KEY not in data.data["error"]

    def test_key_cut_at_the_detail_limit_is_redacted(self) -> None:
        response = _response(500, text="x" * 490 + API_KEY)
        with patch("httpx.Client.request", return_value=response):
            data = _make(SpicrawlScrapeComponent, url="https://example.com").scrape_page()

        assert API_KEY[:10] not in data.data["error"]

    def test_transport_error_does_not_echo_the_key(self) -> None:
        error = httpx.LocalProtocolError(f"Illegal header value b'Bearer {API_KEY}'")
        with patch("httpx.Client.request", side_effect=error):
            data = _make(SpicrawlScrapeComponent, url="https://example.com").scrape_page()

        assert data.data["error"] == "Could not reach the Spicrawl API (LocalProtocolError)."

    def test_timeout(self) -> None:
        with patch("httpx.Client.request", side_effect=httpx.ReadTimeout("slow")):
            data = _make(SpicrawlScrapeComponent, url="https://example.com", timeout=5).scrape_page()

        assert data.data["error"] == "Spicrawl request timed out after 5 seconds."

    @pytest.mark.parametrize(
        ("response", "expected"),
        [
            (_response(text="<html>"), "not JSON"),
            (_response(json_body=[1]), "unexpected response shape"),
            (_response(json_body={"content": "x"}), "without a status and content"),
        ],
    )
    def test_malformed_responses(self, response: httpx.Response, expected: str) -> None:
        with patch("httpx.Client.request", return_value=response):
            data = _make(SpicrawlScrapeComponent, url="https://example.com").scrape_page()

        assert expected in data.data["error"]

    @pytest.mark.parametrize("url", ["", "example.com", "ftp://example.com", "http://[bad"])
    def test_invalid_url_makes_no_request(self, url: str) -> None:
        with patch("httpx.Client.request") as request:
            data = _make(SpicrawlScrapeComponent, url=url).scrape_page()

        request.assert_not_called()
        assert "absolute http(s) URL" in data.data["error"]

    def test_missing_api_key_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            data = _make(SpicrawlScrapeComponent, api_key="  ", url="https://example.com").scrape_page()

        request.assert_not_called()
        assert "Enter a Spicrawl API key" in data.data["error"]


@pytest.mark.unit
class TestSpicrawlMap:
    def test_success(self) -> None:
        body = {
            "links": [{"url": "https://example.com/", "source": "start"}],
            "truncated": True,
            "complete": False,
        }
        component = _make(SpicrawlMapComponent, url="https://example.com", limit=5, include_paths="/blog/*, /docs/*")
        with patch("httpx.Client.request", return_value=_response(json_body=body)) as request:
            data = component.map_site()

        assert request.call_args.args == ("POST", f"{API_BASE_URL}/v1/map")
        assert request.call_args.kwargs["json"] == {
            "url": "https://example.com",
            "limit": 5,
            "include_paths": ["/blog/*", "/docs/*"],
        }
        assert data[0].text == "https://example.com/"
        assert data[0].data["source"] == "start"
        assert "More URLs matched" in component.status
        assert "may be incomplete" in component.status

    def test_api_error_is_a_row(self) -> None:
        response = _problem(402, "ERR::LIMIT::QUOTA_EXCEEDED", "Choose a plan to keep going.")
        with patch("httpx.Client.request", return_value=response):
            table = _make(SpicrawlMapComponent, url="https://example.com").map_dataframe()

        assert "Choose a plan" in table["error"].iloc[0]


@pytest.mark.unit
class TestSpicrawlCrawl:
    def test_polls_then_reads_every_page(self, no_sleep: list[float]) -> None:
        responses = [
            _response(202, json_body={"id": "c1", "status": "running"}),
            _crawl("running"),
            _crawl("completed"),
            _pages("https://example.com/a", cursor="next"),
            _pages("https://example.com/b"),
        ]
        component = _make(SpicrawlCrawlComponent, url="https://example.com", max_pages=2, max_credits=50)
        with patch("httpx.Client.request", side_effect=responses) as request:
            data = component.crawl()

        assert _calls(request) == [
            ("POST", "/v1/crawl"),
            ("GET", "/v1/crawl/c1"),
            ("GET", "/v1/crawl/c1"),
            ("GET", "/v1/crawl/c1/pages"),
            ("GET", "/v1/crawl/c1/pages"),
        ]
        assert request.call_args_list[0].kwargs["json"] == {
            "url": "https://example.com",
            "limit": 2,
            "max_depth": 3,
            "max_credits": 50,
        }
        assert request.call_args.kwargs["params"] == {"status": "done", "limit": 50, "cursor": "next"}
        assert [item.text for item in data] == ["# https://example.com/a", "# https://example.com/b"]
        assert data[0].data["title"] == "Title"
        assert no_sleep[0] == 6

    def test_deadline_cancels_and_returns_pages_done(self, no_sleep: list[float]) -> None:
        responses = [
            _response(202, json_body={"id": "c1"}),
            _crawl("running"),
            _crawl("cancelled"),
            _pages("https://example.com/a"),
        ]
        component = _make(SpicrawlCrawlComponent, url="https://example.com", wait_seconds=5)
        with (
            patch("httpx.Client.request", side_effect=responses) as request,
            patch.object(spicrawl_crawl, "spicrawl_request", wraps=spicrawl_crawl.spicrawl_request) as call,
        ):
            data = component.crawl()

        assert ("POST", "/v1/crawl/c1/cancel") in _calls(request)
        assert len(data) == 1
        assert component.status == "Crawl cancelled: 1 pages."
        assert no_sleep[0] == 5
        # The poll at second 3 may only use the 2 seconds left, not the full request timeout.
        assert call.call_args_list[1].kwargs["timeout"] == 2

    def test_pages_are_returned_when_cancel_and_status_both_fail(self, no_sleep: list[float]) -> None:
        responses = [
            _response(202, json_body={"id": "c1"}),
            _problem(503, "ERR::SERVER::UNAVAILABLE", "Try later.", retryable=True),
            _problem(503, "ERR::SERVER::UNAVAILABLE", "Try later.", retryable=True),
            _pages("https://example.com/a"),
        ]
        component = _make(SpicrawlCrawlComponent, url="https://example.com", wait_seconds=2)
        with patch("httpx.Client.request", side_effect=responses):
            data = component.crawl()

        assert data[0].data["url"] == "https://example.com/a"
        assert "may still be running" in component.status
        assert no_sleep[0] == 2

    def test_retryable_poll_error_keeps_polling(self, no_sleep: list[float]) -> None:
        responses = [
            _response(202, json_body={"id": "c1"}),
            _problem(429, "ERR::LIMIT::RATE_LIMITED", "Slow down.", retryable=True),
            _crawl("completed"),
            _pages("https://example.com/a"),
        ]
        with patch("httpx.Client.request", side_effect=responses):
            data = _make(SpicrawlCrawlComponent, url="https://example.com").crawl()

        assert data[0].data["url"] == "https://example.com/a"
        assert no_sleep[0] == 6

    def test_fatal_poll_error_cancels_the_crawl(self, no_sleep: list[float]) -> None:
        responses = [
            _response(202, json_body={"id": "c1"}),
            _problem(403, "ERR::AUTH::FORBIDDEN", "No."),
            _crawl("cancelled"),
        ]
        with patch("httpx.Client.request", side_effect=responses) as request:
            data = _make(SpicrawlCrawlComponent, url="https://example.com").crawl()

        assert _calls(request)[-1] == ("POST", "/v1/crawl/c1/cancel")
        assert "ERR::AUTH::FORBIDDEN" in data[0].data["error"]
        assert "(crawl c1)" in data[0].data["error"]
        assert no_sleep[0] == 3

    def test_failed_crawl_reports_its_reason(self, no_sleep: list[float]) -> None:
        responses = [
            _response(202, json_body={"id": "c1"}),
            _crawl("failed", "robots.txt unreachable"),
            _pages(),
        ]
        with patch("httpx.Client.request", side_effect=responses):
            data = _make(SpicrawlCrawlComponent, url="https://example.com").crawl()

        assert "robots.txt unreachable" in data[0].data["error"]
        assert no_sleep[0] == 3

    def test_error_status_pages_are_left_out(self, no_sleep: list[float]) -> None:
        responses = [
            _response(202, json_body={"id": "c1"}),
            _crawl("completed"),
            _pages("https://example.com/gone", target_status=404),
        ]
        with patch("httpx.Client.request", side_effect=responses):
            data = _make(SpicrawlCrawlComponent, url="https://example.com").crawl()

        assert "returned no pages" in data[0].data["error"]
        assert no_sleep[0] == 3

    def test_start_error(self) -> None:
        response = _problem(409, "ERR::REQUEST::CONFLICT", "Two crawls are already running.")
        with patch("httpx.Client.request", return_value=response) as request:
            data = _make(SpicrawlCrawlComponent, url="https://example.com").crawl()

        assert request.call_count == 1
        assert "Two crawls are already running." in data[0].data["error"]
