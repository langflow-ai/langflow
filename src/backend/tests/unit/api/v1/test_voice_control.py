"""The voice assistant routes, against a local stand-in for the OpenAI API."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi import status
from httpx import ASGITransport, AsyncClient
from langflow.api.v1 import voice_control
from langflow.services.deps import get_settings_service

VOICE_MODEL = "gpt-live-1.2"
KEY = "sk-voice-test"  # pragma: allowlist secret
SESSION_ANSWER = {"session": {"id": "live_1"}, "transport": {"type": "webrtc", "sdp": "answer"}}


class FakeOpenAI(HTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.calls: list[tuple[str, str, str | None, dict | None]] = []
        self.model_status = 200
        self.session_status = 201
        self.session_body: dict = SESSION_ANSWER


class _Handler(BaseHTTPRequestHandler):
    server: FakeOpenAI

    def _reply(self, code: int, body: dict) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        self.server.calls.append(("GET", self.path, self.headers.get("Authorization"), None))
        self._reply(self.server.model_status, {"data": []})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(("POST", self.path, self.headers.get("Authorization"), body))
        self._reply(self.server.session_status, self.server.session_body)

    def log_message(self, *_args):
        return


@pytest.fixture(autouse=True)
def _no_key_of_the_machine(monkeypatch):
    """A key in the environment is saved as the new user's own variable, which then wins over the test's."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


@pytest.fixture
def openai(monkeypatch):
    server = FakeOpenAI()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setenv("LANGFLOW_SSRF_ALLOWED_HOSTS", "127.0.0.1")
    monkeypatch.setenv("LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS", "http://127.0.0.1")
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def voice_on(client, monkeypatch):  # noqa: ARG001 - the settings service must exist first
    monkeypatch.setattr(get_settings_service().settings, "voice_controll", True)


@pytest.fixture
def loopback(client, monkeypatch):
    """Take the tool's calls back into this app, which has no listener under test."""
    build = voice_control._loopback_client

    async def in_process(request, **options):
        tool_client = await build(request, **options)
        tool_client._http = AsyncClient(transport=ASGITransport(app=client._transport.app))
        return tool_client

    monkeypatch.setattr(voice_control, "_loopback_client", in_process)


async def _switch(client: AsyncClient, headers: dict, *, enabled: bool):
    return await client.post(
        "api/v1/models/enabled_models",
        headers=headers,
        json=[{"provider": "OpenAI", "model_id": VOICE_MODEL, "enabled": enabled, "model_type": "voice"}],
    )


async def _status(client: AsyncClient, headers: dict) -> str | None:
    response = await client.get("api/v1/voice-control/status", headers=headers)
    assert response.status_code == status.HTTP_200_OK, response.text
    return response.json()["model"]


async def _start(client: AsyncClient, headers: dict, **body):
    return await client.post("api/v1/voice-control/sessions", headers=headers, json={"sdp": "offer", **body})


async def _tool(client: AsyncClient, headers: dict, name: str, **body):
    return await client.post(f"api/v1/voice-control/tools/{name}", headers=headers, json=body)


@pytest.mark.parametrize(("method", "path"), [("GET", "status"), ("POST", "sessions"), ("POST", "tools/list_flows")])
async def test_every_route_is_absent_while_the_flag_is_off(client: AsyncClient, logged_in_headers, method, path):
    response = await client.request(
        method, f"api/v1/voice-control/{path}", headers=logged_in_headers, json={"sdp": "offer"}
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.usefixtures("voice_on")
@pytest.mark.parametrize(("method", "path"), [("GET", "status"), ("POST", "sessions"), ("POST", "tools/list_flows")])
async def test_every_route_needs_a_signed_in_user(client: AsyncClient, method, path):
    response = await client.request(method, f"api/v1/voice-control/{path}", json={"sdp": "offer"})
    assert response.status_code in {status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN}


async def test_the_catalog_lists_the_voice_model_only_while_the_flag_is_on(
    client: AsyncClient, logged_in_headers, monkeypatch, openai
):
    async def voice_rows():
        response = await client.get("api/v1/models", headers=logged_in_headers, params={"provider": "OpenAI"})
        rows = [model for provider in response.json() for model in provider["models"]]
        return [row for row in rows if row["metadata"].get("model_type") == "voice"]

    assert openai.calls == []
    assert await voice_rows() == []
    monkeypatch.setattr(get_settings_service().settings, "voice_controll", True)
    rows = await voice_rows()
    assert [row["model_name"] for row in rows] == [VOICE_MODEL]
    assert rows[0]["metadata"]["voice_assistant"] is True
    assert not rows[0]["metadata"].get("default")


@pytest.mark.usefixtures("voice_on")
async def test_the_assistant_is_ready_only_after_the_user_turns_a_voice_model_on(
    client: AsyncClient, logged_in_headers, openai
):
    assert await _status(client, logged_in_headers) is None
    assert (await _start(client, logged_in_headers)).status_code == status.HTTP_409_CONFLICT

    response = await _switch(client, logged_in_headers, enabled=True)
    assert response.status_code == status.HTTP_200_OK, response.text
    assert await _status(client, logged_in_headers) == VOICE_MODEL
    assert ("GET", f"/v1/models/{VOICE_MODEL}", f"Bearer {KEY}", None) in openai.calls

    await _switch(client, logged_in_headers, enabled=False)
    assert await _status(client, logged_in_headers) is None


@pytest.mark.usefixtures("voice_on")
@pytest.mark.parametrize("model_status", [302, 404])
async def test_a_key_without_access_cannot_turn_the_voice_model_on(
    client: AsyncClient, logged_in_headers, openai, model_status
):
    openai.model_status = model_status
    response = await _switch(client, logged_in_headers, enabled=True)
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert VOICE_MODEL in response.json()["detail"]
    assert await _status(client, logged_in_headers) is None


@pytest.mark.usefixtures("voice_on")
async def test_a_session_carries_the_offer_and_the_tools_and_keeps_the_key_on_the_server(
    client: AsyncClient, logged_in_headers, openai
):
    await _switch(client, logged_in_headers, enabled=True)
    response = await _start(
        client,
        logged_in_headers,
        context={"path": "/flows", "flow_name": "Ação"},
        history=[{"role": "user", "text": "Oi"}],
    )

    assert response.status_code == status.HTTP_201_CREATED, response.text
    assert response.json() == {"session_id": "live_1", "sdp": "answer"}
    assert KEY not in response.text
    method, path, auth, body = openai.calls[-1]
    assert (method, path, auth) == ("POST", "/v1/live/sessions", f"Bearer {KEY}")
    assert body["transport"] == {"type": "webrtc", "sdp": "offer"}
    assert body["session"]["model"] == VOICE_MODEL
    assert body["session"]["input"] == [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Oi"}]}
    ]
    responses = body["session"]["delegation"]["responses"]
    assert responses["model"] == "gpt-6.1-terra"
    assert "Ação" in responses["instructions"]
    tools = {tool["name"]: tool for tool in responses["tools"]}
    assert {"go_to_page", "look_at_screen", "create_flow_from_spec"} <= set(tools)
    assert "login" not in tools
    assert "flow_id" not in tools["add_component"]["parameters"]["required"]


@pytest.mark.usefixtures("voice_on")
@pytest.mark.parametrize(
    ("provider_status", "code"), [(401, "key_refused"), (404, "no_access"), (429, "rate_limited"), (500, "refused")]
)
async def test_a_refused_session_says_why_without_the_provider_body(
    client: AsyncClient, logged_in_headers, openai, provider_status, code
):
    await _switch(client, logged_in_headers, enabled=True)
    openai.session_status = provider_status
    openai.session_body = {"error": {"message": f"bad key {KEY}", "code": "x"}}
    response = await _start(client, logged_in_headers)
    assert response.status_code == status.HTTP_502_BAD_GATEWAY
    assert response.json()["detail"] == {"code": code}


@pytest.mark.usefixtures("voice_on")
@pytest.mark.parametrize(
    "answer",
    [
        {"session": {}},
        {"session": {"id": None}, "transport": {"sdp": "answer"}},
        {**SESSION_ANSWER, "transport": {"sdp": []}},
    ],
)
async def test_a_malformed_provider_answer_is_a_refusal(client: AsyncClient, logged_in_headers, openai, answer):
    await _switch(client, logged_in_headers, enabled=True)
    openai.session_body = answer
    response = await _start(client, logged_in_headers)
    assert response.status_code == status.HTTP_502_BAD_GATEWAY
    assert response.json()["detail"] == {"code": "refused"}


@pytest.mark.usefixtures("voice_on")
async def test_an_operator_key_never_goes_to_a_host_the_operator_did_not_allow(
    client: AsyncClient, logged_in_headers, openai, monkeypatch
):
    await _switch(client, logged_in_headers, enabled=True)
    sent = len(openai.calls)
    monkeypatch.setenv("LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS", "elsewhere.example.com")
    response = await _start(client, logged_in_headers)
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.json()["detail"] == {"code": "endpoint_refused"}
    assert len(openai.calls) == sent


@pytest.mark.usefixtures("voice_on")
@pytest.mark.parametrize(
    "body",
    [
        {"sdp": ""},
        {"sdp": "x" * 70_000},
        {"sdp": "offer", "context": {"other": "x"}},
        {"sdp": "offer", "history": [{"role": "system", "text": "x"}]},
    ],
)
async def test_an_invalid_session_request_is_refused(client: AsyncClient, logged_in_headers, body):
    response = await client.post("api/v1/voice-control/sessions", headers=logged_in_headers, json=body)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


@pytest.mark.usefixtures("voice_on", "loopback")
async def test_flow_tools_act_with_the_callers_own_access(client: AsyncClient, logged_in_headers):
    created = await _tool(client, logged_in_headers, "create_flow", arguments={"name": "By voice"})
    assert created.status_code == status.HTTP_200_OK, created.text
    assert created.json()["is_error"] is False, created.text
    flow_id = json.loads(created.json()["result"])["id"]

    flow = await client.get(f"api/v1/flows/{flow_id}", headers=logged_in_headers)
    assert flow.json()["name"] == "By voice"
    assert (created.json()["changed"], created.json()["flow_id"]) == (True, flow_id)

    added = await _tool(
        client, logged_in_headers, "add_component", arguments={"component_type": "ChatInput"}, open_flow_id=flow_id
    )
    assert added.json()["is_error"] is False, added.text
    assert (added.json()["changed"], added.json()["flow_id"]) == (True, flow_id)
    flow = await client.get(f"api/v1/flows/{flow_id}", headers=logged_in_headers)
    assert [node["data"]["type"] for node in flow.json()["data"]["nodes"]] == ["ChatInput"]


@pytest.mark.usefixtures("voice_on", "loopback")
async def test_a_new_flow_is_the_one_to_open(client: AsyncClient, logged_in_headers):
    long = "x" * (voice_control.MAX_RESULT_CHARS + 1)
    created = (
        await _tool(client, logged_in_headers, "create_flow", arguments={"name": "Source", "description": long})
    ).json()
    assert "[cut:" in created["result"]
    source = created["flow_id"]
    assert (await client.get(f"api/v1/flows/{source}", headers=logged_in_headers)).json()["name"] == "Source"

    copied = (await _tool(client, logged_in_headers, "duplicate_flow", open_flow_id=source)).json()
    assert copied["is_error"] is False, copied
    assert copied["flow_id"] not in {source, None}
    copy = await client.get(f"api/v1/flows/{copied['flow_id']}", headers=logged_in_headers)
    assert copy.json()["name"].startswith("Source")


@pytest.mark.usefixtures("voice_on", "loopback")
async def test_deleting_a_flow_waits_for_the_persons_approval(client: AsyncClient, logged_in_headers):
    created = await _tool(client, logged_in_headers, "create_flow", arguments={"name": "Keep me"})
    flow_id = json.loads(created.json()["result"])["id"]
    arguments = {"flow_id": flow_id}

    refused = await _tool(client, logged_in_headers, "delete_flow", arguments=arguments)
    assert refused.status_code == status.HTTP_409_CONFLICT
    assert refused.json()["detail"] == {"code": "review_required"}
    assert (await client.get(f"api/v1/flows/{flow_id}", headers=logged_in_headers)).status_code == status.HTTP_200_OK

    approved = await _tool(client, logged_in_headers, "delete_flow", arguments=arguments, approved=True)
    assert approved.json()["is_error"] is False, approved.text
    gone = await client.get(f"api/v1/flows/{flow_id}", headers=logged_in_headers)
    assert gone.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.usefixtures("voice_on")
async def test_a_failed_tool_tells_the_model_instead_of_breaking_the_request(client: AsyncClient, logged_in_headers):
    response = await _tool(client, logged_in_headers, "get_flow_info", arguments={"flow_id": "not-a-flow"})
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["is_error"] is True


@pytest.mark.usefixtures("voice_on")
@pytest.mark.parametrize("name", ["login", "create_api_key", "run_assistant", "go_to_page", "nope"])
async def test_tools_outside_the_voice_set_do_not_exist(client: AsyncClient, logged_in_headers, name):
    response = await _tool(client, logged_in_headers, name, arguments={})
    assert response.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.usefixtures("voice_on", "loopback")
async def test_the_assistant_can_find_a_flow_among_many(client: AsyncClient, logged_in_headers, simple_api_test):
    flow_ids = []
    for number in range(40):
        created = await client.post(
            "api/v1/flows/", headers=logged_in_headers, json={"name": f"Many {number}", "data": simple_api_test["data"]}
        )
        assert created.status_code == status.HTTP_201_CREATED, created.text
        flow_ids.append(created.json()["id"])
    response = await _tool(client, logged_in_headers, "list_flows")
    result = response.json()["result"]
    assert "[cut:" not in result
    assert all(flow_id in result for flow_id in flow_ids)


@pytest.mark.usefixtures("voice_on", "loopback")
async def test_removing_a_component_from_a_flow_that_is_not_open_waits_for_approval(
    client: AsyncClient, logged_in_headers
):
    ids = [
        json.loads((await _tool(client, logged_in_headers, "create_flow", arguments={"name": name})).json()["result"])[
            "id"
        ]
        for name in ("Open", "Other")
    ]
    component = {"component_id": "ChatInput-x"}
    for body in (
        {"arguments": {**component, "flow_id": ids[1]}, "open_flow_id": ids[0], "on_canvas": True},
        {"arguments": component, "open_flow_id": ids[0], "on_canvas": False},
    ):
        response = await _tool(client, logged_in_headers, "remove_component", **body)
        assert response.status_code == status.HTTP_409_CONFLICT, response.text
    on_canvas = await _tool(
        client, logged_in_headers, "remove_component", arguments=component, open_flow_id=ids[0], on_canvas=True
    )
    assert on_canvas.status_code == status.HTTP_200_OK


@pytest.mark.usefixtures("voice_on", "loopback")
async def test_a_key_in_an_ordinary_field_never_reaches_the_provider(client: AsyncClient, logged_in_headers):
    key = "sk-" + "a1" * 12
    flow_id = (await _tool(client, logged_in_headers, "create_flow", arguments={"name": "Keys"})).json()["flow_id"]
    added = await _tool(
        client, logged_in_headers, "add_component", arguments={"component_type": "ChatInput"}, open_flow_id=flow_id
    )
    component = {"component_id": json.loads(added.json()["result"])["id"]}
    configured = await _tool(
        client,
        logged_in_headers,
        "configure_component",
        arguments={**component, "params": {"input_value": f"use {key}"}},
        open_flow_id=flow_id,
    )
    assert configured.json()["is_error"] is False, configured.text
    stored = await client.get(f"api/v1/flows/{flow_id}", headers=logged_in_headers)
    assert key in stored.text

    arguments = {**component, "field_name": "input_value"}
    read = await _tool(client, logged_in_headers, "get_component_info", arguments=arguments, open_flow_id=flow_id)
    assert read.json()["is_error"] is False, read.text
    assert key not in read.text
    assert "use [hidden]" in read.text


@pytest.mark.usefixtures("voice_on")
async def test_a_key_in_a_tool_error_never_reaches_the_provider(client: AsyncClient, logged_in_headers, monkeypatch):
    key = "sk-" + "a1" * 12

    async def fail(*_args):
        message = f"bad key {key}"
        raise voice_control.ToolError(message)

    monkeypatch.setattr(voice_control.lfx_mcp, "call_tool", fail)
    response = await _tool(client, logged_in_headers, "list_flows")
    assert response.json() == {"result": "bad key [hidden]", "is_error": True, "changed": False, "flow_id": None}


def test_a_key_on_the_cut_is_hidden_whole():
    key = "sk-" + "a1" * 12
    text = "." * (voice_control.MAX_RESULT_CHARS - 6) + key + "." * 2000
    assert "sk-" not in voice_control._result_text("get_flow_info", [text])
