"""Exercise the WxPusher component without sending a real notification."""

from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest
from lfx.io import SecretStrInput
from lfx_bundles.wxpusher import WxPusherSendNotificationComponent
from pydantic import SecretStr

pytestmark = pytest.mark.unit

SPT = "SPT_placeholder"
MESSAGE = "Index rebuilt ✅\n12 documents"
ACCEPTED = {"code": 1000, "success": True, "data": [{"code": 1000, "messageId": 123}]}


def _component(spt: str | SecretStr = SPT, text: str = MESSAGE) -> WxPusherSendNotificationComponent:
    component = WxPusherSendNotificationComponent()
    component.set(spt=spt, message_text=text)
    return component


def test_only_message_is_a_tool_argument() -> None:
    inputs = {field.name: field for field in WxPusherSendNotificationComponent.inputs}
    assert isinstance(inputs["spt"], SecretStrInput)
    assert inputs["spt"].required
    assert not getattr(inputs["spt"], "tool_mode", False)
    assert inputs["message_text"].tool_mode


async def test_tool_only_controls_message_for_configured_recipient() -> None:
    component = WxPusherSendNotificationComponent()
    component.set(spt=SPT)
    (tool,) = await component.to_toolkit()
    assert set(tool.args) == {"message_text"}
    with patch.object(httpx.AsyncClient, "post", return_value=httpx.Response(200, json=ACCEPTED)) as post:
        result = await tool.ainvoke({"message_text": MESSAGE})

    post.assert_awaited_once_with(
        "https://wxpusher.zjiecode.com/api/send/message/simple-push",
        json={"spt": SPT, "content": MESSAGE, "contentType": 1},
    )
    assert "accepted" in str(result)
    assert SPT not in str(result)


@pytest.mark.parametrize("spt", [SPT, SecretStr(SPT), f"  {SPT}\n"])
async def test_posts_one_plain_text_notification(spt: str | SecretStr) -> None:
    component = _component(spt=spt)
    requests = []

    def accept(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=ACCEPTED)

    client = httpx.AsyncClient(transport=httpx.MockTransport(accept))
    with patch.object(httpx, "AsyncClient", return_value=client) as factory:
        result = await component.send_notification()

    factory.assert_called_once_with(timeout=10.0, follow_redirects=False)
    (request,) = requests
    assert request.method == "POST"
    assert str(request.url) == "https://wxpusher.zjiecode.com/api/send/message/simple-push"
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == {"spt": SPT, "content": MESSAGE, "contentType": 1}
    assert result.data == {"accepted": True, "text": "WxPusher accepted the notification."}
    assert result.data["text"] == component.status


@pytest.mark.parametrize(
    ("spt", "text"),
    [("", MESSAGE), ("wrong", MESSAGE), (f"{SPT};{SPT}", MESSAGE), (SPT, "  \n")],
)
async def test_invalid_input_does_not_send(spt: str, text: str) -> None:
    component = _component(spt=spt, text=text)
    with patch.object(httpx.AsyncClient, "post") as post:
        result = await component.send_notification()

    post.assert_not_awaited()
    assert result.data["accepted"] is False
    assert result.data["error"] == component.status
    assert SPT not in str(result.data)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(302, headers={"Location": "https://example.org/"}),
        httpx.Response(403, text=SPT),
        httpx.Response(200, text="not JSON"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"code": 1001, "msg": SPT}),
        httpx.Response(200, json={**ACCEPTED, "success": False}),
        httpx.Response(200, json={"code": 1000}),
        httpx.Response(200, json={"code": 1000, "data": []}),
        httpx.Response(200, json={"code": 1000, "data": [None]}),
        httpx.Response(200, json={"code": 1000, "data": [{"code": 1000}, {"code": 1000}]}),
        httpx.Response(200, json={"code": 1000, "data": [{"code": "1000"}]}),
        httpx.Response(200, json={"code": 1000, "data": [{"code": 1001, "msg": SPT}]}),
        httpx.Response(200, json={"code": 1000, "data": [{"code": 1000, "success": False}]}),
    ],
)
async def test_checks_both_statuses_and_hides_remote_details(response: httpx.Response) -> None:
    component = _component()
    with patch.object(httpx.AsyncClient, "post", return_value=response) as post:
        result = await component.send_notification()

    post.assert_awaited_once()
    assert result.data["accepted"] is False
    assert result.data["error"] == result.data["text"] == component.status
    assert SPT not in str(result.data)
    assert MESSAGE not in str(result.data)


@pytest.mark.parametrize("error", [httpx.ReadTimeout(SPT), httpx.ConnectError(SPT)])
async def test_transport_errors_do_not_leak_or_retry(error: httpx.RequestError) -> None:
    component = _component()
    with patch.object(httpx.AsyncClient, "post", side_effect=error) as post:
        result = await component.send_notification()

    post.assert_awaited_once()
    assert result.data["accepted"] is False
    assert result.data["error"] == component.status
    assert SPT not in str(result.data)
