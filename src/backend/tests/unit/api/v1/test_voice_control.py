"""The voice assistant routes, against a local stand-in for the OpenAI API."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi import status
from httpx import ASGITransport, AsyncClient
from langflow.api.v1 import voice_control
from langflow.services.deps import get_settings_service, get_variable_service, session_scope
from langflow.services.variable.constants import CREDENTIAL_TYPE
from lfx.base.models import voice_account

VOICE_MODEL = "gpt-live-1.2"
KEY = "sk-voice-test"  # pragma: allowlist secret
SESSION_ANSWER = {"session": {"id": "live_1"}, "transport": {"type": "webrtc", "sdp": "answer"}}


class FakeOpenAI(HTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.calls: list[tuple[str, str, str | None, dict | None]] = []
        self.model_status = 200
        # What the account can use, with the day each model goes; None stands for an endpoint without a list.
        self.models: dict[str, str | None] | None = None
        self.session_status = 201
        self.session_body: dict = SESSION_ANSWER
        self.chat_status = 200
        self.chat_message: dict = {"role": "assistant", "content": "Done."}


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
        if self.path.endswith("/models") and self.server.models is not None:
            rows = [{"id": name, "shutdown_date": day} for name, day in self.server.models.items()]
            self._reply(200, {"data": rows})
            return
        self._reply(self.server.model_status, {"data": None})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(("POST", self.path, self.headers.get("Authorization"), body))
        if self.path.endswith("/chat/completions"):
            choice = {"index": 0, "finish_reason": "stop", "message": self.server.chat_message}
            answer = {"id": "chat_1", "object": "chat.completion", "created": 1, "model": "m", "choices": [choice]}
            self._reply(self.server.chat_status, answer)
            return
        self._reply(self.server.session_status, self.server.session_body)

    def log_message(self, *_args):
        return


@pytest.fixture(autouse=True)
def _no_key_of_the_machine(monkeypatch):
    """A key in the environment is saved as the new user's own variable, which then wins over the test's."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


@pytest.fixture
def openai(monkeypatch):
    voice_account._listed.clear()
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
async def saved_key(client, logged_in_headers, openai):  # noqa: ARG001 - the key belongs to that endpoint
    """Model Providers lists live models only for a key the person saved."""
    await _save_key(client, logged_in_headers, "OPENAI_API_KEY")


@pytest.fixture
def loopback(client, monkeypatch):
    """Take the tool's calls back into this app, which has no listener under test."""
    build = voice_control._loopback_client

    async def in_process(request, **options):
        tool_client = await build(request, **options)
        tool_client._http = AsyncClient(transport=ASGITransport(app=client._transport.app))
        return tool_client

    monkeypatch.setattr(voice_control, "_loopback_client", in_process)


async def _save_key(client: AsyncClient, headers: dict, name: str) -> None:
    user = (await client.get("api/v1/users/whoami", headers=headers)).json()
    async with session_scope() as session:
        await get_variable_service().create_variable(
            user_id=user["id"], name=name, value=KEY, type_=CREDENTIAL_TYPE, session=session
        )


ROUTES = [
    ("GET", "status"),
    ("GET", "models"),
    ("PUT", "action-model"),
    ("POST", "actions"),
    ("POST", "sessions"),
    ("POST", "tools/list_flows"),
]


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


@pytest.mark.parametrize(("method", "path"), ROUTES)
async def test_every_route_is_absent_while_the_flag_is_off(client: AsyncClient, logged_in_headers, method, path):
    response = await client.request(
        method, f"api/v1/voice-control/{path}", headers=logged_in_headers, json={"sdp": "offer"}
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.usefixtures("voice_on")
@pytest.mark.parametrize(("method", "path"), ROUTES)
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
    assert response.json() == {"session_id": "live_1", "sdp": "answer", "action_model": None}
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


async def _models(client: AsyncClient, headers: dict) -> dict:
    response = await client.get("api/v1/voice-control/models", headers=headers)
    assert response.status_code == status.HTTP_200_OK, response.text
    return response.json()


async def _choose_action(client: AsyncClient, headers: dict, name: str, provider: str = "OpenAI"):
    choice = {"provider": provider, "name": name}
    return await client.put("api/v1/voice-control/action-model", headers=headers, json=choice)


@pytest.mark.usefixtures("voice_on")
async def test_the_person_chooses_the_model_that_decides_the_actions(client: AsyncClient, logged_in_headers, openai):
    openai.models = {
        VOICE_MODEL: None,
        "gpt-6.1-terra": "2099-06-01",
        "gpt-6-sol": None,
        "gpt-6.2-sol": None,
        "gpt-6.2-sol-healthcare": None,
        "gpt-live-transcribe": None,
    }
    assert await _models(client, logged_in_headers) == {"voice": None, "action": None, "action_options": []}
    await _switch(client, logged_in_headers, enabled=True)
    offered = await _models(client, logged_in_headers)
    assert (offered["voice"]["name"], offered["voice"]["shutdown_date"]) == (VOICE_MODEL, None)
    assert (offered["action"]["name"], offered["action"]["shutdown_date"]) == ("gpt-6.1-terra", "2099-06-01")
    names = [option["name"] for option in offered["action_options"]]
    assert names[:2] == ["gpt-6.1-terra", "gpt-6.2-sol"]
    assert not {"gpt-6-sol", "gpt-6.2-sol-healthcare", "gpt-live-transcribe"} & set(names)

    assert (await _choose_action(client, logged_in_headers, "gpt-4o")).status_code == status.HTTP_400_BAD_REQUEST
    for name in ("gpt-6.2-sol", "gpt-6.1-terra", "gpt-6.2-sol"):
        chosen = await _choose_action(client, logged_in_headers, name)
        assert chosen.status_code == status.HTTP_200_OK, chosen.text
        assert chosen.json()["action"]["name"] == name
    assert (await _start(client, logged_in_headers)).status_code == status.HTTP_201_CREATED
    assert openai.calls[-1][3]["session"]["delegation"]["responses"]["model"] == "gpt-6.2-sol"
    variables = await client.get("api/v1/variables/", headers=logged_in_headers)
    assert "voice_action_model" not in variables.text


@pytest.mark.usefixtures("voice_on", "saved_key")
async def test_retired_models_are_replaced_and_the_switch_follows(client: AsyncClient, logged_in_headers, openai):
    openai.models = {VOICE_MODEL: None, "gpt-6.1-terra": None}
    await _switch(client, logged_in_headers, enabled=True)
    openai.models = {
        VOICE_MODEL: "2020-01-01",
        "gpt-live-1.3": None,
        "gpt-live-1.10": None,
        "gpt-live-1": None,
        "gpt-6.1-terra": "2020-01-01",
        "gpt-7-terra": None,
        "gpt-8-sol": None,
    }
    voice_account._listed.clear()

    response = await _start(client, logged_in_headers)
    assert response.status_code == status.HTTP_201_CREATED, response.text
    session = openai.calls[-1][3]["session"]
    assert session["model"] == "gpt-live-1.10"
    assert session["delegation"]["responses"]["model"] == "gpt-7-terra"
    assert await _status(client, logged_in_headers) == "gpt-live-1.10"
    enabled = await client.get("api/v1/models/enabled_models", headers=logged_in_headers)
    voice = enabled.json()["enabled_models_by_type"]["OpenAI"]["voice"]
    assert {name for name, on in voice.items() if on} == {"gpt-live-1.10"}


@pytest.mark.usefixtures("voice_on", "saved_key")
async def test_a_new_voice_model_can_be_turned_on_without_an_update(client: AsyncClient, logged_in_headers, openai):
    openai.models = {VOICE_MODEL: None, "gpt-live-2": None}
    listed = await client.get(
        "api/v1/models", headers=logged_in_headers, params={"provider": "OpenAI", "model_type": "voice"}
    )
    assert [row["model_name"] for row in listed.json()[0]["models"]] == [VOICE_MODEL, "gpt-live-2"]
    response = await client.post(
        "api/v1/models/enabled_models",
        headers=logged_in_headers,
        json=[{"provider": "OpenAI", "model_id": "gpt-live-2", "enabled": True, "model_type": "voice"}],
    )
    assert response.status_code == status.HTTP_200_OK, response.text
    assert await _status(client, logged_in_headers) == "gpt-live-2"


@pytest.mark.usefixtures("voice_on")
async def test_an_endpoint_without_a_model_list_keeps_the_choices(client: AsyncClient, logged_in_headers, openai):
    await _switch(client, logged_in_headers, enabled=True)
    offered = await _models(client, logged_in_headers)
    assert offered["voice"]["name"] == VOICE_MODEL
    assert offered["action"]["name"] == offered["action_options"][0]["name"] == "gpt-6.1-terra"
    assert openai.models is None


# Not a model the voice provider runs inside a session, so it stands for the ones of every other provider.
OTHER_MODEL = "gpt-5.4"


async def _decide(client: AsyncClient, headers: dict, items: list[dict], name: str = OTHER_MODEL):
    body = {"model": {"provider": "OpenAI", "name": name}, "items": items, "context": {"path": "/flows"}}
    return await client.post("api/v1/voice-control/actions", headers=headers, json=body)


@pytest.mark.usefixtures("voice_on", "saved_key")
async def test_a_model_of_any_provider_decides_the_actions_through_this_server(
    client: AsyncClient, logged_in_headers, openai
):
    await _switch(client, logged_in_headers, enabled=True)
    chosen = await _choose_action(client, logged_in_headers, OTHER_MODEL)
    assert chosen.status_code == status.HTTP_200_OK, chosen.text
    started = await _start(client, logged_in_headers)
    assert started.json()["action_model"] == {"provider": "OpenAI", "name": OTHER_MODEL}
    assert openai.calls[-1][3]["session"]["delegation"] == {"type": "client"}

    function = {"name": "go_to_page", "arguments": '{"page": "settings"}'}
    openai.chat_message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": "c1", "type": "function", "function": function}],
    }
    spoken = {"role": "user", "text": "Person: open the settings"}
    first = await _decide(client, logged_in_headers, [spoken])
    assert first.status_code == status.HTTP_200_OK, first.text
    step = first.json()
    assert step["calls"] == [{"call_id": "c1", "name": "go_to_page", "arguments": '{"page": "settings"}'}]
    asked = openai.calls[-1][3]
    assert "go_to_page" in {tool["function"]["name"] for tool in asked["tools"]}
    assert "/flows" in asked["messages"][0]["content"]

    openai.chat_message = {"role": "assistant", "content": "Settings are open."}
    result = {"role": "tool", "call_id": "c1", "name": "go_to_page", "output": '{"opened": "settings"}'}
    second = await _decide(
        client, logged_in_headers, [spoken, {"role": "assistant", "message": step["message"]}, result]
    )
    assert (second.json()["text"], second.json()["calls"]) == ("Settings are open.", [])
    assert [message["role"] for message in openai.calls[-1][3]["messages"]] == ["system", "user", "assistant", "tool"]


@pytest.mark.usefixtures("voice_on", "saved_key")
async def test_arguments_that_are_not_json_reach_the_browser_as_they_are(
    client: AsyncClient, logged_in_headers, openai
):
    await _switch(client, logged_in_headers, enabled=True)
    function = {"name": "click", "arguments": '{"ref": '}
    openai.chat_message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": "c1", "type": "function", "function": function}],
    }
    step = (await _decide(client, logged_in_headers, [{"role": "user", "text": "Person: click"}])).json()
    assert step["calls"] == [{"call_id": "c1", "name": "click", "arguments": '{"ref": '}]


@pytest.mark.usefixtures("voice_on", "saved_key")
async def test_an_action_model_that_fails_or_a_bad_record_is_an_error(client: AsyncClient, logged_in_headers, openai):
    items = [{"role": "user", "text": "Person: hi"}]
    assert (await _decide(client, logged_in_headers, items)).status_code == status.HTTP_409_CONFLICT
    await _switch(client, logged_in_headers, enabled=True)
    openai.chat_status = 401
    failed = await _decide(client, logged_in_headers, items)
    assert (failed.status_code, failed.json()["detail"]) == (502, {"code": "action_model_failed"})
    broken = [*items, {"role": "assistant", "message": {"content": 3}}]
    assert (await _decide(client, logged_in_headers, broken)).status_code == 422
    assert (await _decide(client, logged_in_headers, [])).status_code == 422


@pytest.mark.usefixtures("voice_on", "saved_key")
async def test_the_voice_stays_with_openai_while_ibm_bob_decides(client: AsyncClient, logged_in_headers, openai):
    pytest.importorskip("lfx_ibm")
    await _switch(client, logged_in_headers, enabled=True)
    refused = await _choose_action(client, logged_in_headers, "premium", "IBM Bob")
    assert refused.status_code == status.HTTP_400_BAD_REQUEST
    await _save_key(client, logged_in_headers, "BOB_API_KEY")
    chosen = await _choose_action(client, logged_in_headers, "premium", "IBM Bob")
    assert chosen.status_code == status.HTTP_200_OK, chosen.text
    started = await _start(client, logged_in_headers)
    assert started.json()["action_model"] == {"provider": "IBM Bob", "name": "premium"}
    session = openai.calls[-1][3]["session"]
    assert (session["model"], session["delegation"]) == (VOICE_MODEL, {"type": "client"})
