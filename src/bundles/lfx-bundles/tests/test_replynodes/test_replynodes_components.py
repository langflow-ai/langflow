"""Unit tests for the ReplyNodes components with mocked HTTP calls.

Requests are intercepted at ``httpx.Client.request``, so the tests exercise the
real endpoints, headers, query parameters and error handling of the client.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.replynodes.replynodes_brand import ReplyNodesBrandComponent
from lfx_bundles.replynodes.replynodes_common import API_BASE_URL, bare_domain
from lfx_bundles.replynodes.replynodes_company_search import ReplyNodesCompanySearchComponent
from lfx_bundles.replynodes.replynodes_crawl import ReplyNodesCrawlComponent
from lfx_bundles.replynodes.replynodes_logo import ReplyNodesLogoComponent
from lfx_bundles.replynodes.replynodes_map import ReplyNodesMapComponent
from lfx_bundles.replynodes.replynodes_scrape import ReplyNodesScrapeComponent
from lfx_bundles.replynodes.replynodes_web_search import ReplyNodesWebSearchComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "test-replynodes-api-key-placeholder"  # pragma: allowlist secret

ALL_COMPONENTS = [
    ReplyNodesScrapeComponent,
    ReplyNodesWebSearchComponent,
    ReplyNodesMapComponent,
    ReplyNodesCrawlComponent,
    ReplyNodesCompanySearchComponent,
    ReplyNodesBrandComponent,
    ReplyNodesLogoComponent,
]


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _ok(data: Any) -> httpx.Response:
    return _response(json_body={"data": data})


def _make(component_class: type[Component], **values) -> Any:
    component = component_class()
    component.set(**{"api_key": API_KEY, **values})
    return component


def _params(request) -> dict[str, Any]:
    return request.call_args.kwargs["params"]


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_input_names_do_not_shadow_component_attributes(component_class: type[Component]) -> None:
    shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_metadata(component_class: type[Component]) -> None:
    component = component_class()
    assert component.icon == "ReplyNodes"
    assert component.documentation.startswith("https://docs.replynodes.com")
    api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
    assert api_key.required is True
    assert "platform.replynodes.com/api-keys" in api_key.info


@pytest.mark.unit
def test_missing_api_key_makes_no_request() -> None:
    with patch("httpx.Client.request") as request:
        data = _make(ReplyNodesWebSearchComponent, api_key="  ", query="langflow").search()

    request.assert_not_called()
    assert "Enter a ReplyNodes API key" in data[0].data["error"]


@pytest.mark.unit
class TestScrape:
    def test_scrape_sends_url_and_bearer_key(self) -> None:
        body = {"url": "https://n8n.io/", "title": "n8n", "markdown": "# n8n", "links": []}
        with patch("httpx.Client.request", return_value=_ok(body)) as request:
            page = _make(ReplyNodesScrapeComponent, url="https://n8n.io").scrape_page()

        method, url = request.call_args.args
        assert (method, url) == ("GET", f"{API_BASE_URL}/v1/webcontext/scrape")
        assert request.call_args.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
        assert _params(request) == {"url": "https://n8n.io"}
        assert page.text == "# n8n"
        assert page.data["url"] == "https://n8n.io/"
        assert page.data["title"] == "n8n"

    def test_optional_parameters_are_sent(self) -> None:
        component = _make(
            ReplyNodesScrapeComponent,
            url="https://n8n.io",
            include_selectors="main, article",
            exclude_selectors="nav",
            max_chars=500,
        )
        with patch("httpx.Client.request", return_value=_ok({"markdown": ""})) as request:
            component.scrape_page()

        assert _params(request) == {
            "url": "https://n8n.io",
            "include_selectors": "main,article",
            "exclude_selectors": "nav",
            "max_chars": 500,
        }

    @pytest.mark.parametrize("bad_url", ["", "n8n.io", "ftp://n8n.io", "http://"])
    def test_invalid_url_makes_no_request(self, bad_url: str) -> None:
        with patch("httpx.Client.request") as request:
            page = _make(ReplyNodesScrapeComponent, url=bad_url).scrape_page()

        request.assert_not_called()
        assert "absolute http(s) URL" in page.data["error"]


@pytest.mark.unit
class TestWebSearch:
    RESULTS = [
        {
            "rank": 1,
            "title": "Langflow",
            "snippet": "Build agents.",
            "url": "https://www.langflow.org/",
            "domain": "www.langflow.org",
        },
        {"rank": 2, "title": "Docs", "snippet": "", "url": "https://docs.langflow.org/", "domain": "docs.langflow.org"},
    ]

    def test_results_are_read_from_the_nested_data_list(self) -> None:
        body = {"data": self.RESULTS, "pagination": {"page": 1}}
        with patch("httpx.Client.request", return_value=_ok(body)) as request:
            rows = _make(ReplyNodesWebSearchComponent, query="langflow").search()

        assert request.call_args.args == ("GET", f"{API_BASE_URL}/v1/web/search")
        assert _params(request) == {"q": "langflow"}
        assert [row.text for row in rows] == ["Build agents.", "Docs"]
        assert {key: rows[0].data[key] for key in ("rank", "title", "snippet", "url", "domain")} == self.RESULTS[0]

    def test_limit_is_sent_and_clamped(self) -> None:
        with patch("httpx.Client.request", return_value=_ok({"data": []})) as request:
            _make(ReplyNodesWebSearchComponent, query="langflow", limit=1000).search()

        assert _params(request) == {"q": "langflow", "limit": 100}

    def test_dataframe_has_one_row_per_result(self) -> None:
        with patch("httpx.Client.request", return_value=_ok({"data": self.RESULTS})):
            frame = _make(ReplyNodesWebSearchComponent, query="langflow").search_dataframe()

        assert list(frame["url"]) == ["https://www.langflow.org/", "https://docs.langflow.org/"]

    def test_empty_query_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            rows = _make(ReplyNodesWebSearchComponent, query="   ").search()

        request.assert_not_called()
        assert rows[0].data["error"] == "Enter a search query."

    def test_response_without_results_list_is_an_error(self) -> None:
        with patch("httpx.Client.request", return_value=_ok({"pagination": {}})):
            rows = _make(ReplyNodesWebSearchComponent, query="langflow").search()

        assert "without a results list" in rows[0].data["error"]


@pytest.mark.unit
class TestMap:
    def test_urls_become_rows(self) -> None:
        body = {"url": "https://docs.replynodes.com", "count": 2, "urls": ["https://a.test/1", "https://a.test/2"]}
        with patch("httpx.Client.request", return_value=_ok(body)) as request:
            rows = _make(ReplyNodesMapComponent, url="https://docs.replynodes.com").map_site()

        assert request.call_args.args == ("GET", f"{API_BASE_URL}/v1/webcontext/map")
        assert _params(request) == {"url": "https://docs.replynodes.com"}
        assert [row.data["url"] for row in rows] == ["https://a.test/1", "https://a.test/2"]

    def test_dataframe(self) -> None:
        with patch("httpx.Client.request", return_value=_ok({"urls": ["https://a.test/1"]})):
            frame = _make(ReplyNodesMapComponent, url="https://a.test").map_dataframe()

        assert list(frame["url"]) == ["https://a.test/1"]

    def test_invalid_url_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            rows = _make(ReplyNodesMapComponent, url="not a url").map_site()

        request.assert_not_called()
        assert "absolute http(s) URL" in rows[0].data["error"]

    def test_response_without_urls_is_an_error(self) -> None:
        with patch("httpx.Client.request", return_value=_ok({"count": 0})):
            rows = _make(ReplyNodesMapComponent, url="https://a.test").map_site()

        assert "without a urls list" in rows[0].data["error"]


@pytest.mark.unit
class TestCrawl:
    PAGES = [
        {"url": "https://a.test/", "depth": 0, "title": "Home", "markdown": "# Home", "metadata": {}},
        {"url": "https://a.test/x", "depth": 1, "title": "X", "markdown": "# X", "metadata": {}},
    ]

    def test_pages_become_rows(self) -> None:
        with patch("httpx.Client.request", return_value=_ok({"pages": self.PAGES, "total": 2})) as request:
            rows = _make(ReplyNodesCrawlComponent, url="https://a.test", max_pages=2, max_depth=1).crawl()

        assert request.call_args.args == ("GET", f"{API_BASE_URL}/v1/webcontext/crawl")
        assert _params(request) == {"url": "https://a.test", "max_pages": 2, "max_depth": 1}
        assert [row.text for row in rows] == ["# Home", "# X"]
        assert (rows[1].data["url"], rows[1].data["depth"], rows[1].data["title"]) == ("https://a.test/x", 1, "X")
        assert "metadata" not in rows[1].data

    @pytest.mark.parametrize(("pages", "depth", "expected"), [(500, 9, (50, 3)), (0, 0, (1, 1)), (-4, -1, (1, 1))])
    def test_limits_are_clamped(self, pages: int, depth: int, expected: tuple[int, int]) -> None:
        with patch("httpx.Client.request", return_value=_ok({"pages": []})) as request:
            _make(ReplyNodesCrawlComponent, url="https://a.test", max_pages=pages, max_depth=depth).crawl()

        assert (_params(request)["max_pages"], _params(request)["max_depth"]) == expected


@pytest.mark.unit
class TestCompanySearch:
    RESULTS = [
        {
            "name": "Stripe",
            "domain": "stripe.com",
            "description": "Economic infrastructure for the internet.",
            "industries": ["fintech"],
            "headquarters": {"country": "US"},
            "employees": {"count": 8000},
            "funding": {"total": 1},
            "sources": ["x"],
        },
    ]

    def test_keyword_search_returns_company_rows(self) -> None:
        with patch("httpx.Client.request", return_value=_ok({"results": self.RESULTS})) as request:
            rows = _make(ReplyNodesCompanySearchComponent, query="payments").search()

        assert request.call_args.args == ("GET", f"{API_BASE_URL}/v1/company/search")
        assert _params(request) == {"query": "payments"}
        assert rows[0].text == "Economic infrastructure for the internet."
        assert rows[0].data["domain"] == "stripe.com"
        assert rows[0].data["industries"] == ["fintech"]
        assert "sources" not in rows[0].data

    def test_filters_are_sent(self) -> None:
        component = _make(
            ReplyNodesCompanySearchComponent,
            query="payments",
            countries=" US, GB ",
            employees_min=10,
            employees_max=500,
        )
        with patch("httpx.Client.request", return_value=_ok({"results": []})) as request:
            component.search()

        assert _params(request) == {
            "query": "payments",
            "countries": "US,GB",
            "employees_min": 10,
            "employees_max": 500,
        }

    def test_empty_query_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            rows = _make(ReplyNodesCompanySearchComponent, query="").search()

        request.assert_not_called()
        assert rows[0].data["error"] == "Enter a search query."


@pytest.mark.unit
class TestBrand:
    PROFILE = {"domain": "stripe.com", "name": "Stripe", "description": "Payments.", "colors": []}

    def test_domain_is_sent_bare(self) -> None:
        with patch("httpx.Client.request", return_value=_ok(self.PROFILE)) as request:
            brand = _make(ReplyNodesBrandComponent, domain="https://www.Stripe.com/pricing").get_brand()

        assert request.call_args.args == ("GET", f"{API_BASE_URL}/v1/brand/retrieve")
        assert _params(request) == {"domain": "stripe.com"}
        assert brand.text == "Payments."
        assert brand.data["name"] == "Stripe"

    def test_url_is_used_when_domain_is_empty(self) -> None:
        with patch("httpx.Client.request", return_value=_ok(self.PROFILE)) as request:
            _make(ReplyNodesBrandComponent, url="https://stripe.com/docs").get_brand()

        assert _params(request) == {"url": "https://stripe.com/docs"}

    def test_domain_or_url_is_required(self) -> None:
        with patch("httpx.Client.request") as request:
            brand = _make(ReplyNodesBrandComponent).get_brand()

        request.assert_not_called()
        assert "Enter a domain" in brand.data["error"]


@pytest.mark.unit
class TestLogo:
    def test_logo_kit(self) -> None:
        body = {
            "url": "https://stripe.com",
            "brand": {"name": "Stripe", "logo_url": "data:image/svg+xml,x", "logos": []},
        }
        with patch("httpx.Client.request", return_value=_ok(body)) as request:
            kit = _make(ReplyNodesLogoComponent, domain="www.stripe.com").get_logo()

        assert request.call_args.args == ("GET", f"{API_BASE_URL}/v1/brand/logo")
        assert _params(request) == {"domain": "stripe.com"}
        assert kit.text == "Stripe"
        assert kit.data["brand"]["logo_url"] == "data:image/svg+xml,x"

    def test_invalid_domain_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            kit = _make(ReplyNodesLogoComponent, domain="localhost").get_logo()

        request.assert_not_called()
        assert "Enter a domain" in kit.data["error"]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("value", "expected"),
    [("stripe.com", "stripe.com"), ("WWW.Stripe.com", "stripe.com"), ("https://stripe.com/a?b=1", "stripe.com")],
)
def test_bare_domain(value: str, expected: str) -> None:
    assert bare_domain(value) == expected


@pytest.mark.unit
class TestErrors:
    def _error(self, status: int, body: Any) -> str:
        with patch("httpx.Client.request", return_value=_response(status, json_body=body)):
            rows = _make(ReplyNodesWebSearchComponent, query="langflow").search()
        return rows[0].data["error"]

    def test_api_error_object_message_and_code_are_shown(self) -> None:
        error = self._error(
            409, {"error": {"code": "idempotency_replay_unavailable", "message": "try again", "request_id": "r"}}
        )
        assert error == "ReplyNodes API error (409): try again [idempotency_replay_unavailable]"

    def test_rate_limit_and_credit_labels(self) -> None:
        assert "rate limit exceeded (429)" in self._error(
            429, {"error": {"code": "rate_limited", "message": "slow down"}}
        )
        assert "no credits left (402)" in self._error(
            402, {"error": {"code": "insufficient_credits", "message": "empty"}}
        )

    def test_key_in_error_detail_is_redacted(self) -> None:
        error = self._error(401, {"error": {"code": "bad", "message": f"Key {API_KEY} is bad"}})
        assert "rejected the API key (401)" in error
        assert API_KEY not in error

    def test_key_cut_at_the_detail_limit_is_still_redacted(self) -> None:
        error = self._error(500, {"error": {"code": "x", "message": "x" * 290 + API_KEY}})
        assert API_KEY not in error
        assert API_KEY[:5] not in error

    def test_non_json_error_body_is_truncated_and_redacted(self) -> None:
        with patch("httpx.Client.request", return_value=_response(502, text=f"bad gateway {API_KEY}" + "y" * 500)):
            rows = _make(ReplyNodesWebSearchComponent, query="langflow").search()

        error = rows[0].data["error"]
        assert error.startswith("ReplyNodes API error (502): bad gateway ***")
        assert API_KEY not in error
        assert len(error) < 400

    def test_timeout_and_transport_errors(self) -> None:
        with patch("httpx.Client.request", side_effect=httpx.ReadTimeout("slow")):
            rows = _make(ReplyNodesWebSearchComponent, query="langflow", timeout=5).search()
        assert rows[0].data["error"] == "ReplyNodes request timed out after 5 seconds."

        with patch("httpx.Client.request", side_effect=httpx.ConnectError(f"refused {API_KEY}")):
            rows = _make(ReplyNodesWebSearchComponent, query="langflow").search()
        assert "Could not reach the ReplyNodes API" in rows[0].data["error"]
        assert API_KEY not in rows[0].data["error"]

    def test_success_body_that_is_not_json_or_has_no_data(self) -> None:
        with patch("httpx.Client.request", return_value=_response(200, text="<html>")):
            rows = _make(ReplyNodesWebSearchComponent, query="langflow").search()
        assert "not JSON" in rows[0].data["error"]

        with patch("httpx.Client.request", return_value=_response(200, json_body=[1])):
            rows = _make(ReplyNodesWebSearchComponent, query="langflow").search()
        assert "unexpected response shape" in rows[0].data["error"]

    def test_error_is_returned_by_single_output_components(self) -> None:
        with patch("httpx.Client.request", return_value=_response(401, json_body={"error": {"message": "no"}})):
            page = _make(ReplyNodesScrapeComponent, url="https://a.test").scrape_page()
            brand = _make(ReplyNodesBrandComponent, domain="a.test").get_brand()
            kit = _make(ReplyNodesLogoComponent, domain="a.test").get_logo()

        for result in (page, brand, kit):
            assert "rejected the API key (401)" in result.data["error"]
