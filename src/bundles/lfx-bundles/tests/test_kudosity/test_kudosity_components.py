"""Unit tests for the Kudosity bundle (``lfx-bundles[kudosity]``).

The components call the Kudosity V2 REST API with ``httpx``; the tests patch
``httpx.post`` / ``httpx.get`` at each component module to return real
``httpx.Response`` objects, so no network access is required.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import httpx
import pytest
from lfx_bundles.kudosity import KudosityGetSMSComponent, KudositySendRCSComponent, KudositySendSMSComponent

SMS_POST_TARGET = "lfx_bundles.kudosity.kudosity_send_sms.httpx.post"
RCS_POST_TARGET = "lfx_bundles.kudosity.kudosity_send_rcs.httpx.post"
SMS_GET_TARGET = "lfx_bundles.kudosity.kudosity_get_sms.httpx.get"
SMS_URL = "https://api.transmitmessage.com/v2/sms"
RCS_URL = "https://api.transmitmessage.com/v2/rcs/messages"
API_KEY = "test-key"  # pragma: allowlist secret

SEND_RESPONSE = {"id": "a1b2c3", "recipient": "61400000000", "sender": "61400000001", "status": "QUEUED"}
RCS_SEND_RESPONSE = {
    "data": {"id": "6fdae71c", "sender": "AGENT_ID", "recipient": "61400000000", "content_type": "text"}
}


def _response(status_code: int = 200, method: str = "POST", url: str = SMS_URL, **kwargs) -> httpx.Response:
    return httpx.Response(status_code, request=httpx.Request(method, url), **kwargs)


def _mock(payload: object, method: str = "POST", url: str = SMS_URL) -> MagicMock:
    return MagicMock(return_value=_response(json=payload, method=method, url=url))


@pytest.fixture
def send_sms() -> KudositySendSMSComponent:
    c = KudositySendSMSComponent()
    c.api_key = API_KEY
    c.sender = "61400000001"
    c.recipient = " 61400000000 "
    c.message = "Hello from Langflow"
    c.message_ref = ""
    c.track_links = False
    return c


@pytest.fixture
def send_rcs() -> KudositySendRCSComponent:
    c = KudositySendRCSComponent()
    c.api_key = API_KEY
    c.rcs_agent_id = "agent_123"
    c.fallback_sender = "61400000001"
    c.recipient = "+61400000000"
    c.message = "Your order has shipped."
    c.fallback_message = ""
    c.message_ref = ""
    return c


@pytest.fixture
def get_sms() -> KudosityGetSMSComponent:
    c = KudosityGetSMSComponent()
    c.api_key = API_KEY
    c.message_id = "a1b2c3"
    return c


def test_component_class_names_are_stable():
    """Class names must stay stable for saved flows."""
    assert KudositySendSMSComponent.__name__ == "KudositySendSMSComponent"
    assert KudositySendRCSComponent.__name__ == "KudositySendRCSComponent"
    assert KudosityGetSMSComponent.__name__ == "KudosityGetSMSComponent"


# --- Send SMS ---------------------------------------------------------------


def test_send_sms_posts_key_header_and_body(send_sms):
    """POST /v2/sms with the key in x-api-key (no Bearer) and a trimmed recipient."""
    mock_post = _mock(SEND_RESPONSE)
    with patch(SMS_POST_TARGET, mock_post):
        result = send_sms.kudosity_send_sms()
    assert mock_post.call_args.args[0] == SMS_URL
    headers = mock_post.call_args.kwargs["headers"]
    assert headers["x-api-key"] == API_KEY
    assert "Authorization" not in headers
    assert headers["User-Agent"].startswith("langflow-kudosity/")
    assert mock_post.call_args.kwargs["json"] == {
        "recipient": "61400000000",
        "sender": "61400000001",
        "message": "Hello from Langflow",
    }
    assert result.data["id"] == "a1b2c3"
    assert "a1b2c3" in result.text


def test_send_sms_includes_optional_fields_only_when_set(send_sms):
    send_sms.message_ref = " order-42 "
    send_sms.track_links = True
    mock_post = _mock(SEND_RESPONSE)
    with patch(SMS_POST_TARGET, mock_post):
        send_sms.kudosity_send_sms()
    body = mock_post.call_args.kwargs["json"]
    assert body["message_ref"] == "order-42"
    assert body["track_links"] is True


def test_send_sms_missing_key_makes_no_request(send_sms):
    send_sms.api_key = ""
    mock_post = _mock(SEND_RESPONSE)
    with patch(SMS_POST_TARGET, mock_post):
        result = send_sms.kudosity_send_sms()
    mock_post.assert_not_called()
    assert "Kudosity API key is required" in result.data["error"]


def test_send_sms_surfaces_invalid_key_message(send_sms):
    """Kudosity can answer a bad key with 401 {"status": "Invalid api key"} (GET requests do)."""
    mock_post = MagicMock(return_value=_response(401, json={"status": "Invalid api key"}))
    with patch(SMS_POST_TARGET, mock_post):
        result = send_sms.kudosity_send_sms()
    assert result.data["error"] == "Kudosity API error 401: Invalid api key"


def test_send_sms_bad_key_with_empty_body_uses_reason_phrase(send_sms):
    """A POST with a bad key gets a 401 with an empty body; fall back to the HTTP reason."""
    mock_post = MagicMock(return_value=_response(401, content=b""))
    with patch(SMS_POST_TARGET, mock_post):
        result = send_sms.kudosity_send_sms()
    assert result.data["error"] == "Kudosity API error 401: Unauthorized"


def test_send_sms_surfaces_validation_message(send_sms):
    body = {"message": "sender is not assigned to this account"}
    mock_post = MagicMock(return_value=_response(422, json=body))
    with patch(SMS_POST_TARGET, mock_post):
        result = send_sms.kudosity_send_sms()
    assert result.data["error"] == "Kudosity API error 422: sender is not assigned to this account"


def test_send_sms_error_without_json_body_uses_reason_phrase(send_sms):
    mock_post = MagicMock(return_value=_response(502, text="upstream down"))
    with patch(SMS_POST_TARGET, mock_post):
        result = send_sms.kudosity_send_sms()
    assert result.data["error"] == "Kudosity API error 502: Bad Gateway"


def test_send_sms_wraps_transport_error(send_sms):
    mock_post = MagicMock(side_effect=httpx.ConnectError("boom"))
    with patch(SMS_POST_TARGET, mock_post):
        result = send_sms.kudosity_send_sms()
    assert "boom" in result.data["error"]


def test_send_sms_rejects_non_object_payload(send_sms):
    mock_post = _mock(["unexpected"])
    with patch(SMS_POST_TARGET, mock_post):
        result = send_sms.kudosity_send_sms()
    assert "unexpected response" in result.data["error"]


# --- Send RCS ---------------------------------------------------------------


def test_send_rcs_builds_text_body_with_sms_fallback(send_rcs):
    mock_post = _mock(RCS_SEND_RESPONSE, url=RCS_URL)
    with patch(RCS_POST_TARGET, mock_post):
        result = send_rcs.kudosity_send_rcs()
    assert mock_post.call_args.args[0] == RCS_URL
    assert mock_post.call_args.kwargs["headers"]["x-api-key"] == API_KEY
    assert mock_post.call_args.kwargs["json"] == {
        "sender": "agent_123",
        "recipient": "+61400000000",
        "content_type": "text",
        "content": {"text": {"message": "Your order has shipped."}},
        "sms_fallback": {"sender": "61400000001", "message": "Your order has shipped."},
    }
    assert result.data["data"]["id"] == "6fdae71c"


def test_send_rcs_uses_custom_fallback_text_and_ref(send_rcs):
    send_rcs.fallback_message = "Shipped! Track at example.com"
    send_rcs.message_ref = "order-42"
    mock_post = _mock(RCS_SEND_RESPONSE, url=RCS_URL)
    with patch(RCS_POST_TARGET, mock_post):
        send_rcs.kudosity_send_rcs()
    body = mock_post.call_args.kwargs["json"]
    assert body["sms_fallback"]["message"] == "Shipped! Track at example.com"
    assert body["message_ref"] == "order-42"


def test_send_rcs_requires_fallback_sender(send_rcs):
    send_rcs.fallback_sender = "  "
    mock_post = _mock(RCS_SEND_RESPONSE, url=RCS_URL)
    with patch(RCS_POST_TARGET, mock_post):
        result = send_rcs.kudosity_send_rcs()
    mock_post.assert_not_called()
    assert "SMS Fallback Sender is required" in result.data["error"]


def test_send_rcs_missing_key_makes_no_request(send_rcs):
    send_rcs.api_key = ""
    mock_post = _mock(RCS_SEND_RESPONSE, url=RCS_URL)
    with patch(RCS_POST_TARGET, mock_post):
        result = send_rcs.kudosity_send_rcs()
    mock_post.assert_not_called()
    assert "Kudosity API key is required" in result.data["error"]


# --- Get SMS ----------------------------------------------------------------


def test_get_sms_fetches_by_id(get_sms):
    payload = {"id": "a1b2c3", "status": "DELIVERED", "recipient": "61400000000"}
    mock_get = _mock(payload, method="GET", url=f"{SMS_URL}/a1b2c3")
    with patch(SMS_GET_TARGET, mock_get):
        result = get_sms.kudosity_get_sms()
    assert mock_get.call_args.args[0] == f"{SMS_URL}/a1b2c3"
    assert mock_get.call_args.kwargs["headers"]["x-api-key"] == API_KEY
    assert result.data["status"] == "DELIVERED"
    assert result.text == "Message a1b2c3: DELIVERED"


def test_get_sms_escapes_message_id(get_sms):
    get_sms.message_id = "../webhook"
    mock_get = _mock({"id": "x"}, method="GET")
    with patch(SMS_GET_TARGET, mock_get):
        get_sms.kudosity_get_sms()
    assert mock_get.call_args.args[0] == f"{SMS_URL}/..%2Fwebhook"


def test_get_sms_requires_message_id(get_sms):
    get_sms.message_id = ""
    mock_get = _mock({}, method="GET")
    with patch(SMS_GET_TARGET, mock_get):
        result = get_sms.kudosity_get_sms()
    mock_get.assert_not_called()
    assert result.data["error"] == "Message ID is required."


def test_get_sms_surfaces_not_found(get_sms):
    mock_get = MagicMock(return_value=_response(404, method="GET", json={"message": "Message not found"}))
    with patch(SMS_GET_TARGET, mock_get):
        result = get_sms.kudosity_get_sms()
    assert result.data["error"] == "Kudosity API error 404: Message not found"


# --- Tool mode --------------------------------------------------------------


def test_tool_mode_exposes_kudosity_specific_tool_names():
    """Agent-facing tool names must not collide with other SMS components."""
    names = []
    for cls in (KudositySendSMSComponent, KudositySendRCSComponent, KudosityGetSMSComponent):
        tools = asyncio.run(cls(api_key=API_KEY).to_toolkit())
        names.extend(tool.name for tool in tools)
    assert names == ["kudosity_send_sms", "kudosity_send_rcs", "kudosity_get_sms"]


def test_send_sms_tool_invocation_sends_the_message():
    component = KudositySendSMSComponent(api_key=API_KEY, sender="61400000001")
    tools = asyncio.run(component.to_toolkit())
    mock_post = _mock(SEND_RESPONSE)
    with patch(SMS_POST_TARGET, mock_post):
        output = asyncio.run(tools[0].ainvoke({"recipient": "61400000000", "message": "Hi"}))
    assert mock_post.call_args.kwargs["json"] == {"recipient": "61400000000", "sender": "61400000001", "message": "Hi"}
    assert "a1b2c3" in str(output)


def test_send_rcs_reads_id_from_data_envelope(send_rcs):
    """POST /v2/rcs/messages wraps the accepted message in a ``data`` object."""
    with patch(RCS_POST_TARGET, _mock(RCS_SEND_RESPONSE, url=RCS_URL)):
        result = send_rcs.kudosity_send_rcs()
    assert "6fdae71c" in result.text
    assert result.data["data"]["id"] == "6fdae71c"


def test_send_rcs_surfaces_nested_error_detail(send_rcs):
    """RCS errors put the explanation in ``error.detail``."""
    body = {
        "error": {
            "type": "https://developers.kudosity.com/reference/errors#not-found",
            "title": "Not Found",
            "detail": "invalid request: sms_fallback sender not found",
            "status": 404,
        }
    }
    with patch(RCS_POST_TARGET, MagicMock(return_value=_response(404, url=RCS_URL, json=body))):
        result = send_rcs.kudosity_send_rcs()
    assert result.data["error"] == "Kudosity API error 404: invalid request: sms_fallback sender not found"


def test_send_rcs_surfaces_validation_issues(send_rcs):
    """Validation errors list the offending fields in ``error.issues``."""
    body = {
        "error": {
            "title": "Invalid Request",
            "detail": "Request validation failed",
            "status": 400,
            "issues": [{"name": "sender", "message": "invalid sender"}],
        }
    }
    with patch(RCS_POST_TARGET, MagicMock(return_value=_response(400, url=RCS_URL, json=body))):
        result = send_rcs.kudosity_send_rcs()
    assert result.data["error"] == "Kudosity API error 400: Request validation failed (sender: invalid sender)"
