"""Unit tests for the JobsPipe components with mocked HTTP calls.

Requests are intercepted at ``httpx.Client.request``, so the tests exercise the
real endpoints, headers, payloads and error handling of the client.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.jobspipe.jobspipe_common import API_BASE_URL
from lfx_bundles.jobspipe.jobspipe_company_jobs import JobsPipeCompanyJobsComponent
from lfx_bundles.jobspipe.jobspipe_search import JobsPipeSearchComponent
from lfx_bundles.jobspipe.jobspipe_stack_scan import JobsPipeStackScanComponent, normalize_domain

# Placeholder credential for the mocked API (not a real key).
API_KEY = "jp_live_test-placeholder-key"  # pragma: allowlist secret

ALL_COMPONENTS = [
    JobsPipeSearchComponent,
    JobsPipeCompanyJobsComponent,
    JobsPipeStackScanComponent,
]

JOB = {
    "id": "6caa6709-30c2-436c-85a1-4d16f711393f",
    "job_title": "Director of Finance",
    "company": "broccoli",
    "company_domain": "broccoli.ai",
    "url": "https://jobs.ashbyhq.com/broccoli/6caa6709-30c2-436c-85a1-4d16f711393f",
    "country_code": "US",
    "remote": False,
    "seniority": None,
    "description": "A very long posting text.",
}
SEARCH_BODY = {
    "metadata": {"total_results": 1, "credits_charged": 1, "credits_remaining": 999},
    "data": [JOB],
}
SCAN_BODY = {
    "domain": "stripe.com",
    "scanned_at": "2026-06-25T05:56:00Z",
    "http_status": 200,
    "detected": [
        {
            "slug": "react",
            "name": "React",
            "categories": ["JavaScript frameworks"],
            "confidence": 100,
            "version": None,
            "website": "https://react.dev",
            "saas": False,
            "oss": True,
        }
    ],
}


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("POST", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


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
    assert component.documentation.startswith("https://docs.jobspipe.dev")
    api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
    assert api_key.required is True


@pytest.mark.unit
def test_missing_api_key_makes_no_request() -> None:
    with patch("httpx.Client.request") as request:
        data = _make(JobsPipeSearchComponent, api_key="  ", job_titles="engineer").search()

    request.assert_not_called()
    assert "Enter a JobsPipe API key" in data[0].data["error"]


@pytest.mark.unit
class TestJobsPipeSearch:
    def test_search_sends_filters_and_bearer_key(self) -> None:
        component = _make(
            JobsPipeSearchComponent,
            job_titles="data engineer, analytics engineer",
            country_codes="us, gb",
            locations="Seattle",
            seniority="senior",
            skills="python, dbt",
            company_names="Stripe",
            remote_only=True,
            min_salary_usd=120000,
            posted_within_days=30,
            limit=25,
        )
        with patch("httpx.Client.request", return_value=_response(json_body=SEARCH_BODY)) as request:
            component.search()

        method, url = request.call_args.args
        assert method == "POST"
        assert url == f"{API_BASE_URL}/v1/jobs/search"
        assert request.call_args.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
        assert request.call_args.kwargs["json"] == {
            "limit": 25,
            "job_title_or": ["data engineer", "analytics engineer"],
            "job_location_or": ["Seattle"],
            "job_seniority_or": ["senior"],
            "skills_or": ["python", "dbt"],
            "company_name_or": ["Stripe"],
            "job_country_code_or": ["US", "GB"],
            "remote": True,
            "min_salary_usd": 120000,
            "posted_at_max_age_days": 30,
        }

    def test_unset_filters_are_not_sent(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=SEARCH_BODY)) as request:
            _make(JobsPipeSearchComponent).search()

        assert request.call_args.kwargs["json"] == {"limit": 10}

    def test_limit_and_days_are_clamped(self) -> None:
        component = _make(JobsPipeSearchComponent, limit=5000, posted_within_days=9999)
        with patch("httpx.Client.request", return_value=_response(json_body=SEARCH_BODY)) as request:
            component.search()

        assert request.call_args.kwargs["json"] == {"limit": 100, "posted_at_max_age_days": 365}

    def test_rows_drop_nulls_and_description_by_default(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=SEARCH_BODY)):
            data = _make(JobsPipeSearchComponent, job_titles="finance").search()

        assert [item.text for item in data] == ["Director of Finance at broccoli"]
        assert "description" not in data[0].data
        assert "seniority" not in data[0].data
        assert data[0].data["company_domain"] == "broccoli.ai"

    def test_include_description_keeps_the_posting_text(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=SEARCH_BODY)):
            data = _make(JobsPipeSearchComponent, include_description=True).search()

        assert data[0].data["description"] == "A very long posting text."

    def test_dataframe_has_one_row_per_job(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=SEARCH_BODY)):
            frame = _make(JobsPipeSearchComponent).search_dataframe()

        assert len(frame) == 1
        assert frame.iloc[0]["job_title"] == "Director of Finance"

    def test_status_reports_remaining_credits(self) -> None:
        component = _make(JobsPipeSearchComponent)
        with patch("httpx.Client.request", return_value=_response(json_body=SEARCH_BODY)):
            component.search()

        assert component.status == "Found 1 jobs. 999 credits remaining."

    def test_response_without_data_list_is_an_error(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"metadata": {}})):
            data = _make(JobsPipeSearchComponent).search()

        assert "without a data list" in data[0].data["error"]

    @pytest.mark.parametrize(
        ("status", "label"),
        [
            (401, "rejected the API key (401)"),
            (402, "out of credits (402)"),
            (429, "rate limit exceeded (429)"),
            (504, "API error (504)"),
        ],
    )
    def test_http_errors_are_returned_and_key_is_redacted(self, status: int, label: str) -> None:
        body = {"error": f"Bad request for {API_KEY}"}
        with patch("httpx.Client.request", return_value=_response(status, json_body=body)):
            data = _make(JobsPipeSearchComponent).search()

        error = data[0].data["error"]
        assert label in error
        assert API_KEY not in error

    def test_key_cut_at_the_detail_limit_is_still_redacted(self) -> None:
        body = {"error": "x" * 290 + API_KEY}
        with patch("httpx.Client.request", return_value=_response(500, json_body=body)):
            data = _make(JobsPipeSearchComponent).search()

        assert API_KEY[:10] not in data[0].data["error"]

    def test_non_json_error_body_is_summarised(self) -> None:
        with patch("httpx.Client.request", return_value=_response(502, text="<html>Bad gateway</html>")):
            data = _make(JobsPipeSearchComponent).search()

        assert data[0].data["error"].startswith("JobsPipe API error (502)")

    def test_non_json_success_body_is_an_error(self) -> None:
        with patch("httpx.Client.request", return_value=_response(200, text="not json")):
            data = _make(JobsPipeSearchComponent).search()

        assert "not JSON" in data[0].data["error"]

    def test_timeout_is_reported(self) -> None:
        with patch("httpx.Client.request", side_effect=httpx.ReadTimeout("slow")):
            data = _make(JobsPipeSearchComponent, timeout=5).search()

        assert data[0].data["error"] == "JobsPipe request timed out after 5 seconds."

    def test_connection_error_is_reported(self) -> None:
        with patch("httpx.Client.request", side_effect=httpx.ConnectError("refused")):
            data = _make(JobsPipeSearchComponent).search()

        assert "Could not reach the JobsPipe API: ConnectError" in data[0].data["error"]


@pytest.mark.unit
class TestJobsPipeCompanyJobs:
    def test_sends_company_names_and_optional_filters(self) -> None:
        component = _make(
            JobsPipeCompanyJobsComponent,
            company_names="Stripe,\nDatadog",
            job_titles="engineer",
            posted_within_days=7,
        )
        with patch("httpx.Client.request", return_value=_response(json_body=SEARCH_BODY)) as request:
            data = component.company_jobs()

        assert request.call_args.args == ("POST", f"{API_BASE_URL}/v1/jobs/search")
        assert request.call_args.kwargs["json"] == {
            "company_name_or": ["Stripe", "Datadog"],
            "limit": 25,
            "job_title_or": ["engineer"],
            "posted_at_max_age_days": 7,
        }
        assert data[0].data["job_title"] == "Director of Finance"

    def test_no_company_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            data = _make(JobsPipeCompanyJobsComponent, company_names=" , ").company_jobs()

        request.assert_not_called()
        assert data[0].data["error"] == "Enter at least one company name."

    def test_api_error_is_returned(self) -> None:
        with patch("httpx.Client.request", return_value=_response(402, json_body={"error": "Quota exceeded"})):
            data = _make(JobsPipeCompanyJobsComponent, company_names="Stripe").company_jobs()

        assert data[0].data["error"] == "JobsPipe account is out of credits (402): Quota exceeded"


@pytest.mark.unit
class TestJobsPipeStackScan:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("stripe.com", "stripe.com"),
            ("https://www.Stripe.com/pricing?x=1", "www.stripe.com"),
            ("  stripe.com/docs ", "stripe.com"),
            ("stripe.com/docs//intro", "stripe.com"),
            ("//stripe.com/docs", "stripe.com"),
            ("", ""),
            ("http://[bad", ""),
        ],
    )
    def test_normalize_domain(self, value: str, expected: str) -> None:
        assert normalize_domain(value) == expected

    def test_scan_sends_domain_and_mode_and_returns_one_row_per_technology(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=SCAN_BODY)) as request:
            data = _make(JobsPipeStackScanComponent, domain="https://stripe.com/", mode="html").scan()

        assert request.call_args.args == ("POST", f"{API_BASE_URL}/v1/stack/scan")
        assert request.call_args.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
        assert request.call_args.kwargs["json"] == {"domain": "stripe.com", "mode": "html"}
        assert [item.text for item in data] == ["React"]
        assert data[0].data["domain"] == "stripe.com"
        assert data[0].data["oss"] is True
        assert "version" not in data[0].data

    def test_unknown_mode_falls_back_to_auto(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body=SCAN_BODY)) as request:
            _make(JobsPipeStackScanComponent, domain="stripe.com", mode="bogus").scan()

        assert request.call_args.kwargs["json"]["mode"] == "auto"

    def test_empty_domain_makes_no_request(self) -> None:
        with patch("httpx.Client.request") as request:
            data = _make(JobsPipeStackScanComponent, domain="  ").scan()

        request.assert_not_called()
        assert "Enter a domain" in data[0].data["error"]

    def test_unreachable_domain_is_an_error(self) -> None:
        body = {"domain": "nowhere.invalid", "http_status": 0, "detected": []}
        component = _make(JobsPipeStackScanComponent, domain="nowhere.invalid")
        with patch("httpx.Client.request", return_value=_response(json_body=body)):
            data = component.scan()

        assert data[0].data["error"] == "JobsPipe could not reach nowhere.invalid."
        assert component.status == "JobsPipe could not reach nowhere.invalid."

    def test_reachable_domain_without_technologies_returns_no_rows(self) -> None:
        body = {"domain": "example.com", "http_status": 200, "detected": []}
        component = _make(JobsPipeStackScanComponent, domain="example.com")
        with patch("httpx.Client.request", return_value=_response(json_body=body)):
            data = component.scan()

        assert data == []
        assert component.status == "Detected 0 technologies on example.com."

    def test_response_without_detected_list_is_an_error(self) -> None:
        with patch("httpx.Client.request", return_value=_response(json_body={"domain": "stripe.com"})):
            data = _make(JobsPipeStackScanComponent, domain="stripe.com").scan()

        assert "without a detected list" in data[0].data["error"]
