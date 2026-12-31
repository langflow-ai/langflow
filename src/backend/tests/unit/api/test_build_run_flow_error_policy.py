"""A Run Flow child's own error never reaches a caller who may not see detailed errors.

The owner's public parent flow runs the owner's child flow through Run Flow. The child's only
component raises an error that names a private path.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import BackgroundTasks
from langflow.api.utils.execution_principal import FAMILY_WORKFLOW_V2
from langflow.api.v2 import workflow_execution
from langflow.services.database.models.user.model import User, UserRead
from lfx.components.flow_controls.run_flow import RunFlowComponent
from lfx.graph.graph.base import Graph
from lfx.services.deps import session_scope
from lfx.workflow.adapters import StreamAdapterContext, get_stream_adapter
from lfx.workflow.converters import ParsedWorkflowRun

CHILD_ERROR = "child-raw-error-4b1e"
CHILD_PATH = "/srv/owner-private/settings.py"
# What a caller without detailed errors sees in place of a component's own error.
REDACTED = "A component reported an error."

CHILD_COMPONENT = f"""
from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output
from lfx.schema.message import Message


class FailingChild(Component):
    display_name = "Failing Child"
    name = "FailingChild"
    inputs = [MessageTextInput(name="input_value", display_name="Input")]
    outputs = [Output(display_name="Output", name="output", method="build_output")]

    async def build_output(self) -> Message:
        raise RuntimeError("{CHILD_ERROR} at {CHILD_PATH}")
"""


async def _create_flows(client, owner_headers, child_session: str) -> tuple[str, str, str]:
    """Create the owner's private child and a public parent that runs it. Return (parent_id, child_id, child_name)."""
    built = await client.post("api/v1/custom_component", json={"code": CHILD_COMPONENT}, headers=owner_headers)
    assert built.status_code == 200, built.text
    child_node_data = built.json()["data"]
    child_node_data["is_output"] = True
    child_data = {
        "nodes": [
            {
                "id": "FailingChild-1",
                "type": "genericNode",
                "position": {"x": 0, "y": 0},
                "data": {"id": "FailingChild-1", "type": "FailingChild", "node": child_node_data},
            }
        ],
        "edges": [],
    }
    child_name = f"child-{uuid4().hex[:8]}"
    created = await client.post("api/v1/flows/", json={"name": child_name, "data": child_data}, headers=owner_headers)
    assert created.status_code == 201, created.text
    child_id = created.json()["id"]

    run_flow = RunFlowComponent()
    node = run_flow.to_frontend_node()["data"]["node"]
    template = node["template"]
    template["flow_name_selected"].update(value=child_name, options=[child_name], selected_metadata={"id": child_id})
    template["flow_id_selected"]["value"] = child_id
    template["session_id"]["value"] = child_session
    child_graph = Graph.from_payload(child_data, flow_id=child_id)
    node["outputs"] = [output.model_dump() for output in run_flow._format_flow_outputs(child_graph)]
    parent_node = {
        "id": "RunFlow-1",
        "type": "genericNode",
        "position": {"x": 0, "y": 0},
        "data": {"id": "RunFlow-1", "type": "RunFlow", "node": node},
    }
    parent = await client.post(
        "api/v1/flows/",
        json={
            "name": f"parent-{uuid4().hex[:8]}",
            "data": {"nodes": [parent_node], "edges": []},
            "access_type": "PUBLIC",
        },
        headers=owner_headers,
    )
    assert parent.status_code == 201, parent.text
    return parent.json()["id"], child_id, child_name


async def _v1_build(client, flow_id: str, headers: dict) -> str:
    response = await client.post(f"api/v1/build/{flow_id}/flow", json={}, headers=headers)
    assert response.status_code == 200, response.text
    events = await client.get(f"api/v1/build/{response.json()['job_id']}/events", headers=headers)
    assert events.status_code == 200, events.text
    return events.text


async def _assert_child_ran(client, owner_headers, child_id: str, child_session: str) -> None:
    """The child really ran and failed: its full error is stored under the owner's child flow."""
    rows = await client.get(
        "api/v1/monitor/messages", params={"flow_id": child_id, "session_id": child_session}, headers=owner_headers
    )
    assert rows.status_code == 200, rows.text
    assert CHILD_ERROR in rows.text


def _assert_no_child_details(text: str) -> None:
    for marker in (CHILD_ERROR, CHILD_PATH, "Traceback", "/lfx/"):
        assert marker not in text, marker


@pytest.mark.no_blockbuster
async def test_owner_sees_the_run_flow_error_but_not_the_child_error(client, logged_in_headers_super_user):
    child_session = f"child-{uuid4().hex[:6]}"
    parent_id, child_id, child_name = await _create_flows(client, logged_in_headers_super_user, child_session)

    stream = await _v1_build(client, parent_id, logged_in_headers_super_user)

    assert f"Error running flow: {child_name}" in stream
    assert CHILD_ERROR not in stream
    assert CHILD_PATH not in stream
    await _assert_child_ran(client, logged_in_headers_super_user, child_id, child_session)


@pytest.mark.no_blockbuster
async def test_delegated_caller_sees_no_child_error_details(
    client, logged_in_headers_super_user, user_two, monkeypatch
):
    """A non-owner whose authorization plugin lets them load the owner's child runs the nested flow."""
    # Superuser only so the custom-component policy builds the child for this caller;
    # the error policy keys on flow ownership, so it stays closed.
    async with session_scope() as db:
        row = await db.get(User, user_two.id)
        assert row is not None
        row.is_superuser = True
        db.add(row)
    monkeypatch.setattr("langflow.services.authorization.fetch.cross_user_fetch_enabled", AsyncMock(return_value=True))
    child_session = f"child-{uuid4().hex[:6]}"
    parent_id, child_id, _child_name = await _create_flows(client, logged_in_headers_super_user, child_session)
    login = await client.post(
        "api/v1/login",
        data={"username": user_two.username, "password": "hashed_password"},  # pragma: allowlist secret
    )
    assert login.status_code == 200, login.text
    caller_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    stream = await _v1_build(client, parent_id, caller_headers)

    _assert_no_child_details(stream)
    assert REDACTED in stream
    vertex_builds = await client.get("api/v1/monitor/builds", params={"flow_id": parent_id}, headers=caller_headers)
    shared_history = await client.get(
        "api/v1/monitor/messages/shared", params={"source_flow_id": parent_id}, headers=caller_headers
    )
    for read in (vertex_builds, shared_history):
        assert read.status_code == 200, read.text
        _assert_no_child_details(read.text)
    await _assert_child_ran(client, logged_in_headers_super_user, child_id, child_session)


@pytest.mark.no_blockbuster
async def test_v2_agui_stream_without_detailed_errors_has_no_child_error_details(
    client, logged_in_headers_super_user, active_super_user
):
    child_session = f"child-{uuid4().hex[:6]}"
    parent_id, child_id, _child_name = await _create_flows(client, logged_in_headers_super_user, child_session)
    frames = workflow_execution._stream_event_frames(
        adapter=get_stream_adapter("agui", StreamAdapterContext(run_id="run-1", thread_id="thread-1")),
        flow_id=UUID(parent_id),
        flow_name="parent",
        background_tasks=BackgroundTasks(),
        parsed=ParsedWorkflowRun(
            flow_id=parent_id, session_id="thread-1", expose_graph_state=True, emit_v1_side_channel=True
        ),
        current_user=UserRead.model_validate(active_super_user, from_attributes=True),
        protocol="v2",
        execution_family=FAMILY_WORKFLOW_V2,
        expose_error_details=False,
    )
    events = [json.loads(frame.decode().split("data: ", 1)[1].splitlines()[0]) async for frame, _ in frames]

    _assert_no_child_details(json.dumps(events))
    await _assert_child_ran(client, logged_in_headers_super_user, child_id, child_session)
