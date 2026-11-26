"""Only background runs may execute a flow that pauses at a Human Input node.

``sync`` and ``stream`` runs (and the public stream endpoint) have no durable job
to suspend into, so they used to run straight through the Human Input node: every
branch received an empty message and ran before any human decided. These tests
drive a real flow (Chat Input -> Human Input -> one Chat Output per branch)
through the HTTP API and check that no branch runs outside background mode.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient, codes
from langflow.services.database.models.flow.model import AccessTypeEnum, Flow
from langflow.services.database.models.jobs.model import Job, JobStatus
from langflow.services.database.models.message.model import MessageTable
from langflow.services.deps import get_job_service
from lfx.services.deps import session_scope
from sqlmodel import func, select

pytestmark = pytest.mark.usefixtures("client")

_BRANCH_SENDERS = ("BRANCH-APPROVE", "BRANCH-REJECT")


def _encode_handle(handle: dict) -> str:
    return json.dumps(dict(sorted(handle.items())), separators=(",", ":")).replace('"', "œ")


def _edge(source: str, output: str, data_type: str, target: str, field: str, input_types: list[str]) -> dict:
    source_handle = {"dataType": data_type, "id": source, "name": output, "output_types": ["Message"]}
    target_handle = {"fieldName": field, "id": target, "inputTypes": input_types, "type": "str"}
    return {
        "id": f"{source}-{output}-{target}",
        "source": source,
        "target": target,
        "sourceHandle": _encode_handle(source_handle),
        "targetHandle": _encode_handle(target_handle),
        "data": {"sourceHandle": source_handle, "targetHandle": target_handle},
    }


def _node(node_id: str, node_type: str, template: dict) -> dict:
    return {
        "id": node_id,
        "type": "genericNode",
        "position": {"x": 0, "y": 0},
        "data": {"id": node_id, "type": node_type, "node": template},
    }


@pytest.fixture
async def approval_flow(client, created_api_key, logged_in_headers):
    """Public flow: Chat Input ``In`` -> Human Input ``Ask`` -> ``OutYes`` (Approve) / ``OutNo`` (Reject)."""
    response = await client.get("api/v1/all", headers=logged_in_headers)
    assert response.status_code == 200, response.text
    components = response.json()

    def template(name: str) -> dict:
        return next(category[name] for category in components.values() if name in category)

    chat_input, human_input, chat_output = template("ChatInput"), template("HumanInput"), template("ChatOutput")
    prompt_types = human_input["template"]["prompt"].get("input_types") or ["Message"]
    output_types = chat_output["template"]["input_value"]["input_types"]
    out_yes, out_no = json.loads(json.dumps(chat_output)), json.loads(json.dumps(chat_output))
    out_yes["template"]["sender_name"]["value"] = _BRANCH_SENDERS[0]
    out_no["template"]["sender_name"]["value"] = _BRANCH_SENDERS[1]
    data = {
        "nodes": [
            _node("In", "ChatInput", chat_input),
            _node("Ask", "HumanInput", human_input),
            _node("OutYes", "ChatOutput", out_yes),
            _node("OutNo", "ChatOutput", out_no),
        ],
        "edges": [
            _edge("In", "message", "ChatInput", "Ask", "prompt", prompt_types),
            _edge("Ask", "branch_approve", "HumanInput", "OutYes", "input_value", output_types),
            _edge("Ask", "branch_reject", "HumanInput", "OutNo", "input_value", output_types),
        ],
        "viewport": {"x": 0, "y": 0, "zoom": 1},
    }
    flow_id = uuid4()
    async with session_scope() as session:
        session.add(
            Flow(
                id=flow_id,
                name=f"hitl-modes-{flow_id}",
                data=data,
                user_id=created_api_key.user_id,
                access_type=AccessTypeEnum.PUBLIC,
            )
        )
        await session.flush()
    yield str(flow_id)
    async with session_scope() as session:
        flow = await session.get(Flow, flow_id)
        if flow:
            await session.delete(flow)


async def _branch_message_count(senders=_BRANCH_SENDERS) -> int:
    """Messages written by either branch's Chat Output, i.e. after the Human Input node."""
    async with session_scope() as session:
        query = select(func.count()).where(MessageTable.sender_name.in_(senders))
        return (await session.exec(query)).one()


async def _wait_for_status(job_id: str, statuses: set[JobStatus]) -> JobStatus | None:
    for _ in range(150):
        async with session_scope() as session:
            row = await session.get(Job, UUID(job_id))
        if row is not None and row.status in statuses:
            return row.status
        await asyncio.sleep(0.1)
    return None


def _assert_hitl_refused(response, flow_id: str) -> None:
    assert response.status_code == codes.BAD_REQUEST, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "HITL_REQUIRES_BACKGROUND"
    assert "Human-in-the-Loop" in detail["message"]
    assert "mode='background'" in detail["message"]
    assert detail["flow_id"] == flow_id


async def test_sync_run_of_hitl_flow_is_refused_before_any_branch_runs(client, created_api_key, approval_flow):
    before = await _branch_message_count()

    response = await client.post(
        "api/v2/workflows",
        json={"flow_id": approval_flow, "input_value": "delete prod db?"},
        headers={"x-api-key": created_api_key.api_key},
    )

    _assert_hitl_refused(response, approval_flow)
    assert await _branch_message_count() == before


async def test_stream_run_of_hitl_flow_is_refused_before_any_branch_runs(client, created_api_key, approval_flow):
    before = await _branch_message_count()

    response = await client.post(
        "api/v2/workflows",
        json={"flow_id": approval_flow, "input_value": "delete prod db?", "mode": "stream"},
        headers={"x-api-key": created_api_key.api_key},
    )

    _assert_hitl_refused(response, approval_flow)
    assert await _branch_message_count() == before


async def test_stream_run_is_refused_when_request_data_adds_human_input(client, created_api_key, approval_flow):
    """The live-canvas ``data`` override is what runs, so it is what the guard inspects."""
    async with session_scope() as session:
        flow = await session.get(Flow, UUID(approval_flow))
        canvas = flow.data
        flow.data = {"nodes": [], "edges": []}
        session.add(flow)

    response = await client.post(
        "api/v2/workflows",
        json={"flow_id": approval_flow, "input_value": "delete prod db?", "mode": "stream", "data": canvas},
        headers={"x-api-key": created_api_key.api_key},
    )

    _assert_hitl_refused(response, approval_flow)


async def test_public_run_of_hitl_flow_is_refused_before_any_branch_runs(client: AsyncClient, approval_flow):
    before = await _branch_message_count()
    client.cookies.clear()
    client.cookies.set("client_id", "hitl-public-visitor")

    response = await client.post(
        "api/v2/workflows/public",
        json={"flow_id": approval_flow, "input_value": "delete prod db?"},
    )

    assert response.status_code == codes.BAD_REQUEST, response.text
    assert "Human-in-the-Loop" in response.json()["detail"]
    assert await _branch_message_count() == before


async def test_background_run_of_hitl_flow_still_suspends(client, created_api_key, approval_flow):
    before = await _branch_message_count()

    response = await client.post(
        "api/v2/workflows",
        json={"flow_id": approval_flow, "input_value": "delete prod db?", "mode": "background"},
        headers={"x-api-key": created_api_key.api_key},
    )

    assert response.status_code == codes.OK, response.text
    job_id = response.json()["job_id"]
    assert await _wait_for_status(job_id, {JobStatus.SUSPENDED, JobStatus.FAILED}) == JobStatus.SUSPENDED
    assert await _branch_message_count() == before


async def test_a_run_up_to_the_human_input_builds_nothing_past_it_after_the_decision(
    client, created_api_key, approval_flow
):
    # "Run up to this component" on the Human Input, with a Chat Output beside it that is out of that scope too.
    async with session_scope() as session:
        flow = await session.get(Flow, UUID(approval_flow))
        data = json.loads(json.dumps(flow.data))
        side = json.loads(json.dumps(next(node for node in data["nodes"] if node["id"] == "OutYes")))
        side["id"] = side["data"]["id"] = "Side"
        side["data"]["node"]["template"]["sender_name"]["value"] = "SIDE"
        output_types = side["data"]["node"]["template"]["input_value"]["input_types"]
        data["nodes"].append(side)
        data["edges"].append(_edge("In", "message", "ChatInput", "Side", "input_value", output_types))
        flow.data = data
        session.add(flow)
    senders = (*_BRANCH_SENDERS, "SIDE")
    before = await _branch_message_count(senders)
    headers = {"x-api-key": created_api_key.api_key}

    response = await client.post(
        "api/v2/workflows",
        json={"flow_id": approval_flow, "input_value": "hi", "mode": "background", "stop_component_id": "Ask"},
        headers=headers,
    )
    job_id = response.json()["job_id"]
    assert await _wait_for_status(job_id, {JobStatus.SUSPENDED, JobStatus.FAILED}) == JobStatus.SUSPENDED
    pending = await get_job_service().get_pending_human_request(UUID(job_id))
    resume = await client.post(
        f"api/v2/workflows/{job_id}/resume",
        json={"request_id": pending["request_id"], "decision": {"action_id": "approve"}},
        headers=headers,
    )

    assert resume.status_code == codes.OK, resume.text
    assert await _wait_for_status(job_id, {JobStatus.COMPLETED, JobStatus.FAILED}) == JobStatus.COMPLETED
    assert await _branch_message_count(senders) == before


async def test_two_human_inputs_asking_at_once_fail_the_background_run(client, created_api_key, approval_flow):
    # A second Human Input beside the first asks in the same layer, and a checkpoint holds one decision.
    async with session_scope() as session:
        flow = await session.get(Flow, UUID(approval_flow))
        data = json.loads(json.dumps(flow.data))
        nodes = {node["id"]: node for node in data["nodes"]}
        for source_id, twin_id in (("Ask", "Ask2"), ("OutYes", "OutYes2")):
            twin = json.loads(json.dumps(nodes[source_id]))
            twin["id"] = twin["data"]["id"] = twin_id
            data["nodes"].append(twin)
        prompt_types = nodes["Ask"]["data"]["node"]["template"]["prompt"].get("input_types") or ["Message"]
        output_types = nodes["OutYes"]["data"]["node"]["template"]["input_value"]["input_types"]
        data["edges"] += [
            _edge("In", "message", "ChatInput", "Ask2", "prompt", prompt_types),
            _edge("Ask2", "branch_approve", "HumanInput", "OutYes2", "input_value", output_types),
        ]
        flow.data = data
        session.add(flow)

    response = await client.post(
        "api/v2/workflows",
        json={"flow_id": approval_flow, "input_value": "hi", "mode": "background"},
        headers={"x-api-key": created_api_key.api_key},
    )

    # The step that asked second used to become an error output while the run suspended on the other one.
    job_id = response.json()["job_id"]
    assert await _wait_for_status(job_id, {JobStatus.SUSPENDED, JobStatus.FAILED}) == JobStatus.FAILED
    assert await get_job_service().get_pending_human_request(UUID(job_id)) is None


def _tool_flow(approval_actions: list[str]) -> dict:
    template = {"tools_metadata": {"value": [{"name": "fetch_content", "approval_actions": approval_actions}]}}
    return {"nodes": [{"id": "Tool", "data": {"id": "Tool", "type": "URLComponent", "node": {"template": template}}}]}


@pytest.mark.parametrize("mode", ["sync", "stream"])
def test_tweak_that_adds_tool_approval_is_refused(mode):
    """Tweaks are applied before the run, so the guard must see the tweaked graph."""
    from fastapi import HTTPException
    from langflow.api.v2.workflow_validation import _reject_hitl_outside_background
    from lfx.workflow.converters import ParsedWorkflowRun

    stored = _tool_flow([])
    parsed = ParsedWorkflowRun(
        flow_id="flow",
        mode=mode,
        tweaks={"Tool": {"tools_metadata": [{"name": "fetch_content", "approval_actions": ["approve"]}]}},
    )

    with pytest.raises(HTTPException) as exc_info:
        _reject_hitl_outside_background(parsed, SimpleNamespace(data=stored))

    assert exc_info.value.detail["code"] == "HITL_REQUIRES_BACKGROUND"
    assert stored == _tool_flow([]), "the guard must not mutate the stored graph"


def test_refused_tweak_still_raises_tweak_refused_error(monkeypatch):
    from langflow.api.v2.workflow_validation import _reject_hitl_outside_background
    from lfx.exceptions.tweaks import TweakRefusedError
    from lfx.processing import process
    from lfx.workflow.converters import ParsedWorkflowRun

    def _refuse(*_args, **_kwargs):
        raise TweakRefusedError(["tools_metadata"], reason="protected")

    monkeypatch.setattr(process, "process_tweaks", _refuse)
    parsed = ParsedWorkflowRun(flow_id="flow", mode="sync", tweaks={"Tool": {"tools_metadata": []}})

    with pytest.raises(TweakRefusedError):
        _reject_hitl_outside_background(parsed, SimpleNamespace(data=_tool_flow([])))


def test_malformed_graph_with_tweaks_is_left_to_run_validation():
    """The guard only inspects; a graph process_tweaks cannot read must not become a 500 here."""
    from langflow.api.v2.workflow_validation import _reject_hitl_outside_background
    from lfx.workflow.converters import ParsedWorkflowRun

    parsed = ParsedWorkflowRun(flow_id="flow", mode="stream", data={"edges": []}, tweaks={"Tool": {"x": 1}})

    _reject_hitl_outside_background(parsed, SimpleNamespace(data=None))


@pytest.fixture
async def grouped_approval_flow(approval_flow):
    """The same flow with Human Input and both branches moved into a group node."""
    async with session_scope() as session:
        flow = await session.get(Flow, UUID(approval_flow))
        data = json.loads(json.dumps(flow.data))
        grouped_ids = {"Ask", "OutYes", "OutNo"}
        inner_nodes = [node for node in data["nodes"] if node["id"] in grouped_ids]
        inner_edges = [e for e in data["edges"] if e["source"] in grouped_ids and e["target"] in grouped_ids]
        group = {
            "id": "Group",
            "type": "genericNode",
            "position": {"x": 0, "y": 0},
            "data": {
                "id": "Group",
                "type": "GroupNode",
                "node": {
                    "display_name": "Group",
                    "template": {},
                    "outputs": [],
                    "flow": {"data": {"nodes": inner_nodes, "edges": inner_edges}},
                },
            },
        }
        flow.data = {
            "nodes": [node for node in data["nodes"] if node["id"] not in grouped_ids] + [group],
            "edges": [],
            "viewport": data["viewport"],
        }
        session.add(flow)
    return approval_flow


async def test_sync_run_is_refused_when_human_input_is_inside_a_group(client, created_api_key, grouped_approval_flow):
    before = await _branch_message_count()

    response = await client.post(
        "api/v2/workflows",
        json={"flow_id": grouped_approval_flow, "input_value": "delete prod db?"},
        headers={"x-api-key": created_api_key.api_key},
    )

    _assert_hitl_refused(response, grouped_approval_flow)
    assert await _branch_message_count() == before


async def test_public_run_is_refused_when_human_input_is_inside_a_group(client: AsyncClient, grouped_approval_flow):
    before = await _branch_message_count()
    client.cookies.clear()
    client.cookies.set("client_id", "hitl-grouped-visitor")

    response = await client.post(
        "api/v2/workflows/public",
        json={"flow_id": grouped_approval_flow, "input_value": "delete prod db?"},
    )

    assert response.status_code == codes.BAD_REQUEST, response.text
    assert "Human-in-the-Loop" in response.json()["detail"]
    assert await _branch_message_count() == before


def test_pending_created_at_carries_a_utc_offset_for_a_naive_timestamp():
    """SQLite returns created_timestamp without tzinfo; the pending list must still say it is UTC."""
    from datetime import datetime, timedelta, timezone

    from langflow.api.v2.hitl import utc_isoformat

    naive = datetime(2026, 12, 4, 13, 24, 59, 584217)  # noqa: DTZ001 - naive, as SQLite returns it
    assert utc_isoformat(naive) == "2026-12-04T13:24:59.584217+00:00"
    # PostgreSQL returns the session's time zone; the API still answers in UTC.
    aware = datetime(2026, 12, 4, 10, 24, 59, tzinfo=timezone(timedelta(hours=-3)))
    assert utc_isoformat(aware) == "2026-12-04T13:24:59+00:00"
    assert utc_isoformat(None) is None
