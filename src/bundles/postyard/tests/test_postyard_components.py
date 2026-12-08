"""Unit tests for the Postyard extension bundle (``lfx-postyard``).

The SDK gets an ``httpx.MockTransport``, so no network access is required.
"""

from __future__ import annotations

import asyncio
import json
from functools import partial

import httpx
import lfx_postyard
import pytest
from lfx_postyard import _client
from postyard import Postyard

KEY = "py_live_test"  # pragma: allowlist secret
MAILBOX = "11111111-1111-4111-8111-111111111111"
CONVERSATION = "22222222-2222-4222-8222-222222222222"
MESSAGE = "33333333-3333-4333-8333-333333333333"
DRAFT = "44444444-4444-4444-8444-444444444444"
MESSAGE_VIEW = {"id": MESSAGE, "subject": "Late order", "from": "ada@example.org", "cc": []}


class Api:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.answers: list[tuple[int, object]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, body = self.answers.pop(0)
        return httpx.Response(status, json=body, headers={"retry-after": "0"})


def _error(code: str) -> dict:
    return {"error": {"code": code, "message": "refused", "request_id": "req_1"}}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Api:
    api = Api()
    http = httpx.Client(transport=httpx.MockTransport(api))
    monkeypatch.setattr(_client, "Postyard", partial(Postyard, http_client=http))
    return api


def test_tool_names_are_specific_and_unique():
    """The method name is the agent's tool name, so it must not collide with other bundles."""
    names = []
    for class_name in lfx_postyard.__all__:
        component = getattr(lfx_postyard, class_name)(postyard_api_key=KEY)
        names += [tool.name for tool in asyncio.run(component.to_toolkit())]
    assert len(names) == len(set(names)) == len(lfx_postyard.__all__)
    assert all(name.startswith("postyard_") for name in names)


def test_missing_key_makes_no_request(api: Api):
    with pytest.raises(ValueError, match="API key is required"):
        lfx_postyard.PostyardListMailboxesComponent(postyard_api_key="").postyard_list_mailboxes()
    assert api.requests == []


def test_lists_and_reads(api: Api):
    api.answers = [(200, {"items": [{"id": CONVERSATION}], "next_cursor": "c2"})]
    listing = lfx_postyard.PostyardListConversationsComponent(
        postyard_api_key=KEY, mailbox_id=MAILBOX, unread_only=True, limit=500
    ).postyard_list_conversations()
    assert listing.data["next_cursor"] == "c2"
    params = api.requests[0].url.params
    assert params["limit"] == "100"
    assert params["unread_only"] == "true"
    assert "q" not in params

    api.answers = [
        (200, {"conversation": {"id": CONVERSATION}, "messages": [MESSAGE_VIEW]}),
        (200, {"message": MESSAGE_VIEW, "text": "Where is it?", "html": "<p>x</p>", "attachments": []}),
    ]
    read = lfx_postyard.PostyardReadConversationComponent(
        postyard_api_key=KEY, conversation_id=CONVERSATION
    ).postyard_read_conversation()
    assert read.data["messages"][0]["text"] == "Where is it?"
    assert "html" not in read.data["messages"][0]


def test_drafts_and_marks(api: Api):
    api.answers = [(201, {"id": DRAFT, "direction": "draft"}), (201, {"id": DRAFT, "direction": "draft"}), (204, None)]
    draft = lfx_postyard.PostyardCreateDraftComponent(
        postyard_api_key=KEY, mailbox_id=MAILBOX, to="a@example.org, b@example.org", subject="Hi", text="Hello"
    ).postyard_create_draft()
    assert draft.data["sent"] is False
    assert json.loads(api.requests[0].content)["to"] == ["a@example.org", "b@example.org"]
    lfx_postyard.PostyardCreateReplyDraftComponent(
        postyard_api_key=KEY, message_id=MESSAGE, text="Soon"
    ).postyard_create_reply_draft()
    assert api.requests[1].url.path == f"/v1/messages/{MESSAGE}/reply-drafts"
    done = lfx_postyard.PostyardMarkHandledComponent(postyard_api_key=KEY, message_id=MESSAGE).postyard_mark_handled()
    assert done.data["handled"] is True


def test_a_draft_key_cannot_send(api: Api):
    api.answers = [(403, _error("missing_scope"))]
    with pytest.raises(ValueError, match="leave the draft for a person"):
        lfx_postyard.PostyardSendDraftComponent(postyard_api_key=KEY, draft_id=DRAFT).postyard_send_draft()


def test_a_retried_send_keeps_its_key(api: Api):
    api.answers = [(503, _error("unavailable")), (200, {"id": "s1", "recipients": []})]
    sent = lfx_postyard.PostyardSendDraftComponent(postyard_api_key=KEY, draft_id=DRAFT).postyard_send_draft()
    assert sent.data["sent"] is True
    first, second = (request.headers["idempotency-key"] for request in api.requests)
    assert first == second


def test_an_unknown_send_names_its_key(api: Api):
    api.answers = [(502, _error("upstream_error"))]
    with pytest.raises(ValueError, match="may have happened") as error:
        lfx_postyard.PostyardSendDraftComponent(postyard_api_key=KEY, draft_id=DRAFT).postyard_send_draft()
    assert api.requests[0].headers["idempotency-key"] in str(error.value)
    assert KEY not in str(error.value)


def test_ids_cannot_change_the_path(api: Api):
    with pytest.raises(ValueError, match="must be an ID"):
        lfx_postyard.PostyardReadConversationComponent(
            postyard_api_key=KEY, conversation_id="../me"
        ).postyard_read_conversation()
    assert api.requests == []
