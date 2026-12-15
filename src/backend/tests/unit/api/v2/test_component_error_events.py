"""What an AG-UI client receives when a component raises or reports an error."""

import json

import pytest
from fastapi import BackgroundTasks
from langflow.api.utils.execution_principal import FAMILY_WORKFLOW_V2
from langflow.api.v2 import workflow_execution
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.user.model import UserRead
from lfx.services.deps import session_scope
from lfx.workflow.adapters import StreamAdapterContext, get_stream_adapter
from lfx.workflow.converters import ParsedWorkflowRun

COMPONENT = """
from lfx.custom.custom_component.component import Component
from lfx.integrations.errors import ConnectionUnresolvedError
from lfx.io import Output
from lfx.schema.message import Message
from lfx.schema.properties import Source


class Probe(Component):
    display_name = "Probe"
    name = "Probe"
    outputs = [Output(display_name="Output", name="output", method="build_output")]

    async def build_output(self) -> Message:
        {body}
"""

RAISES = 'raise ValueError("boom")'
CONNECTION_MISSING = 'raise ConnectionUnresolvedError("github", provider="github")'
HANDLED = """source = Source(id=self._id, display_name="Probe", source="Probe")
        await self.send_error(ValueError("boom"), self.graph.session_id, "Probe", source)
        return Message(text="fallback")"""


@pytest.fixture
async def run_component(client, logged_in_headers_super_user, active_super_user):
    async def run(body: str, *, owner: bool = True) -> list[dict]:
        built = await client.post(
            "api/v1/custom_component",
            json={"code": COMPONENT.format(body=body)},
            headers=logged_in_headers_super_user,
        )
        assert built.status_code == 200, built.text
        node = {"id": "Probe-1", "data": {"id": "Probe-1", "type": "Probe", "node": built.json()["data"]}}
        async with session_scope() as session:
            flow = Flow(name="Probe flow", data={"nodes": [node], "edges": []}, user_id=active_super_user.id)
            session.add(flow)
            await session.flush()
            await session.refresh(flow)
            flow_id, flow_name = flow.id, flow.name
        frames = workflow_execution._stream_event_frames(
            adapter=get_stream_adapter("agui", StreamAdapterContext(run_id="run-1", thread_id="thread-1")),
            flow_id=flow_id,
            flow_name=flow_name,
            background_tasks=BackgroundTasks(),
            parsed=ParsedWorkflowRun(
                flow_id=str(flow_id), session_id="thread-1", expose_graph_state=True, emit_v1_side_channel=True
            ),
            current_user=UserRead.model_validate(active_super_user, from_attributes=True),
            protocol="v2",
            execution_family=FAMILY_WORKFLOW_V2,
            expose_error_details=owner,
        )
        return [json.loads(frame.decode().split("data: ", 1)[1].splitlines()[0]) async for frame, _ in frames]

    return run


def _chat_errors(events: list[dict]) -> list[tuple[str, bool]]:
    """Text of each error sent to the chat, and whether it has the id the Playground needs to draw it."""
    mirrored = [event["value"] for event in events if event.get("name") == "langflow.event"]
    errors = [value["data"] for value in mirrored if value["event_type"] == "error"]
    return [(error["text"].strip(), bool(error.get("id"))) for error in errors]


def _warnings(events: list[dict]) -> list[str]:
    """Text of each non-fatal error notice."""
    return [event["value"]["message"].strip() for event in events if event.get("name") == "langflow.warning"]


async def test_owner_gets_the_error_card_and_a_failed_run(run_component):
    events = await run_component(RAISES)

    assert events[-1]["type"] == "RUN_ERROR"
    assert "boom" in events[-1]["message"]
    assert _chat_errors(events) == [("boom", True)]
    # The canvas marks the node from this delta, so it must arrive before the run closes.
    deltas = [op for event in events if event["type"] == "STATE_DELTA" for op in event["delta"]]
    assert [op["value"]["status"] for op in deltas if op["path"] == "/nodes/Probe-1"] == ["error"]


async def test_connector_failure_keeps_its_code_and_readable_message(run_component):
    events = await run_component(CONNECTION_MISSING)

    assert events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["code"] == "connection-unresolved"
    assert events[-1]["message"] == (
        "Connection 'github' could not be resolved. Configure the connection for this execution environment."
    )


async def test_other_callers_do_not_get_the_stored_error(run_component):
    events = await run_component(RAISES, owner=False)

    assert events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["message"] == "Workflow execution failed."
    assert _chat_errors(events) == [("Workflow execution failed.", False)]
    assert _warnings(events) == ["A component reported an error."]
    # Neither the chat mirror nor the non-fatal notice may carry the raw error.
    assert "boom" not in json.dumps(events)
    assert "Traceback" not in json.dumps(events)


async def test_connector_failure_hides_the_connection_from_other_callers(run_component):
    events = await run_component(CONNECTION_MISSING, owner=False)

    assert events[-1]["code"] == "connection-unresolved"
    assert "github'" not in events[-1]["message"]


async def test_handled_error_finishes_the_run(run_component):
    events = await run_component(HANDLED)

    assert events[-1]["type"] == "RUN_FINISHED"
    assert _chat_errors(events) == [("boom", True)]


async def test_handled_error_tells_other_callers_only_that_a_component_reported_one(run_component):
    """The run still finishes, so the notice must not claim it failed, and must not carry the raw error."""
    events = await run_component(HANDLED, owner=False)

    assert events[-1]["type"] == "RUN_FINISHED"
    assert _warnings(events) == ["A component reported an error."]
    assert "boom" not in json.dumps(events)
    assert "Traceback" not in json.dumps(events)
