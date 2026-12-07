"""LE-1440 S4: build-path pause detection seam + propagate-unwrapped guard.

Drives the REAL background build loop (generate_flow_events → build_vertices →
_build_vertex) against a real DB flow and real services. The only injection is
a thin wrapper around build_graph_from_db that flips the checkpointing config
on the real graph — the seam LE-1442 will own in production.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks
from langflow.api.build import generate_flow_events
from langflow.services.deps import get_settings_service
from lfx.events.event_manager import create_default_event_manager
from lfx.graph.checkpoint.store import InMemoryCheckpointStore
from lfx.schema.schema import InputValueRequest

from tests.unit.api.v2._scripted_agent import ScriptedAgent
from tests.unit.build_utils import create_flow

if TYPE_CHECKING:
    import uuid

pytestmark = pytest.mark.usefixtures("client")


def _wrap_graph_config(monkeypatch, *, store, probe, job_id="job-1") -> list:
    """Arm checkpointing on each graph the build loads. Returns the graphs, as the build loads them."""
    import langflow.api.build as build_module

    real_build_graph_from_db = build_module.build_graph_from_db
    graphs = []

    async def wrapper(**kwargs):
        graph = await real_build_graph_from_db(**kwargs)
        graph.checkpointing_enabled = True
        graph.checkpoint_store = store
        graph.job_id = job_id
        graph.pause_probe = probe
        graphs.append(graph)
        return graph

    monkeypatch.setattr(build_module, "build_graph_from_db", wrapper)
    return graphs


async def _drive_build(flow_id: uuid.UUID, active_user, **kwargs) -> tuple[asyncio.Queue, BaseException | None]:
    queue: asyncio.Queue = asyncio.Queue()
    error: BaseException | None = None
    try:
        await generate_flow_events(
            flow_id=flow_id,
            background_tasks=BackgroundTasks(),
            event_manager=create_default_event_manager(queue),
            inputs=InputValueRequest(session=str(flow_id)),
            data=None,
            files=None,
            stop_component_id=None,
            start_component_id=None,
            log_builds=False,
            current_user=active_user,
            expose_error_details=False,
            **kwargs,
        )
    except BaseException as exc:
        error = exc
    return queue, error


def _drain_events(queue: asyncio.Queue) -> list[dict]:
    events = []
    while not queue.empty():
        item = queue.get_nowait()
        payload = item[1]
        if payload is None:
            continue
        events.append(json.loads(payload.decode("utf-8") if isinstance(payload, bytes) else payload))
    return events


async def _create_chat_input_flow(client, headers, monkeypatch, targets: list[tuple[str, str, str]]) -> uuid.UUID:
    """Create a flow whose Chat Input ``In`` feeds each target, given as (node id, component type, input field).

    A ``ScriptedAgent`` asks to approve its tool call. Its model and tool are scripted in its own code, which makes
    it a custom component, so this allows custom components.
    """
    settings = get_settings_service().settings
    monkeypatch.setattr(settings, "allow_custom_components", True)
    monkeypatch.setattr(settings, "custom_component_admin_only", False)
    categories = (await client.get("api/v1/all", headers=headers)).json().values()

    def template(node_id: str, node_type: str) -> dict:
        if node_type == "ScriptedAgent":
            return ScriptedAgent(_id=node_id, tool_policy="ask").to_frontend_node()["data"]["node"]
        return next(category[node_type] for category in categories if node_type in category)

    source = {"dataType": "ChatInput", "id": "In", "name": "message", "output_types": ["Message"]}
    nodes = [("In", "ChatInput"), *((node_id, node_type) for node_id, node_type, _ in targets)]
    flow = {
        "name": f"chat-input-{uuid4()}",
        "data": {
            "nodes": [
                {
                    "id": node_id,
                    "type": "genericNode",
                    "position": {"x": 0, "y": 0},
                    "data": {"id": node_id, "type": node_type, "node": template(node_id, node_type)},
                }
                for node_id, node_type in nodes
            ],
            "edges": [
                {
                    "id": f"In-{node_id}",
                    "source": "In",
                    "target": node_id,
                    "data": {
                        "sourceHandle": source,
                        "targetHandle": {"fieldName": field, "id": node_id, "inputTypes": ["Message"], "type": "str"},
                    },
                }
                for node_id, _, field in targets
            ],
        },
    }
    return await create_flow(client, json.dumps(flow), headers)


async def test_build_path_pause_persists_checkpoint_and_emits_human_input_required(
    client, json_memory_chatbot_no_llm, logged_in_headers, active_user, monkeypatch
):
    flow_id = await create_flow(client, json_memory_chatbot_no_llm, logged_in_headers)
    store = InMemoryCheckpointStore()

    async def probe(_job_id: str) -> str:
        return "pause"

    _wrap_graph_config(monkeypatch, store=store, probe=probe)
    queue, error = await _drive_build(flow_id, active_user)

    # The build/SSE seam catches the pause and surfaces it as a human_input_required event (the HITL
    # card) — it must NOT escape as an exception or be terminalized as an error event. The unwrapped
    # propagation guard lives one layer down (Graph._run / execute_with_status), not here.
    assert error is None, f"pause must be caught at the build seam, got {error!r}"
    events = _drain_events(queue)
    assert any(e.get("event") == "human_input_required" for e in events), (
        f"expected a human_input_required event, got {[e.get('event') for e in events]}"
    )
    assert not [e for e in events if e.get("event") == "error"], "pause must not emit an error event"

    # The durable checkpoint was persisted (keyed by job_id) so a later resume can restore it.
    persisted = [cp for cp in store._checkpoints.values() if cp.job_id == "job-1"]
    assert persisted, "expected a persisted checkpoint for job-1"


async def test_build_path_noop_probe_completes(
    client, json_memory_chatbot_no_llm, logged_in_headers, active_user, monkeypatch
):
    flow_id = await create_flow(client, json_memory_chatbot_no_llm, logged_in_headers)
    store = InMemoryCheckpointStore()

    async def probe(_job_id: str) -> str:
        return "run"

    _wrap_graph_config(monkeypatch, store=store, probe=probe)
    queue, error = await _drive_build(flow_id, active_user)

    assert error is None, f"no-op probe must complete the build, got {error!r}"
    events = _drain_events(queue)
    assert any(e.get("event") == "end" for e in events)


async def test_build_path_cancel_decision_propagates_cancelled_error(
    client, json_memory_chatbot_no_llm, logged_in_headers, active_user, monkeypatch
):
    flow_id = await create_flow(client, json_memory_chatbot_no_llm, logged_in_headers)

    async def probe(_job_id: str) -> str:
        return "cancel"

    _wrap_graph_config(monkeypatch, store=InMemoryCheckpointStore(), probe=probe)
    queue, error = await _drive_build(flow_id, active_user)

    assert isinstance(error, asyncio.CancelledError), f"expected unwrapped CancelledError, got {error!r}"
    events = _drain_events(queue)
    error_events = [e for e in events if e.get("event") == "error"]
    assert not error_events


async def test_build_path_pauses_when_the_last_vertex_asks_for_a_decision(
    client, logged_in_headers, active_user, monkeypatch
):
    # Chat Input -> the Agent, which is the last vertex: no later vertex build checks for its pause.
    targets = [("Agent", "ScriptedAgent", "input_value")]
    flow_id = await _create_chat_input_flow(client, logged_in_headers, monkeypatch, targets)
    store = InMemoryCheckpointStore()

    # The Agent keeps its approval state under the graph's job, so the graph carries the run's own job,
    # not a stand-in id the job table does not hold.
    graphs = _wrap_graph_config(monkeypatch, store=store, probe=None, job_id=None)
    queue, error = await _drive_build(flow_id, active_user)

    assert error is None, f"pause must be caught at the build seam, got {error!r}"
    pauses = [e["data"] for e in _drain_events(queue) if e.get("event") == "human_input_required"]
    assert [pause["kind"] for pause in pauses] == ["tool_approval"]
    (graph,) = graphs
    assert await store.load_by_run_id(graph.run_id) is not None


@pytest.mark.parametrize("fail_on_component_error", [True, False])
async def test_build_path_fail_on_component_error_wins_over_a_last_layer_pause(
    client, logged_in_headers, active_user, monkeypatch, fail_on_component_error
):
    # Both targets of Chat Input are in the last layer: the Agent asks for a decision, and Chat Output
    # fails because Chat Input fills only its data template, never its required input.
    targets = [("Agent", "ScriptedAgent", "input_value"), ("Out", "ChatOutput", "data_template")]
    flow_id = await _create_chat_input_flow(client, logged_in_headers, monkeypatch, targets)
    store = InMemoryCheckpointStore()

    # No probe and no stand-in job id: the Agent's own request is the only pause.
    graphs = _wrap_graph_config(monkeypatch, store=store, probe=None, job_id=None)
    queue, error = await _drive_build(flow_id, active_user, fail_on_component_error=fail_on_component_error)

    # The failure raise comes first, so a failed run ends and leaves no checkpoint waiting on a decision.
    paused = not fail_on_component_error
    events = [event.get("event") for event in _drain_events(queue)]
    (graph,) = graphs
    assert (error is None) is paused
    assert ("human_input_required" in events) is paused
    assert (await store.load_by_run_id(graph.run_id) is not None) is paused
