"""Unit tests for the Taplio components with mocked HTTP calls.

Requests are intercepted at ``httpx.AsyncClient.request``, so the tests exercise the
real paths, headers, query parameters, bodies and error handling of the client.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from lfx.custom.custom_component.component import Component
from lfx_bundles import taplio
from lfx_bundles.taplio.taplio_common import API_BASE_URL, LINKEDIN_ACTION_NOTICE, SOURCE

# Placeholder credential for the mocked API (not a real key).
API_KEY = "test-taplio-api-key-placeholder"  # pragma: allowlist secret

ALL_COMPONENTS = [getattr(taplio, name) for name in taplio.__all__]
LINKEDIN_ACTIONS = {"TaplioPublishPostComponent", "TaplioSchedulePostComponent", "TaplioSendCommentDraftComponent"}

DRAFT = {"id": "01a2-draft", "status": "draft", "content": "Hello LinkedIn", "media": []}
POST_URN = "urn:li:activity:7361375991576829952"


def _response(status_code: int = 200, *, json_body: Any = None, text: str | None = None) -> httpx.Response:
    request = httpx.Request("GET", API_BASE_URL)
    if text is not None:
        return httpx.Response(status_code, text=text, request=request)
    if json_body is None:
        return httpx.Response(status_code, request=request)
    return httpx.Response(status_code, json=json_body, request=request)


def _ok(data: Any) -> httpx.Response:
    return _response(json_body={"data": data, "meta": {"request_id": "req_test"}})


def _component(cls: type[Component], **values) -> Component:
    component = cls()
    component.set(**{"api_key": API_KEY, **values})
    return component


def _mock(*responses: httpx.Response | Exception) -> Any:
    return patch("httpx.AsyncClient.request", new_callable=AsyncMock, side_effect=list(responses))


def _call(request: AsyncMock, index: int = -1) -> tuple[str, str, dict[str, Any]]:
    call = request.call_args_list[index]
    method, url = call.args
    return method, url, call.kwargs


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_input_names_do_not_shadow_component_attributes(component_class: type[Component]) -> None:
    shadowed = [inp.name for inp in component_class.inputs if hasattr(Component, inp.name)]
    assert not shadowed, f"{component_class.__name__} inputs shadow Component attributes: {shadowed}"


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_metadata(component_class: type[Component]) -> None:
    component = component_class()
    assert component.icon == "Taplio"
    assert component.display_name.startswith("Taplio ")
    api_key = next(inp for inp in component_class.inputs if inp.name == "api_key")
    assert api_key.required is True
    assert len(component_class.outputs) == 1


@pytest.mark.unit
@pytest.mark.parametrize("component_class", ALL_COMPONENTS)
def test_only_linkedin_actions_carry_the_explicit_request_notice(component_class: type[Component]) -> None:
    has_notice = LINKEDIN_ACTION_NOTICE in component_class.description
    assert has_notice == (component_class.__name__ in LINKEDIN_ACTIONS)


@pytest.mark.unit
class TestClient:
    async def test_headers_and_envelope(self) -> None:
        with _mock(_ok([DRAFT])) as request:
            frame = await _component(taplio.TaplioListDraftsComponent).list_post_drafts()

        method, url, kwargs = _call(request)
        assert (method, url) == ("GET", f"{API_BASE_URL}/posts/drafts")
        assert kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
        assert kwargs["headers"]["X-Taplio-Source"] == SOURCE == "langflow"
        assert kwargs["params"] == {"limit": 10}
        assert list(frame["id"]) == ["01a2-draft"]
        assert list(frame["text"]) == ["Hello LinkedIn"]

    async def test_limit_is_clamped(self) -> None:
        with _mock(_ok([])) as request:
            await _component(taplio.TaplioListDraftsComponent, limit=500).list_post_drafts()

        assert _call(request)[2]["params"] == {"limit": 50}

    async def test_missing_key_makes_no_request(self) -> None:
        with _mock() as request:
            frame = await _component(taplio.TaplioListDraftsComponent, api_key="  ").list_post_drafts()

        request.assert_not_called()
        assert frame["error"].iloc[0].startswith("Enter a Taplio API key")

    async def test_auth_error_is_returned_and_key_is_redacted(self) -> None:
        body = {"error": {"code": "invalid_api_key", "message": f"Key {API_KEY} is invalid or revoked."}}
        with _mock(_response(401, json_body=body)):
            frame = await _component(taplio.TaplioListDraftsComponent).list_post_drafts()

        error = frame["error"].iloc[0]
        assert error.startswith("Taplio rejected the API key (401)")
        assert API_KEY not in error

    async def test_key_cut_at_the_detail_limit_is_still_redacted(self) -> None:
        body = {"error": {"message": "x" * 290 + API_KEY}}
        with _mock(_response(500, json_body=body)):
            frame = await _component(taplio.TaplioListDraftsComponent).list_post_drafts()

        assert API_KEY[:10] not in frame["error"].iloc[0]

    async def test_error_details_are_shown(self) -> None:
        body = {"error": {"code": "not_found", "message": "No draft exists.", "details": {"draft_id": "abc"}}}
        with _mock(_response(404, json_body=body)):
            result = await _component(taplio.TaplioDeleteDraftComponent, draft_id="abc").delete_post_draft()

        assert result.data["error"] == 'Taplio could not find this item (404): No draft exists. ({"draft_id": "abc"})'

    async def test_non_json_response_is_an_error(self) -> None:
        with _mock(_response(text="<html>bad gateway</html>")):
            frame = await _component(taplio.TaplioListFeedsComponent).list_curated_feeds()

        assert "not JSON" in frame["error"].iloc[0]

    async def test_answer_without_data_is_an_error(self) -> None:
        with _mock(_response(json_body={"meta": {}})):
            frame = await _component(taplio.TaplioListFeedsComponent).list_curated_feeds()

        assert "without a data list" in frame["error"].iloc[0]

    async def test_timeout_is_an_error(self) -> None:
        with _mock(httpx.ReadTimeout("slow")):
            result = await _component(taplio.TaplioPublishPostComponent, draft_id="d1", timeout=2.5).publish_post_now()

        assert result.data["error"] == "Taplio request timed out after 2.5 seconds."

    async def test_unreachable_api_is_an_error(self) -> None:
        with _mock(httpx.ConnectError("connection refused")):
            result = await _component(taplio.TaplioDeleteDraftComponent, draft_id="d1").delete_post_draft()

        assert result.data["error"].startswith("Could not reach the Taplio API: ConnectError")

    @pytest.mark.parametrize("draft_id", ["", "   ", "../comments", "a b"])
    async def test_invalid_ids_make_no_request(self, draft_id: str) -> None:
        with _mock() as request:
            result = await _component(taplio.TaplioPublishPostComponent, draft_id=draft_id).publish_post_now()

        request.assert_not_called()
        assert "draft ID" in result.data["error"]


@pytest.mark.unit
class TestPostDrafts:
    async def test_create_draft(self) -> None:
        with _mock(_response(201, json_body={"data": DRAFT})) as request:
            result = await _component(
                taplio.TaplioCreateDraftComponent, content="  Hello LinkedIn "
            ).create_post_draft()

        method, url, kwargs = _call(request)
        assert (method, url) == ("POST", f"{API_BASE_URL}/posts/drafts")
        assert kwargs["json"] == {"content": "Hello LinkedIn"}
        assert result.text == "Hello LinkedIn"
        assert result.data["id"] == "01a2-draft"

    async def test_create_draft_with_media_attaches_it(self) -> None:
        with_media = {**DRAFT, "media": [{"type": "image", "url": "https://cdn.example/x.png"}]}
        with _mock(_response(201, json_body={"data": DRAFT}), _ok(with_media)) as request:
            result = await _component(
                taplio.TaplioCreateDraftComponent, content="Hello", media_url="https://example.com/x.png"
            ).create_post_draft()

        method, url, kwargs = _call(request)
        assert (method, url) == ("POST", f"{API_BASE_URL}/posts/drafts/01a2-draft/upload-url")
        assert kwargs["json"] == {"url": "https://example.com/x.png"}
        assert result.data["media"][0]["type"] == "image"

    async def test_failed_media_names_the_created_draft(self) -> None:
        failure = _response(400, json_body={"error": {"message": "We cannot fetch content from this url"}})
        with _mock(_response(201, json_body={"data": DRAFT}), failure):
            result = await _component(
                taplio.TaplioCreateDraftComponent, content="Hello", media_url="https://example.com/x.png"
            ).create_post_draft()

        assert "The draft 01a2-draft was created" in result.data["error"]
        assert "cannot fetch content" in result.data["error"]
        # The created draft stays readable, so a flow can reuse or delete it instead of creating another.
        assert result.data["id"] == "01a2-draft"
        assert result.data["content"] == DRAFT["content"]

    @pytest.mark.parametrize(("content", "media_url"), [("", ""), ("Hello", "http://example.com/x.png")])
    async def test_create_draft_rejects_bad_input_without_a_request(self, content: str, media_url: str) -> None:
        with _mock() as request:
            result = await _component(
                taplio.TaplioCreateDraftComponent, content=content, media_url=media_url
            ).create_post_draft()

        request.assert_not_called()
        assert "error" in result.data

    async def test_update_draft(self) -> None:
        with _mock(_ok(DRAFT)) as request:
            await _component(taplio.TaplioUpdateDraftComponent, draft_id="d1", content="New text").update_post_draft()

        method, url, kwargs = _call(request)
        assert (method, url, kwargs["json"]) == ("PATCH", f"{API_BASE_URL}/posts/drafts/d1", {"content": "New text"})

    async def test_delete_draft(self) -> None:
        with _mock(_response(204)) as request:
            result = await _component(taplio.TaplioDeleteDraftComponent, draft_id="d1").delete_post_draft()

        assert _call(request)[:2] == ("DELETE", f"{API_BASE_URL}/posts/drafts/d1")
        assert (result.data["id"], result.data["deleted"]) == ("d1", True)


@pytest.mark.unit
class TestPosts:
    async def test_schedule_post(self) -> None:
        scheduled = {**DRAFT, "status": "scheduled", "scheduled_for": "2027-01-15T08:00:00.000Z"}
        with _mock(_ok(scheduled)) as request:
            result = await _component(
                taplio.TaplioSchedulePostComponent, draft_id="d1", scheduled_for="2027-01-15T09:00:00+01:00"
            ).schedule_post()

        method, url, kwargs = _call(request)
        assert (method, url) == ("POST", f"{API_BASE_URL}/posts/drafts/d1/schedule")
        assert kwargs["json"] == {"scheduled_for": "2027-01-15T09:00:00+01:00"}
        assert result.data["status"] == "scheduled"

    @pytest.mark.parametrize("value", ["", "tomorrow", "2027-01-15 09:00", "2027-01-15"])
    async def test_schedule_needs_a_time_zone(self, value: str) -> None:
        with _mock() as request:
            result = await _component(
                taplio.TaplioSchedulePostComponent, draft_id="d1", scheduled_for=value
            ).schedule_post()

        request.assert_not_called()
        assert "ISO 8601 with a time zone" in result.data["error"]

    async def test_unschedule_post(self) -> None:
        with _mock(_ok(DRAFT)) as request:
            await _component(taplio.TaplioUnschedulePostComponent, post_id="d1").unschedule_post()

        assert _call(request)[:2] == ("POST", f"{API_BASE_URL}/posts/drafts/d1/unschedule")

    async def test_publish_post_now(self) -> None:
        with _mock(_ok({**DRAFT, "status": "sending"})) as request:
            result = await _component(taplio.TaplioPublishPostComponent, draft_id="d1").publish_post_now()

        assert _call(request)[:2] == ("POST", f"{API_BASE_URL}/posts/drafts/d1/commit")
        assert result.data["status"] == "sending"

    async def test_list_posts_leaves_out_empty_filters(self) -> None:
        with _mock(_ok([]), _ok([])) as request:
            await _component(taplio.TaplioListPostsComponent).list_posts()
            await _component(
                taplio.TaplioListPostsComponent, post_status="sent", date_from="2026-11-01", limit=3
            ).list_posts()

        assert _call(request, 0)[2]["params"] == {"limit": 10}
        assert _call(request, 1)[2]["params"] == {"status": "sent", "from": "2026-11-01", "limit": 3}

    async def test_list_posts_rejects_an_unknown_status(self) -> None:
        with _mock() as request:
            frame = await _component(taplio.TaplioListPostsComponent, post_status="draft").list_posts()

        request.assert_not_called()
        assert "Choose a status" in frame["error"].iloc[0]


@pytest.mark.unit
class TestAnalyticsAndResearch:
    async def test_account_analytics_has_one_row_per_day(self) -> None:
        overview = {
            "from": "2026-11-01",
            "to": "2026-11-02",
            "series": [
                {"bucket": "2026-11-01", "metrics": {"impressions": 12, "followers": 36}},
                {"bucket": "2026-11-02", "metrics": {"impressions": 18, "followers": 37}},
            ],
        }
        with _mock(_ok(overview)) as request:
            frame = await _component(
                taplio.TaplioAccountAnalyticsComponent, date_from="2026-11-01T00:00:00Z", date_to="2026-11-02"
            ).get_account_analytics()

        assert _call(request)[2]["params"] == {"from": "2026-11-01", "to": "2026-11-02"}
        assert list(frame["date"]) == ["2026-11-01", "2026-11-02"]
        assert list(frame["impressions"]) == [12, 18]

    async def test_post_analytics_adds_an_end_date_to_a_start_date(self) -> None:
        with _mock(_ok([])) as request:
            await _component(taplio.TaplioPostAnalyticsComponent, date_from="2026-11-01").get_post_analytics()

        params = _call(request)[2]["params"]
        assert params["from"] == "2026-11-01"
        assert len(params["to"]) == len("2026-12-01")

    async def test_search_inspiration_leaves_out_zero_filters(self) -> None:
        with _mock(_ok([{"content": "A post", "url": "https://www.linkedin.com/feed/update/x"}])) as request:
            frame = await _component(
                taplio.TaplioSearchInspirationComponent, query=" hiring ", language="en", max_days_old=900
            ).search_inspiration()

        assert _call(request)[2]["params"] == {"query": "hiring", "lang": "en", "max_days_old": 365, "limit": 10}
        assert list(frame["text"]) == ["A post"]

    async def test_search_inspiration_needs_keywords(self) -> None:
        with _mock() as request:
            frame = await _component(taplio.TaplioSearchInspirationComponent, query=" ").search_inspiration()

        request.assert_not_called()
        assert frame["error"].iloc[0] == "Enter keywords to search for."


@pytest.mark.unit
class TestEngagement:
    async def test_find_posts_sends_the_feed_only_for_curated_feeds(self) -> None:
        with _mock(_ok([]), _ok([{"post_urn": POST_URN, "text": "Hi"}])) as request:
            await _component(taplio.TaplioFindPostsComponent, source="for_you", feed_id="f1").find_posts_to_comment()
            frame = await _component(
                taplio.TaplioFindPostsComponent, source="curated_feed", feed_id="f1"
            ).find_posts_to_comment()

        assert _call(request, 0)[2]["params"] == {"source": "for_you", "limit": 10}
        assert _call(request, 1)[2]["params"] == {"source": "curated_feed", "feed": "f1", "limit": 10}
        assert list(frame["text"]) == ["Hi"]

    async def test_curated_feed_needs_a_feed_id(self) -> None:
        with _mock() as request:
            frame = await _component(taplio.TaplioFindPostsComponent, source="curated_feed").find_posts_to_comment()

        request.assert_not_called()
        assert "curated feed ID" in frame["error"].iloc[0]

    async def test_list_curated_feeds(self) -> None:
        with _mock(_ok([{"id": "f1", "name": "SaaS founders"}])):
            frame = await _component(taplio.TaplioListFeedsComponent).list_curated_feeds()

        assert list(frame["text"]) == ["SaaS founders"]

    async def test_find_comments_joins_the_posts(self) -> None:
        with _mock(_ok([])) as request:
            await _component(
                taplio.TaplioFindCommentsComponent, post_ids=f" {POST_URN} , https://lnkd.in/abc ,"
            ).find_comments_to_reply()

        assert _call(request)[2]["params"] == {"post_ids": f"{POST_URN},https://lnkd.in/abc", "limit": 10}

    @pytest.mark.parametrize("post_ids", ["", ",".join(f"urn:li:activity:{n}" for n in range(11))])
    async def test_find_comments_needs_one_to_ten_posts(self, post_ids: str) -> None:
        with _mock() as request:
            frame = await _component(taplio.TaplioFindCommentsComponent, post_ids=post_ids).find_comments_to_reply()

        request.assert_not_called()
        assert "error" in frame.columns


@pytest.mark.unit
class TestCommentDrafts:
    async def test_create_comment_draft_and_reply(self) -> None:
        draft = {"id": "c1", "status": "draft", "content": "Great point", "post_urn": POST_URN}
        with _mock(_ok(draft), _ok(draft)) as request:
            result = await _component(
                taplio.TaplioCreateCommentDraftComponent, post_urn=POST_URN, content="Great point"
            ).create_comment_draft()
            await _component(
                taplio.TaplioCreateCommentDraftComponent,
                post_urn=POST_URN,
                content="Great point",
                reply_to="urn:li:comment:(activity:1,2)",
            ).create_comment_draft()

        assert _call(request, 0)[:2] == ("POST", f"{API_BASE_URL}/comments/drafts")
        assert _call(request, 0)[2]["json"] == {"post_urn": POST_URN, "content": "Great point"}
        assert _call(request, 1)[2]["json"]["comment_id"] == "urn:li:comment:(activity:1,2)"
        assert result.text == "Great point"

    async def test_create_comment_draft_needs_a_post_urn(self) -> None:
        with _mock() as request:
            result = await _component(
                taplio.TaplioCreateCommentDraftComponent, post_urn="https://www.linkedin.com/x", content="Hi"
            ).create_comment_draft()

        request.assert_not_called()
        assert "LinkedIn post URN" in result.data["error"]

    async def test_list_comment_drafts(self) -> None:
        with _mock(_ok([]), _ok([])) as request:
            await _component(taplio.TaplioListCommentDraftsComponent).list_comment_drafts()
            await _component(taplio.TaplioListCommentDraftsComponent, draft_status="pending").list_comment_drafts()

        assert _call(request, 0)[2]["params"] == {"limit": 10}
        assert _call(request, 1)[2]["params"] == {"status": "pending", "limit": 10}

    async def test_send_comment_draft(self) -> None:
        with _mock(_ok({"id": "c1", "status": "pending"})) as request:
            result = await _component(
                taplio.TaplioSendCommentDraftComponent, comment_draft_id="c1"
            ).send_comment_draft()

        assert _call(request)[:2] == ("POST", f"{API_BASE_URL}/comments/drafts/c1/commit")
        assert result.data["status"] == "pending"

    async def test_delete_comment_draft(self) -> None:
        with _mock(_response(204)) as request:
            result = await _component(
                taplio.TaplioDeleteCommentDraftComponent, comment_draft_id="c1"
            ).delete_comment_draft()

        assert _call(request)[:2] == ("DELETE", f"{API_BASE_URL}/comments/drafts/c1")
        assert (result.data["id"], result.data["deleted"]) == ("c1", True)
