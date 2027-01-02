"""Unit tests for the Suprsonic components with mocked HTTP calls.

Requests are intercepted at ``httpx.Client.request``, so the tests exercise the
real endpoints, headers, payloads and error handling of the client.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.suprsonic.suprsonic_common import API_BASE_URL
from lfx_bundles.suprsonic.suprsonic_company import SuprsonicCompanyComponent, bare_domain
from lfx_bundles.suprsonic.suprsonic_email_verify import SuprsonicEmailVerifyComponent
from lfx_bundles.suprsonic.suprsonic_scrape import SuprsonicScrapeComponent
from lfx_bundles.suprsonic.suprsonic_search import SuprsonicSearchComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "omk_test_suprsonic_key_placeholder"  # pragma: allowlist secret

ALL_COMPONENTS = [
    SuprsonicSearchComponent,
    SuprsonicScrapeComponent,
    SuprsonicCompanyComponent,
    SuprsonicEmailVerifyComponent,
]

SEARCH_DATA = {
    "answer": None,
    "citations": [],
    "organic_results": [
        {"title": "Langflow", "url": "https://www.langflow.org/", "snippet": "Build AI agents.", "position": 1},
        {"title": "Only a title", "url": "https://example.com/", "snippet": None, "position": 2},
    ],
    "related_searches": ["langflow docs"],
}


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("POST", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _ok(data: dict[str, Any]) -> httpx.Response:
    return _response(json_body={"success": True, "data": data, "error": None, "credits_used": 1})


def _make(component_class: type[Component], **values) -> Any:
    component = component_class()
    component.set(**{"api_key": API_KEY, **values})
    return component


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_input_names_do_not_shadow_component_attributes(component_class: type[Component]) -> None:
    shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_metadata(component_class: type[Component]) -> None:
    component = component_class()
    assert component.icon == "Zap"
    assert component.documentation.startswith("https://suprsonic.ai/docs/api")
    api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
    assert api_key.required is True


@pytest.mark.unit
def test_missing_api_key_makes_no_request() -> None:
    with patch("httpx.Client.request") as request:
        frame = _make(SuprsonicSearchComponent, api_key="  ", query="langflow").search_results()

    request.assert_not_called()
    assert "Enter a Suprsonic API key" in frame.iloc[0]["error"]


@pytest.mark.unit
class TestSuprsonicSearch:
    def test_results_and_answer_share_one_request(self) -> None:
        component = _make(SuprsonicSearchComponent, query="langflow", mode="serp", vertical="web", num_results=5)
        with patch("httpx.Client.request", return_value=_ok(SEARCH_DATA)) as request:
            frame = component.search_results()
            answer = component.search_answer()

        assert request.call_count == 1
        method, url = request.call_args.args[:2]
        assert (method, url) == ("POST", f"{API_BASE_URL}/v1/search")
        assert request.call_args.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
        assert request.call_args.kwargs["json"] == {
            "query": "langflow",
            "mode": "serp",
            "vertical": "web",
            "num_results": 5,
            "country": "us",
        }
        assert list(frame["url"]) == ["https://www.langflow.org/", "https://example.com/"]
        assert frame.iloc[0]["text"] == "Build AI agents."
        assert frame.iloc[1]["text"] == "Only a title"
        assert answer.data["related_searches"] == ["langflow docs"]
        assert "organic_results" not in answer.data

    def test_a_failed_request_is_shared_by_both_outputs(self) -> None:
        component = _make(SuprsonicSearchComponent, query="langflow")
        with patch("httpx.Client.request", side_effect=httpx.ReadTimeout("slow")) as request:
            frame = component.search_results()
            answer = component.search_answer()

        assert request.call_count == 1
        assert "timed out" in frame.iloc[0]["error"]
        assert "timed out" in answer.data["error"]

    def test_a_new_run_searches_again(self) -> None:
        component = _make(SuprsonicSearchComponent, query="langflow")
        with patch("httpx.Client.request", return_value=_ok(SEARCH_DATA)) as request:
            component.search_results()
            component._pre_run_setup()
            component.search_results()

        assert request.call_count == 2

    def test_ai_mode_on_a_google_vertical_reads_serp(self) -> None:
        component = _make(SuprsonicSearchComponent, query="coffee in Austin", mode="ai", vertical="maps")
        with patch("httpx.Client.request", return_value=_ok(SEARCH_DATA)) as request:
            component.search_results()

        assert request.call_args.kwargs["json"]["mode"] == "serp"
        assert request.call_args.kwargs["json"]["vertical"] == "maps"

    def test_written_answer_is_the_answer_text(self) -> None:
        data = {**SEARCH_DATA, "answer": "Langflow is a visual builder.", "citations": [{"url": "https://x.dev"}]}
        component = _make(SuprsonicSearchComponent, query="what is langflow", mode="ai")
        with patch("httpx.Client.request", return_value=_ok(data)):
            answer = component.search_answer()

        assert answer.text == "Langflow is a visual builder."
        assert answer.data["citations"] == [{"url": "https://x.dev"}]

    def test_max_results_is_clamped(self) -> None:
        component = _make(SuprsonicSearchComponent, query="langflow", num_results=500)
        with patch("httpx.Client.request", return_value=_ok(SEARCH_DATA)) as request:
            component.search_results()

        assert request.call_args.kwargs["json"]["num_results"] == 10

    def test_unknown_vertical_is_refused_without_a_request(self) -> None:
        component = _make(SuprsonicSearchComponent, query="langflow", vertical="images")
        with patch("httpx.Client.request") as request:
            frame = component.search_results()

        request.assert_not_called()
        assert "Choose a vertical" in frame.iloc[0]["error"]

    def test_empty_query_is_refused(self) -> None:
        with patch("httpx.Client.request") as request:
            frame = _make(SuprsonicSearchComponent, query="   ").search_results()

        request.assert_not_called()
        assert frame.iloc[0]["error"] == "Enter a search query."


@pytest.mark.unit
class TestSuprsonicScrape:
    def test_scrape_returns_content_as_text(self) -> None:
        page = {"content": "# Example", "title": "Example", "links": ["https://iana.org"], "description": None}
        component = _make(SuprsonicScrapeComponent, url=" https://example.com ", mode="standard")
        with patch("httpx.Client.request", return_value=_ok(page)) as request:
            data = component.scrape_page()

        assert request.call_args.args[1] == f"{API_BASE_URL}/v1/scrape"
        assert request.call_args.kwargs["json"] == {
            "url": "https://example.com",
            "mode": "standard",
            "output": "markdown",
            "main_content_only": True,
        }
        assert data.text == "# Example"
        assert data.data["title"] == "Example"
        assert "description" not in data.data

    def test_relative_url_is_refused_without_a_request(self) -> None:
        with patch("httpx.Client.request") as request:
            data = _make(SuprsonicScrapeComponent, url="example.com/pricing").scrape_page()

        request.assert_not_called()
        assert "absolute http(s) URL" in data.data["error"]


@pytest.mark.unit
class TestSuprsonicCompany:
    @pytest.mark.parametrize(
        ("raw", "domain"),
        [
            ("https://www.stripe.com/pricing", "stripe.com"),
            ("Stripe.com", "stripe.com"),
            ("http://acme.io", "acme.io"),
            ("https://stripe.com?source=agent", "stripe.com"),
            ("stripe.com:443/#about", "stripe.com"),
            ("https://[bad", ""),
        ],
    )
    def test_bare_domain(self, raw: str, domain: str) -> None:
        assert bare_domain(raw) == domain

    def test_company_uses_the_bare_domain(self) -> None:
        company = {"company_name": "Stripe", "domain": "stripe.com", "description": "Payments.", "employees": 14127}
        component = _make(SuprsonicCompanyComponent, domain="https://stripe.com/")
        with patch("httpx.Client.request", return_value=_ok(company)) as request:
            data = component.enrich_company()

        assert request.call_args.args[1] == f"{API_BASE_URL}/v1/companies/find"
        assert request.call_args.kwargs["json"] == {"domain": "stripe.com"}
        assert data.text == "Payments."
        assert data.data["employees"] == 14127


@pytest.mark.unit
class TestSuprsonicEmailVerify:
    def test_status_is_the_text(self) -> None:
        verification = {"email": "a@stripe.com", "status": "valid", "is_free_email": False}
        component = _make(SuprsonicEmailVerifyComponent, email="a@stripe.com")
        with patch("httpx.Client.request", return_value=_ok(verification)) as request:
            data = component.verify_email()

        assert request.call_args.args[1] == f"{API_BASE_URL}/v1/emails/verify"
        assert data.text == "valid"
        assert data.data["is_free_email"] is False

    def test_not_an_address_is_refused(self) -> None:
        with patch("httpx.Client.request") as request:
            data = _make(SuprsonicEmailVerifyComponent, email="nobody").verify_email()

        request.assert_not_called()
        assert "Enter an email address" in data.data["error"]


@pytest.mark.unit
class TestErrors:
    @pytest.mark.parametrize(
        ("status", "body", "expected"),
        [
            (401, {"detail": {"title": "Invalid API key", "detail": "API key not found or revoked"}}, "(401)"),
            (402, {"detail": {"title": "Insufficient credits", "detail": "This call needs 1 credit"}}, "(402)"),
            (429, {"detail": "Too many requests"}, "(429)"),
            (500, {"error": {"title": "Search failed", "detail": "Upstream error"}}, "(500)"),
        ],
    )
    def test_refusals_are_worded(self, status: int, body: dict[str, Any], expected: str) -> None:
        component = _make(SuprsonicEmailVerifyComponent, email="a@b.co")
        with patch("httpx.Client.request", return_value=_response(status, json_body=body)):
            data = component.verify_email()

        assert expected in data.data["error"]

    def test_unsuccessful_answer_is_an_error(self) -> None:
        body = {"success": False, "data": None, "error": {"title": "Place not found", "detail": "No place 'x'."}}
        component = _make(SuprsonicSearchComponent, query="x", vertical="reviews")
        with patch("httpx.Client.request", return_value=_response(200, json_body=body)):
            frame = component.search_results()

        assert "Place not found" in frame.iloc[0]["error"]

    def test_key_is_redacted_from_errors(self) -> None:
        component = _make(SuprsonicEmailVerifyComponent, email="a@b.co")
        leaked = {"detail": f"bad key {API_KEY}"}
        with patch("httpx.Client.request", return_value=_response(401, json_body=leaked)):
            data = component.verify_email()

        assert API_KEY not in data.data["error"]
        assert "***" in data.data["error"]

    def test_non_json_body_is_an_error(self) -> None:
        component = _make(SuprsonicEmailVerifyComponent, email="a@b.co")
        with patch("httpx.Client.request", return_value=_response(200, text="<html>oops</html>")):
            data = component.verify_email()

        assert "not JSON" in data.data["error"]

    def test_timeout_is_an_error(self) -> None:
        component = _make(SuprsonicScrapeComponent, url="https://example.com", timeout=5)
        with patch("httpx.Client.request", side_effect=httpx.ReadTimeout("slow")):
            data = component.scrape_page()

        assert "timed out after 5 seconds" in data.data["error"]
