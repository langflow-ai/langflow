"""Unit tests for the SupaBird components with mocked HTTP calls.

Requests are intercepted at ``httpx.AsyncClient.request``, so the tests exercise the real
paths, headers, bodies, query parameters, job polling and error handling of the client.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import SecretStrInput
from lfx_bundles.supabird import supabird_common
from lfx_bundles.supabird.supabird_common import API_BASE_URL, SupaBirdAPIError, supabird_request
from lfx_bundles.supabird.supabird_generate_ideas import SupaBirdGenerateIdeasComponent
from lfx_bundles.supabird.supabird_list_posts import SupaBirdListPostsComponent
from lfx_bundles.supabird.supabird_schedule_post import (
    MODE_DRAFT,
    MODE_NEXT_SLOT,
    SupaBirdSchedulePostComponent,
)

_REAL_SLEEP = asyncio.sleep  # captured before the autouse fixture replaces it

# Placeholder credential for the mocked API (not a real key).
API_KEY = "sb_live_test_placeholder_key"  # pragma: allowlist secret

ALL_COMPONENTS = [SupaBirdSchedulePostComponent, SupaBirdGenerateIdeasComponent, SupaBirdListPostsComponent]

SCHEDULED = {
    "id": "674b2e9f1c8d4a0b9e3f6a12",
    "social_set": {"id": "6741c0a2e4b0f19a3c5d7e21", "name": "Personal brand"},
    "status": "scheduled",
    "scheduled_at": "2030-11-30T09:30:00.000Z",
}
DRAFT = {"id": "674b31c27e5f2a0d8c1b9e44", "content": "A draft", "status": "unscheduled", "schedulable": True}
IDEAS_JOB = {
    "id": "1764494400123_k3f9q2x",
    "status": "completed",
    "type": "ideas",
    "posts_so_far": 2,
    "posts": [{"id": "i1", "content": "First idea"}, {"id": "i2", "content": "Second idea"}],
}
PAGE = {
    "data": [
        {"id": "p1", "text": "First post", "status": "scheduled"},
        {"id": "p2", "text": "Second post", "status": "scheduled"},
    ],
    "has_more": True,
    "next_cursor": "cursor-2",
}


def _response(status_code: int = 200, body: Any = None, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(
        status_code,
        json=body if body is not None else {},
        headers=headers,
        request=httpx.Request("GET", API_BASE_URL),
    )


def _error(status_code: int, code: str, message: str, headers: dict[str, str] | None = None) -> httpx.Response:
    return _response(status_code, {"error": code, "message": message}, headers)


def _future(days: int = 400) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _schedule(**values) -> SupaBirdSchedulePostComponent:
    component = SupaBirdSchedulePostComponent()
    component.set(**{"api_key": API_KEY, "text": "Hello from Langflow", "scheduled_at": _future(), **values})
    return component


def _ideas(**values) -> SupaBirdGenerateIdeasComponent:
    component = SupaBirdGenerateIdeasComponent()
    component.set(**{"api_key": API_KEY, **values})
    return component


def _posts(**values) -> SupaBirdListPostsComponent:
    component = SupaBirdListPostsComponent()
    component.set(**{"api_key": API_KEY, **values})
    return component


@pytest.fixture(autouse=True)
def no_sleep():
    """Never really wait between polls or retries."""
    with patch.object(supabird_common.asyncio, "sleep", new=AsyncMock()) as sleep:
        yield sleep


def _mock_http(*responses: httpx.Response):
    return patch.object(httpx.AsyncClient, "request", new=AsyncMock(side_effect=list(responses)))


class TestMetadata:
    @pytest.mark.parametrize("component_class", ALL_COMPONENTS)
    def test_is_a_component_with_the_supabird_icon(self, component_class):
        assert issubclass(component_class, Component)
        assert component_class.icon == "SupaBird"
        assert component_class.display_name.startswith("SupaBird ")
        assert component_class.documentation.startswith("https://")

    @pytest.mark.parametrize("component_class", ALL_COMPONENTS)
    def test_api_key_is_a_required_secret(self, component_class):
        key_input = next(item for item in component_class.inputs if item.name == "api_key")
        assert isinstance(key_input, SecretStrInput)
        assert key_input.required is True

    def test_lazy_package_exports_every_component(self):
        import lfx_bundles.supabird as bundle

        assert set(bundle.__all__) == {component.__name__ for component in ALL_COMPONENTS}
        for name in bundle.__all__:
            assert getattr(bundle, name).__name__ == name
        with pytest.raises(AttributeError):
            bundle.DoesNotExist  # noqa: B018


class TestSchedulePost:
    async def test_schedules_at_a_time_with_bearer_key(self):
        when = _future()
        with _mock_http(_response(201, SCHEDULED)) as http:
            result = await _schedule(
                scheduled_at=when, social_set="Personal brand", networks="x, linkedin"
            ).schedule_post()
        method, url = http.call_args.args
        assert (method, url) == ("POST", f"{API_BASE_URL}/v1/posts")
        assert http.call_args.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
        assert http.call_args.kwargs["json"] == {
            "text": "Hello from Langflow",
            "networks": ["x", "linkedin"],
            "social_set": "Personal brand",
            "scheduled_at": when,
        }
        assert "post_now" not in http.call_args.kwargs["json"]
        assert result.data["id"] == SCHEDULED["id"]
        assert "Scheduled post" in result.text

    async def test_next_slot_sends_no_time(self):
        with _mock_http(_response(201, SCHEDULED)) as http:
            await _schedule(mode=MODE_NEXT_SLOT, scheduled_at="").schedule_post()
        body = http.call_args.kwargs["json"]
        assert body["next_slot"] is True
        assert "scheduled_at" not in body

    async def test_draft_uses_the_drafts_endpoint_without_a_time(self):
        with _mock_http(_response(201, DRAFT)) as http:
            result = await _schedule(mode=MODE_DRAFT, scheduled_at="").schedule_post()
        assert http.call_args.args == ("POST", f"{API_BASE_URL}/v1/drafts")
        assert http.call_args.kwargs["json"] == {"text": "Hello from Langflow"}
        assert result.text == f"Saved draft {DRAFT['id']}"

    @pytest.mark.parametrize(
        ("values", "message"),
        [
            ({"scheduled_at": ""}, "Enter a time"),
            ({"scheduled_at": "tomorrow"}, "ISO 8601"),
            ({"scheduled_at": "2020-01-01T00:00:00Z"}, "in the future"),
            ({"text": "  "}, "Enter the post text"),
            ({"networks": "myspace"}, "Unknown network myspace"),
            ({"networks": "tiktok"}, "Unknown network tiktok"),
        ],
    )
    async def test_invalid_input_never_reaches_the_api(self, values, message):
        with _mock_http() as http:
            result = await _schedule(**values).schedule_post()
        http.assert_not_called()
        assert message in result.data["error"]

    async def test_never_offers_post_now(self):
        names = {item.name for item in SupaBirdSchedulePostComponent.inputs}
        assert not any("now" in name for name in names)

    async def test_plan_required_says_pro_or_trial_needed(self):
        body = "The SupaBird API needs a Pro or trial account."
        with _mock_http(_error(402, "plan_required", body)):
            result = await _schedule().schedule_post()
        assert result.data["error"].startswith("SupaBird Pro or trial needed (402)")
        assert body in result.data["error"]

    async def test_credits_exhausted_is_told_apart_from_plan_required(self):
        with _mock_http(_error(402, "credits_exhausted", "No credits left.")):
            result = await _schedule().schedule_post()
        assert result.data["error"].startswith("SupaBird credits are used up (402)")

    async def test_social_set_required_message_is_passed_on(self):
        with _mock_http(_error(409, "social_set_required", "Pass social_set to say which to post as.")):
            result = await _schedule().schedule_post()
        assert "SupaBird API error (409)" in result.data["error"]
        assert "Pass social_set" in result.data["error"]

    async def test_a_202_is_polled_until_the_job_finishes(self):
        job = {"job_id": "1764494400123_k3f9q2x", "status": "running"}
        done = {"id": job["job_id"], "status": "completed", "type": "post", "result": SCHEDULED}
        with _mock_http(
            _response(202, job), _response(200, {**done, "status": "running"}), _response(200, done)
        ) as http:
            result = await _schedule().schedule_post()
        assert http.call_count == 3
        assert http.call_args.args == ("GET", f"{API_BASE_URL}/v1/jobs/{job['job_id']}")
        assert result.data["id"] == SCHEDULED["id"]
        assert result.data["status"] == "scheduled"
        assert result.text == f"Scheduled post {SCHEDULED['id']} for {SCHEDULED['scheduled_at']}"


class TestGenerateIdeas:
    async def test_starts_a_job_and_returns_the_ideas_when_it_finishes(self):
        job = {"job_id": "1764494400123_k3f9q2x", "status": "running"}
        with _mock_http(_response(202, job), _response(200, IDEAS_JOB)) as http:
            frame = await _ideas(
                writing_style="creators",
                idea_source="creator",
                creators="@alice, bob",
                number_of_posts=8,
                instructions="Short and punchy",
                social_set="Studio",
            ).generate_ideas()
        first, second = http.call_args_list
        assert first.args == ("POST", f"{API_BASE_URL}/v1/ideas")
        assert first.kwargs["json"] == {
            "writing_style": "creators",
            "idea_source": "creator",
            "number_of_posts": 8,
            "creators": ["alice", "bob"],
            "instructions": "Short and punchy",
            "social_set": "Studio",
        }
        assert second.args == ("GET", f"{API_BASE_URL}/v1/jobs/{job['job_id']}")
        assert list(frame["text"]) == ["First idea", "Second idea"]

    async def test_a_failed_job_is_reported(self):
        job = {"job_id": "1764494400123_k3f9q2x", "status": "running"}
        failed = {"id": job["job_id"], "status": "failed", "error": "Not enough posts to learn your style."}
        with _mock_http(_response(202, job), _response(200, failed)):
            frame = await _ideas().generate_ideas()
        assert "failed: Not enough posts" in frame["text"][0]

    async def test_a_job_that_never_finishes_times_out(self):
        job = {"job_id": "1764494400123_k3f9q2x", "status": "running"}
        running = _response(200, {"id": job["job_id"], "status": "running"})
        with (
            _mock_http(_response(202, job), *[running] * 50),
            patch.object(supabird_common, "JOB_WAIT_SECONDS", 0.05),
            patch.object(supabird_common.asyncio, "sleep", new=lambda _s: _REAL_SLEEP(0.02)),
        ):
            frame = await _ideas().generate_ideas()
        assert "still working on this request" in frame["text"][0]

    @pytest.mark.parametrize(
        ("values", "message"),
        [
            ({"number_of_posts": 0}, "from 5 to 20"),
            ({"number_of_posts": 4}, "from 5 to 20"),
            ({"number_of_posts": 21}, "from 5 to 20"),
            ({"writing_style": "weird"}, "Writing Style"),
            ({"idea_source": "weird"}, "Idea Source"),
            ({"creators": ",".join(f"c{i}" for i in range(11))}, "at most 10"),
        ],
    )
    async def test_invalid_input_never_reaches_the_api(self, values, message):
        with _mock_http() as http:
            frame = await _ideas(**values).generate_ideas()
        http.assert_not_called()
        assert message in frame["text"][0]

    async def test_unprocessable_request_message_is_passed_on(self):
        message = 'You don\'t have enough posts yet. Use the "creators" writing style.'
        with _mock_http(_error(422, "request_failed", message)):
            frame = await _ideas().generate_ideas()
        assert "SupaBird API error (422)" in frame["text"][0]
        assert "creators" in frame["text"][0]


class TestListPosts:
    @pytest.mark.parametrize(
        ("kind", "path", "limit"),
        [
            ("scheduled", "/v1/posts/scheduled", 100),
            ("published", "/v1/posts/published", 25),
            ("drafts", "/v1/drafts", 50),
        ],
    )
    async def test_lists_each_kind_from_its_endpoint(self, kind, path, limit):
        with _mock_http(_response(200, PAGE)) as http:
            frame = await _posts(kind=kind, limit=limit).get_posts()
        assert http.call_args.args == ("GET", f"{API_BASE_URL}{path}")
        assert http.call_args.kwargs["params"] == {"limit": limit}
        assert list(frame["text"]) == ["First post", "Second post"]

    async def test_drafts_use_content_as_text(self):
        page = {"data": [{"id": "d1", "content": "A draft"}], "has_more": False, "next_cursor": None}
        with _mock_http(_response(200, page)):
            frame = await _posts(kind="drafts").get_posts()
        assert list(frame["text"]) == ["A draft"]

    async def test_filters_and_cursor_become_query_parameters(self):
        with _mock_http(_response(200, PAGE)) as http:
            await _posts(social_set="Studio", cursor="cursor-1", limit=5).get_posts()
        assert http.call_args.kwargs["params"] == {"social_set": "Studio", "limit": 5, "cursor": "cursor-1"}

    async def test_page_info_has_the_next_cursor_and_shares_one_request(self):
        component = _posts()
        with _mock_http(_response(200, PAGE)) as http:
            await component.get_posts()
            info = await component.get_page_info()
        assert http.call_count == 1
        assert info.data == {"cursor": "cursor-2", "has_more": True}

    async def test_a_new_run_reads_the_account_again(self):
        component = _posts()
        with _mock_http(_response(200, PAGE), _response(200, PAGE)) as http:
            await component.get_posts()
            component._pre_run_setup()
            await component.get_posts()
        assert http.call_count == 2

    @pytest.mark.parametrize(
        ("kind", "limit"), [("drafts", 51), ("published", 26), ("scheduled", 101), ("scheduled", 0)]
    )
    async def test_limit_out_of_range_never_reaches_the_api(self, kind, limit):
        with _mock_http() as http:
            frame = await _posts(kind=kind, limit=limit).get_posts()
        http.assert_not_called()
        assert "Limit must be from 1 to" in frame["text"][0]

    async def test_error_is_shown_on_both_outputs(self):
        component = _posts()
        with _mock_http(_error(402, "plan_required", "Start a trial."), _response(200, PAGE)) as http:
            frame = await component.get_posts()
            info = await component.get_page_info()
        assert http.call_count == 1
        assert frame["text"][0].startswith("SupaBird Pro or trial needed (402)")
        assert info.data["error"].startswith("SupaBird Pro or trial needed (402)")

    async def test_answer_without_a_data_list_is_an_error(self):
        with _mock_http(_response(200, {"unexpected": True})):
            frame = await _posts().get_posts()
        assert "without a data list" in frame["text"][0]


class TestClient:
    async def test_rate_limit_with_a_short_retry_after_is_retried_once(self, no_sleep):
        with _mock_http(
            _error(429, "rate_limited", "Try again in 3s.", {"Retry-After": "3"}), _response(200, {"ok": 1})
        ) as http:
            data = await supabird_request("GET", "/v1/me", api_key=API_KEY)
        assert data == {"ok": 1}
        assert http.call_count == 2
        no_sleep.assert_awaited_with(3.0)

    async def test_rate_limit_with_a_long_retry_after_is_reported_with_the_wait(self):
        with (
            _mock_http(_error(429, "rate_limited", "Try again in 42s.", {"Retry-After": "42"})) as http,
            pytest.raises(SupaBirdAPIError) as excinfo,
        ):
            await supabird_request("GET", "/v1/me", api_key=API_KEY)
        assert http.call_count == 1
        assert "rate limit exceeded (429), retry after 42 seconds" in str(excinfo.value)

    async def test_second_rate_limit_is_reported_not_retried_forever(self):
        limited = _error(429, "rate_limited", "Slow down.", {"Retry-After": "1"})
        with _mock_http(limited, limited) as http, pytest.raises(SupaBirdAPIError, match="rate limit exceeded"):
            await supabird_request("GET", "/v1/me", api_key=API_KEY)
        assert http.call_count == 2

    async def test_invalid_key_message(self):
        with (
            _mock_http(_error(401, "invalid_api_key", "This API key is not valid.")),
            pytest.raises(SupaBirdAPIError, match=r"rejected the API key \(401\): This API key is not valid"),
        ):
            await supabird_request("GET", "/v1/me", api_key=API_KEY)

    async def test_missing_key_is_reported_without_a_request(self):
        with _mock_http() as http, pytest.raises(SupaBirdAPIError, match="Enter a SupaBird API key"):
            await supabird_request("GET", "/v1/me", api_key="  ")
        http.assert_not_called()

    async def test_secret_str_key_is_unwrapped(self):
        from pydantic import SecretStr

        with _mock_http(_response(200, {"ok": 1})) as http:
            await supabird_request("GET", "/v1/me", api_key=SecretStr(API_KEY))
        assert http.call_args.kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"

    async def test_key_is_never_echoed_in_errors(self):
        leaky = _error(500, "server_error", f"boom {API_KEY} boom")
        with _mock_http(leaky), pytest.raises(SupaBirdAPIError) as excinfo:
            await supabird_request("GET", "/v1/me", api_key=API_KEY)
        assert API_KEY not in str(excinfo.value)
        assert "***" in str(excinfo.value)

    async def test_transport_errors_are_reported_without_the_key(self):
        error = httpx.ConnectError(f"cannot connect for {API_KEY}")
        with (
            patch.object(httpx.AsyncClient, "request", new=AsyncMock(side_effect=error)),
            pytest.raises(SupaBirdAPIError) as excinfo,
        ):
            await supabird_request("GET", "/v1/me", api_key=API_KEY)
        assert "Could not reach the SupaBird API" in str(excinfo.value)
        assert API_KEY not in str(excinfo.value)

    async def test_timeout_is_reported(self):
        with (
            patch.object(httpx.AsyncClient, "request", new=AsyncMock(side_effect=httpx.ReadTimeout("slow"))),
            pytest.raises(SupaBirdAPIError, match="timed out after 5 seconds"),
        ):
            await supabird_request("GET", "/v1/me", api_key=API_KEY, timeout=5)

    async def test_non_json_answer_is_an_error(self):
        html = httpx.Response(200, text="<html>", request=httpx.Request("GET", API_BASE_URL))
        with _mock_http(html), pytest.raises(SupaBirdAPIError, match="not JSON"):
            await supabird_request("GET", "/v1/me", api_key=API_KEY)

    async def test_202_without_a_usable_job_id_is_an_error(self):
        with (
            _mock_http(_response(202, {"job_id": "../../etc"})),
            pytest.raises(SupaBirdAPIError, match="without a usable job id"),
        ):
            await supabird_request("POST", "/v1/ideas", api_key=API_KEY, json_body={})

    async def test_wait_for_job_false_returns_the_202_answer(self):
        job = {"job_id": "abc_123", "status": "running"}
        with _mock_http(_response(202, job)) as http:
            data = await supabird_request("POST", "/v1/ideas", api_key=API_KEY, wait_for_job=False)
        assert data == job
        assert http.call_count == 1
