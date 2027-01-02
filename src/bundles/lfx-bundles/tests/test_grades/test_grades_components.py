"""Unit tests for the Grades.com components with mocked HTTP calls.

Requests are intercepted at ``httpx.AsyncClient.request``, so the tests exercise the real
URL, query, body, headers and error handling of the client. Nothing reaches the network.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles.grades.grades_businesses import GradesBusinessesComponent
from lfx_bundles.grades.grades_common import API_BASE_URL
from lfx_bundles.grades.grades_reply_draft import GradesReplyDraftComponent
from lfx_bundles.grades.grades_review_request import GradesReviewRequestComponent
from lfx_bundles.grades.grades_review_summary import GradesReviewSummaryComponent
from lfx_bundles.grades.grades_reviews_search import GradesReviewsSearchComponent

# Placeholder credential for the mocked API (not a real key).
API_KEY = "gk_test_placeholder_key_0123456789"  # pragma: allowlist secret
BIZ = "11111111-1111-4111-8111-111111111111"
REV = "22222222-2222-4222-8222-222222222222"

ALL_COMPONENTS = [
    GradesBusinessesComponent,
    GradesReviewsSearchComponent,
    GradesReviewSummaryComponent,
    GradesReplyDraftComponent,
    GradesReviewRequestComponent,
]

REVIEW = {
    "uuid": REV,
    "source_name": "Google",
    "rating": 2,
    "recommendation": None,
    "author": "Pat",
    "text": "Slow service.",
    "text_notice": None,
    "published_at": "2026-12-20T10:00:00Z",
    "external_url": "https://maps.google.com/review/1",
    "response_text": None,
    "needs_reply": True,
}


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None, headers: Any = None):
    request = httpx.Request("GET", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, headers=headers, request=request)
    return httpx.Response(status_code, json=json_body, headers=headers, request=request)


def _call(mock) -> tuple[str, str, dict[str, Any]]:
    """Method, URL and keyword arguments of the one request the component sent."""
    mock.assert_called_once()
    method, url = mock.call_args.args[:2]
    return method, url, mock.call_args.kwargs


def _make(component_class, **values):
    component = component_class()
    component.set(**{"api_key": API_KEY, **values})
    return component


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
class TestMetadata:
    def test_inputs_do_not_shadow_component_attributes(self, component_class) -> None:
        shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
        assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"

    def test_metadata_and_required_key(self, component_class) -> None:
        component = component_class()
        assert component.icon == "Star"
        assert component.display_name.startswith("Grades.com ")
        assert "grades.com" in component.documentation
        api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
        assert api_key.required is True
        assert type(api_key).__name__ == "SecretStrInput"

    def test_the_key_is_never_a_tool_argument(self, component_class) -> None:
        tool_inputs = {inp.name for inp in component_class.inputs if getattr(inp, "tool_mode", False)}
        assert tool_inputs
        assert not tool_inputs & {"api_key", "timeout", "max_results", "delay_minutes"}

    async def test_missing_key_makes_no_request(self, component_class) -> None:
        values = {"business_id": BIZ, "review_id": REV, "email": "anna@example.com"}
        component = component_class()
        component.set(
            api_key="", **{k: v for k, v in values.items() if any(i.name == k for i in component_class.inputs)}
        )
        method = getattr(component, component_class.outputs[0].method)
        with patch("httpx.AsyncClient.request") as request:
            result = await method()
        request.assert_not_called()
        error = result.to_dict(orient="records")[0]["error"] if hasattr(result, "to_dict") else result.data["error"]
        assert "Enter a Grades.com API key" in error


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
async def test_tool_arguments_are_the_tool_mode_inputs(component_class) -> None:
    tools = await _make(component_class).to_toolkit()
    assert len(tools) == 1
    arguments = set(tools[0].args)
    expected = {inp.name for inp in component_class.inputs if getattr(inp, "tool_mode", False)}
    assert arguments == expected
    assert "api_key" not in arguments


@pytest.mark.unit
async def test_toolkit_call_runs_the_component() -> None:
    tools = await _make(GradesBusinessesComponent).to_toolkit()
    body = {"data": [{"uuid": BIZ, "name": "Acme Dental"}]}
    with patch("httpx.AsyncClient.request", return_value=_response(json_body=body)) as request:
        result = await tools[0].ainvoke({"name_contains": "acme"})
    request.assert_called_once()
    assert BIZ in str(result)


@pytest.mark.unit
class TestDescriptions:
    def test_review_request_says_it_sends_a_real_email_and_needs_confirmation(self) -> None:
        text = GradesReviewRequestComponent.description
        assert "sends a real email" in text
        assert "explicitly asked" in text
        assert "confirm" in text

    def test_reply_draft_posts_nothing(self) -> None:
        assert "nothing is saved or posted" in GradesReplyDraftComponent.description


@pytest.mark.unit
class TestBusinesses:
    async def test_lists_businesses_with_a_bearer_key(self) -> None:
        body = {
            "data": [
                {
                    "uuid": BIZ,
                    "name": "Acme Dental",
                    "location_nickname": "Midtown",
                    "address": {"city": "New York"},
                    "website": "https://acme.example",
                },
                {"uuid": "33333333-3333-4333-8333-333333333333", "name": "Acme Labs", "address": None},
            ]
        }
        with patch("httpx.AsyncClient.request", return_value=_response(json_body=body)) as request:
            table = await _make(GradesBusinessesComponent).list_businesses()

        method, url, kwargs = _call(request)
        assert (method, url) == ("GET", f"{API_BASE_URL}/companies")
        assert kwargs["headers"]["authorization"] == f"Bearer {API_KEY}"
        assert kwargs["headers"]["accept"] == "application/json"
        rows = table.to_dict(orient="records")
        assert [row["id"] for row in rows] == [BIZ, "33333333-3333-4333-8333-333333333333"]
        assert rows[0]["city"] == "New York"
        assert rows[0]["text"] == "Acme Dental (Midtown, New York)"
        assert rows[1]["text"] == "Acme Labs"

    async def test_name_filter_is_applied(self) -> None:
        body = {"data": [{"uuid": BIZ, "name": "Acme Dental"}, {"uuid": REV, "name": "Other"}]}
        with patch("httpx.AsyncClient.request", return_value=_response(json_body=body)):
            table = await _make(GradesBusinessesComponent, name_contains=" dental ").list_businesses()
        assert [row["id"] for row in table.to_dict(orient="records")] == [BIZ]

    async def test_empty_account_is_an_empty_table(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_response(json_body={"data": []})):
            table = await _make(GradesBusinessesComponent).list_businesses()
        assert len(table) == 0


@pytest.mark.unit
class TestReviewsSearch:
    async def test_sends_the_filters_and_maps_rows(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_response(json_body={"data": [REVIEW]})) as request:
            table = await _make(
                GradesReviewsSearchComponent,
                business_id=f" {BIZ} ",
                search_query=" slow ",
                needs_reply=True,
                min_rating=1,
                max_rating=3,
                published_from="2026-12-01",
                published_to="2026-12-31",
                max_results=10,
            ).search_reviews()

        method, url, kwargs = _call(request)
        assert (method, url) == ("GET", f"{API_BASE_URL}/companies/{BIZ}/reviews")
        assert kwargs["params"] == {
            "s": "slow",
            "min_rating": 1,
            "max_rating": 3,
            "published_from": "2026-12-01",
            "published_to": "2026-12-31",
            "limit": 10,
            "needs_reply": "true",
        }
        row = table.to_dict(orient="records")[0]
        assert row["id"] == REV
        assert row["site"] == "Google"
        assert row["rating"] == 2
        assert row["review_text"] == "Slow service."
        assert row["text"] == "Slow service."
        assert row["needs_reply"] is True

    async def test_defaults_send_only_the_limit(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_response(json_body={"data": []})) as request:
            await _make(GradesReviewsSearchComponent, business_id=BIZ).search_reviews()
        assert _call(request)[2]["params"] == {"limit": 25}

    async def test_withheld_text_shows_the_note(self) -> None:
        review = {**REVIEW, "text": None, "text_notice": "This review site does not allow its text here."}
        with patch("httpx.AsyncClient.request", return_value=_response(json_body={"data": [review]})):
            table = await _make(GradesReviewsSearchComponent, business_id=BIZ).search_reviews()
        row = table.to_dict(orient="records")[0]
        assert row["review_text"] == ""
        assert row["text"] == row["note"] == "This review site does not allow its text here."

    @pytest.mark.parametrize(("requested", "sent"), [(0, 1), (-5, 1), (500, 100), (None, 1)])
    async def test_limit_is_kept_between_1_and_100(self, requested, sent: int) -> None:
        with patch("httpx.AsyncClient.request", return_value=_response(json_body={"data": []})) as request:
            await _make(GradesReviewsSearchComponent, business_id=BIZ, max_results=requested).search_reviews()
        assert _call(request)[2]["params"]["limit"] == sent

    @pytest.mark.parametrize(
        ("values", "message"),
        [
            ({"business_id": "Acme"}, "Business ID must be an ID"),
            ({"business_id": "../companies"}, "Business ID must be an ID"),
            ({"business_id": BIZ, "min_rating": 7}, "Lowest rating must be a whole number from 1 to 5"),
            ({"business_id": BIZ, "published_from": "last week"}, "Published From must be a date"),
        ],
    )
    async def test_bad_input_makes_no_request(self, values, message: str) -> None:
        with patch("httpx.AsyncClient.request") as request:
            table = await _make(GradesReviewsSearchComponent, **values).search_reviews()
        request.assert_not_called()
        assert message in table.to_dict(orient="records")[0]["error"]


@pytest.mark.unit
class TestReviewSummary:
    async def test_returns_the_totals(self) -> None:
        stats = {
            "total": 12,
            "average_rating": 4.5,
            "unanswered": 3,
            "by_rating": {"5": 9, "1": 3},
            "by_platform": {"Google": 12},
        }
        with patch("httpx.AsyncClient.request", return_value=_response(json_body={"data": stats})) as request:
            result = await _make(
                GradesReviewSummaryComponent, business_id=BIZ, from_date="2026-12-01", to_date="2026-12-31"
            ).review_summary()

        method, url, kwargs = _call(request)
        assert (method, url) == ("GET", f"{API_BASE_URL}/companies/{BIZ}/stats/period")
        assert kwargs["params"] == {"from": "2026-12-01", "to": "2026-12-31"}
        assert result.data["total"] == 12
        assert result.data["by_platform"] == {"Google": 12}
        assert result.text == "12 reviews from 2026-12-01 to 2026-12-31, average rating 4.5, 3 without a reply."

    async def test_empty_from_date_is_30_days_before_to_date(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_response(json_body={"data": {"total": 0}})) as request:
            await _make(GradesReviewSummaryComponent, business_id=BIZ, to_date="2026-12-31").review_summary()
        assert _call(request)[2]["params"] == {"from": "2026-12-02", "to": "2026-12-31"}

    @pytest.mark.parametrize(
        ("from_date", "to_date", "message"),
        [
            ("2026-12-31", "2026-12-01", "must be on or before"),
            ("2025-01-01", "2026-12-31", "at most 366 days"),
        ],
    )
    async def test_bad_period_makes_no_request(self, from_date: str, to_date: str, message: str) -> None:
        with patch("httpx.AsyncClient.request") as request:
            result = await _make(
                GradesReviewSummaryComponent, business_id=BIZ, from_date=from_date, to_date=to_date
            ).review_summary()
        request.assert_not_called()
        assert message in result.data["error"]


@pytest.mark.unit
class TestReplyDraft:
    async def test_posts_to_the_draft_endpoint_and_returns_text(self) -> None:
        answer = {"data": {"draft": "Thank you, Pat.", "needs_review": True, "remaining_this_month": 41}}
        with patch("httpx.AsyncClient.request", return_value=_response(json_body=answer)) as request:
            result = await _make(
                GradesReplyDraftComponent, business_id=BIZ, review_id=REV, instructions=" Mention the new hours. "
            ).draft_reply()

        method, url, kwargs = _call(request)
        assert (method, url) == ("POST", f"{API_BASE_URL}/companies/{BIZ}/reviews/{REV}/reply-draft")
        assert kwargs["json"] == {"instructions": "Mention the new hours."}
        assert result.text == "Thank you, Pat."
        assert result.data["needs_review"] is True
        assert result.data["remaining_this_month"] == 41

    async def test_no_instructions_sends_an_empty_body(self) -> None:
        answer = {"data": {"draft": "Thanks!"}}
        with patch("httpx.AsyncClient.request", return_value=_response(json_body=answer)) as request:
            await _make(GradesReplyDraftComponent, business_id=BIZ, review_id=REV).draft_reply()
        assert _call(request)[2]["json"] == {}

    async def test_missing_draft_is_an_error(self) -> None:
        with patch("httpx.AsyncClient.request", return_value=_response(json_body={"data": {}})):
            result = await _make(GradesReplyDraftComponent, business_id=BIZ, review_id=REV).draft_reply()
        assert "not ready yet" in result.data["error"]

    async def test_long_instructions_make_no_request(self) -> None:
        with patch("httpx.AsyncClient.request") as request:
            result = await _make(
                GradesReplyDraftComponent, business_id=BIZ, review_id=REV, instructions="x" * 1001
            ).draft_reply()
        request.assert_not_called()
        assert "at most 1,000 characters" in result.data["error"]


@pytest.mark.unit
class TestReviewRequest:
    async def test_sends_one_email_request(self) -> None:
        answer = {"data": {"id": "rr_1", "status": "scheduled", "held_message": None}, "meta": {"existing": False}}
        with patch("httpx.AsyncClient.request", return_value=_response(201, json_body=answer)) as request:
            result = await _make(
                GradesReviewRequestComponent,
                business_id=BIZ,
                email=" anna@example.com ",
                customer_name="Anna",
                external_ref="job-42",
                delay_minutes=60,
            ).send_review_request()

        method, url, kwargs = _call(request)
        assert (method, url) == ("POST", f"{API_BASE_URL}/companies/{BIZ}/review-requests")
        assert kwargs["json"] == {
            "contact": {"email": "anna@example.com", "name": "Anna"},
            "channels": ["email"],
            "external_ref": "job-42",
            "delay_minutes": 60,
        }
        assert result.data["request_id"] == "rr_1"
        assert result.data["existing"] is False
        assert result.text == "Review request for anna@example.com: scheduled."

    async def test_existing_reference_sends_nothing_new(self) -> None:
        answer = {"data": {"id": "rr_1", "status": "sent"}, "meta": {"existing": True}}
        with patch("httpx.AsyncClient.request", return_value=_response(json_body=answer)) as request:
            result = await _make(
                GradesReviewRequestComponent, business_id=BIZ, email="anna@example.com"
            ).send_review_request()
        assert _call(request)[2]["json"] == {"contact": {"email": "anna@example.com"}, "channels": ["email"]}
        assert result.data["existing"] is True
        assert "already exists for anna@example.com (sent)" in result.text
        assert "nothing new was sent" in result.text

    @pytest.mark.parametrize(
        ("values", "message"),
        [
            ({"email": "not an email"}, "Enter the customer's email address"),
            ({"email": "@"}, "Enter the customer's email address"),
            ({"email": "anna@"}, "Enter the customer's email address"),
            ({"email": "@example.com"}, "Enter the customer's email address"),
            ({"email": ""}, "Enter the customer's email address"),
            ({"email": "a@b.example", "external_ref": "x" * 101}, "at most 100 characters"),
            ({"email": "a@b.example", "delay_minutes": 50000}, "Delay (minutes) must be a whole number"),
        ],
    )
    async def test_bad_input_makes_no_request(self, values, message: str) -> None:
        with patch("httpx.AsyncClient.request") as request:
            result = await _make(GradesReviewRequestComponent, business_id=BIZ, **values).send_review_request()
        request.assert_not_called()
        assert message in result.data["error"]


@pytest.mark.unit
class TestErrors:
    def _search(self):
        return _make(GradesReviewsSearchComponent, business_id=BIZ)

    async def _error(self, response=None, side_effect=None) -> str:
        with patch("httpx.AsyncClient.request", return_value=response, side_effect=side_effect):
            table = await self._search().search_reviews()
        return table.to_dict(orient="records")[0]["error"]

    async def test_rejected_key_and_refused_scope_have_clear_labels(self) -> None:
        assert "rejected the API key (401)" in await self._error(_response(401, json_body={"title": "Unauthenticated"}))
        assert "refused the request (403)" in await self._error(_response(403, json_body={}))

    async def test_rate_limit_says_when_to_retry(self) -> None:
        error = await self._error(
            _response(429, json_body={"detail": "Too many requests."}, headers={"Retry-After": "30"})
        )
        assert error == "Too many requests. Try again in 30 seconds. (Grades.com, error 429)"

    async def test_other_status_keeps_the_server_message(self) -> None:
        error = await self._error(_response(404, json_body={"title": "Not Found", "detail": "Business not found."}))
        assert error == "Business not found. (Grades.com, error 404)"
        assert await self._error(_response(500, text="<html>oops</html>")) == (
            "The request did not work. (Grades.com, error 500)"
        )

    async def test_key_is_redacted_from_error_text_even_when_cut_at_the_limit(self) -> None:
        error = await self._error(_response(422, json_body={"detail": "x" * 290 + API_KEY}))
        assert API_KEY[:10] not in error
        error = await self._error(_response(422, json_body={"detail": f"bad key {API_KEY}"}))
        assert API_KEY not in error
        assert "***" in error

    async def test_non_json_and_non_object_answers_are_errors(self) -> None:
        assert "could not read" in await self._error(_response(text="<html>ok</html>"))
        assert "could not read" in await self._error(_response(json_body=[1, 2]))

    async def test_timeout_and_connection_errors(self) -> None:
        error = await self._error(side_effect=httpx.ReadTimeout("slow"))
        assert error == "Grades.com did not answer within 60 seconds. Please try again."
        error = await self._error(side_effect=httpx.ConnectError(f"refused {API_KEY}"))
        assert error.startswith("Could not reach Grades.com: ConnectError")
        assert API_KEY not in error

    async def test_redirects_are_not_followed(self) -> None:
        # The client is built with follow_redirects=False; a 3xx answer is an error, never followed.
        error = await self._error(_response(302, text="", headers={"location": "https://elsewhere.example"}))
        assert error == "The request did not work. (Grades.com, error 302)"
