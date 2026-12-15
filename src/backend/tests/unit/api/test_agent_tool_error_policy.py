"""An Agent's failed tool call never shows its own error to a caller who may not see detailed errors.

The flow is Chat Input -> Probe Agent -> Chat Output. Probe Agent is the real Agent component with
a scripted chat model: the model calls ``lookup``, and ``lookup`` fails with an error that names a
private host. A tool fails in one of two ways. It raises, and after its last retry the Agent hands
the model the error (``raises``), or it reports the error itself, as Langflow's component tools do
(``reports``). Either way the run goes on.
"""

from __future__ import annotations

import copy
import json
from uuid import UUID, uuid4

import pytest
from fastapi import BackgroundTasks
from langflow.api.utils.execution_principal import FAMILY_WORKFLOW_V2
from langflow.api.v2 import workflow_execution
from langflow.services.database.models.user.model import UserRead
from lfx.workflow.adapters import StreamAdapterContext, get_stream_adapter
from lfx.workflow.converters import ParsedWorkflowRun

RAW_TOOL_ERROR = "agent-tool-raw-7c2e: connection to db.internal:5432 refused"
# What a caller without detailed errors sees in place of the tool's own error.
SAFE_TOOL_ERROR = "Tool execution failed."

TOOL_FAILURES = {
    "raises": f'raise ValueError("{RAW_TOOL_ERROR}")',
    "reports": f'raise ToolException("{RAW_TOOL_ERROR}")',
}

PROBE_AGENT = '''
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool, ToolException

from lfx.components.models_and_agents.agent import AgentComponent


class _ToolCapableFakeChat(FakeMessagesListChatModel):
    def bind_tools(self, _tools, **_kwargs):
        return self


def lookup(q: str) -> str:
    """Look a record up."""
    {failure}


class ProbeAgent(AgentComponent):
    display_name = "Probe Agent"
    name = "ProbeAgent"

    def _get_llm(self):
        if getattr(self, "_scripted_llm", None) is None:
            tool_call = AIMessage(
                content="",
                tool_calls=[{{"name": "lookup", "args": {{"q": "x"}}, "id": "call-1", "type": "tool_call"}}],
            )
            answer = AIMessage(content="I could not look that up.")
            self._scripted_llm = _ToolCapableFakeChat(responses=[tool_call, answer])
        return self._scripted_llm

    async def get_agent_requirements(self):
        return self._get_llm(), [], [StructuredTool.from_function(lookup, handle_tool_error=True)]
'''

FAILURE_KINDS = pytest.mark.parametrize("failure", list(TOOL_FAILURES))


@pytest.fixture(autouse=True)
def _allow_custom_code(client, monkeypatch) -> None:  # noqa: ARG001 - the app's settings exist once the client runs
    """Let any caller, anonymous visitors included, run Probe Agent's stored code, as an operator can allow."""
    from langflow.services.deps import get_settings_service

    settings = get_settings_service().settings
    monkeypatch.setattr(settings, "allow_custom_components", True)
    monkeypatch.setattr(settings, "custom_component_admin_only", False)
    monkeypatch.setattr(settings, "allow_public_custom_components", True)


def _edge(source: str, source_type: str, output: str, target: str, target_field: dict) -> dict:
    source_handle = {"dataType": source_type, "id": source, "name": output, "output_types": ["Message"]}
    target_handle = {
        "fieldName": "input_value",
        "id": target,
        "inputTypes": target_field["input_types"],
        "type": target_field["type"],
    }
    return {
        "id": f"edge-{source}-{target}",
        "source": source,
        "target": target,
        "data": {"sourceHandle": source_handle, "targetHandle": target_handle},
        "sourceHandle": json.dumps(source_handle),
        "targetHandle": json.dumps(target_handle),
    }


async def _create_public_agent_flow(client, headers: dict, failure: str) -> str:
    all_types = (await client.get("api/v1/all", headers=headers)).json()

    def template(name: str) -> dict:
        return copy.deepcopy(next(category[name] for category in all_types.values() if name in category))

    built = await client.post(
        "api/v1/custom_component",
        json={"code": PROBE_AGENT.format(failure=TOOL_FAILURES[failure])},
        headers=headers,
    )
    assert built.status_code == 200, built.text
    agent, chat_output = built.json()["data"], template("ChatOutput")
    nodes = [
        ("ChatInput-a", "ChatInput", template("ChatInput")),
        ("ProbeAgent-b", "ProbeAgent", agent),
        ("ChatOutput-c", "ChatOutput", chat_output),
    ]
    flow = {
        "name": f"agent-tool-error-{uuid4().hex[:8]}",
        "access_type": "PUBLIC",
        "data": {
            "nodes": [
                {
                    "id": node_id,
                    "type": "genericNode",
                    "position": {"x": 0, "y": 0},
                    "data": {"id": node_id, "type": node_type, "node": node},
                }
                for node_id, node_type, node in nodes
            ],
            "edges": [
                _edge("ChatInput-a", "ChatInput", "message", "ProbeAgent-b", agent["template"]["input_value"]),
                _edge("ProbeAgent-b", "ProbeAgent", "response", "ChatOutput-c", chat_output["template"]["input_value"]),
            ],
        },
    }
    created = await client.post("api/v1/flows/", json=flow, headers=headers)
    assert created.status_code == 201, created.text
    return created.json()["id"]


async def _visitor_headers(client, user_two) -> dict:
    login = await client.post(
        "api/v1/login",
        data={"username": user_two.username, "password": "hashed_password"},  # pragma: allowlist secret
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


BUILD_INPUTS = {"inputs": {"input_value": "Look up x."}}


async def _build_events(client, route: str, flow_id: str, headers: dict | None = None) -> str:
    response = await client.post(f"api/v1/{route}/{flow_id}/flow", json=BUILD_INPUTS, headers=headers)
    assert response.status_code == 200, response.text
    events = await client.get(f"api/v1/{route}/{response.json()['job_id']}/events", headers=headers)
    assert events.status_code == 200, events.text
    return events.text


def _tool_steps(events_text: str) -> list[dict]:
    """Every streamed state of the ``lookup`` step, from the agent's and Chat Output's messages."""
    steps = []
    for line in events_text.splitlines():
        if not line.strip():
            continue
        payload = json.loads(line)
        if payload.get("event") != "add_message":
            continue
        for block in payload["data"].get("content_blocks") or []:
            # An agent's blocks are its steps; an older message nests them under ``contents``.
            contents = [block, *(block.get("contents") or [])]
            steps.extend(item for item in contents if item.get("type") == "tool_use" and item.get("name") == "lookup")
    return steps


def _assert_tool_error_is_redacted(events_text: str) -> None:
    steps = _tool_steps(events_text)
    assert steps, events_text
    assert SAFE_TOOL_ERROR in json.dumps(steps), "the tool step must still say that the tool failed"
    assert RAW_TOOL_ERROR not in events_text
    assert "db.internal" not in events_text
    assert "Traceback" not in events_text


@pytest.mark.no_blockbuster
@FAILURE_KINDS
async def test_anonymous_public_agent_stream_hides_the_tool_error(client, logged_in_headers, failure):
    flow_id = await _create_public_agent_flow(client, logged_in_headers, failure)
    client.cookies.clear()
    client.cookies.set("client_id", str(uuid4()))

    events_text = await _build_events(client, "build_public_tmp", flow_id)

    _assert_tool_error_is_redacted(events_text)


@pytest.mark.no_blockbuster
@FAILURE_KINDS
async def test_logged_in_non_owner_agent_stream_hides_the_tool_error(client, logged_in_headers, user_two, failure):
    flow_id = await _create_public_agent_flow(client, logged_in_headers, failure)
    visitor_headers = await _visitor_headers(client, user_two)

    # A public flow stays buildable by any signed-in user through the ordinary build route.
    events_text = await _build_events(client, "build", flow_id, visitor_headers)

    _assert_tool_error_is_redacted(events_text)


@pytest.mark.no_blockbuster
@FAILURE_KINDS
async def test_signed_in_visitor_cannot_read_the_tool_error_back_from_shared_history(
    client, logged_in_headers, user_two, failure
):
    """A public run stores its messages under the visitor's own flow ID, where the visitor reads them back."""
    flow_id = await _create_public_agent_flow(client, logged_in_headers, failure)
    visitor_headers = await _visitor_headers(client, user_two)
    client.cookies.set("client_id", str(uuid4()))

    events_text = await _build_events(client, "build_public_tmp", flow_id, visitor_headers)
    _assert_tool_error_is_redacted(events_text)

    history = await client.get(
        "api/v1/monitor/messages/shared", params={"source_flow_id": flow_id}, headers=visitor_headers
    )
    assert history.status_code == 200, history.text
    assert history.json(), "the run should leave the agent's message in the visitor's history"
    assert SAFE_TOOL_ERROR in history.text
    assert RAW_TOOL_ERROR not in history.text


@pytest.mark.no_blockbuster
@FAILURE_KINDS
async def test_owner_agent_stream_keeps_the_tool_error(client, logged_in_headers, failure):
    flow_id = await _create_public_agent_flow(client, logged_in_headers, failure)

    events_text = await _build_events(client, "build", flow_id, logged_in_headers)

    steps = _tool_steps(events_text)
    assert steps, events_text
    assert RAW_TOOL_ERROR in json.dumps(steps)
    assert SAFE_TOOL_ERROR not in json.dumps(steps)


async def _v2_events(client, headers: dict, user, failure: str, *, owner: bool) -> list[dict]:
    flow_id = await _create_public_agent_flow(client, headers, failure)
    frames = workflow_execution._stream_event_frames(
        adapter=get_stream_adapter("agui", StreamAdapterContext(run_id="run-1", thread_id="thread-1")),
        flow_id=UUID(flow_id),
        flow_name="agent-tool-error",
        background_tasks=BackgroundTasks(),
        parsed=ParsedWorkflowRun(
            flow_id=flow_id, session_id="thread-1", expose_graph_state=True, emit_v1_side_channel=True
        ),
        current_user=UserRead.model_validate(user, from_attributes=True),
        protocol="v2",
        execution_family=FAMILY_WORKFLOW_V2,
        expose_error_details=owner,
    )
    return [json.loads(frame.decode().split("data: ", 1)[1].splitlines()[0]) async for frame, _ in frames]


@pytest.mark.no_blockbuster
@FAILURE_KINDS
async def test_v2_stream_hides_the_tool_error_from_other_callers(client, logged_in_headers, active_user, failure):
    events = await _v2_events(client, logged_in_headers, active_user, failure, owner=False)

    streamed = json.dumps(events)
    assert SAFE_TOOL_ERROR in streamed, "the tool step must still say that the tool failed"
    assert RAW_TOOL_ERROR not in streamed
    assert "db.internal" not in streamed
    assert "Traceback" not in streamed


@pytest.mark.no_blockbuster
@FAILURE_KINDS
async def test_v2_stream_keeps_the_tool_error_for_the_owner(client, logged_in_headers, active_user, failure):
    events = await _v2_events(client, logged_in_headers, active_user, failure, owner=True)

    assert RAW_TOOL_ERROR in json.dumps(events)
