"""Regression tests for resuming parallel HumanInput vertices (#17249)."""

from __future__ import annotations

from uuid import uuid4

import pytest
from lfx.components.flow_controls.human_input import HumanInput
from lfx.components.input_output import ChatOutput
from lfx.graph import Graph
from lfx.graph.checkpoint.resume import resume_graph_with_decision
from lfx.graph.checkpoint.store import InMemoryCheckpointStore
from lfx.graph.exceptions import GraphPausedException
from lfx.graph.vertex.base import VertexStates
from lfx.io import Output


def _parallel_human_input_graph() -> Graph:
    graph = Graph()
    for name in ("venue", "catering"):
        gate = HumanInput(_id=name).set(prompt=f"Approve {name}", decisions=["Approve"])
        gate.outputs = [
            Output(
                name="branch_approve",
                display_name="Approve",
                method="route_branch",
                group_outputs=True,
                types=["Message"],
            )
        ]
        gate.map_outputs()
        out = ChatOutput().set(should_store_message=False)
        graph.add_component(gate, name)
        graph.add_component(out, f"out_{name}")
        graph.add_component_edge(name, ("branch_approve", "input_value"), f"out_{name}")
    return graph


async def test_resuming_one_parallel_human_input_repauses_for_other():
    graph = _parallel_human_input_graph()
    store = InMemoryCheckpointStore()
    graph.set_run_id(uuid4().hex)
    graph.job_id = graph.run_id
    graph.checkpointing_enabled = True
    graph.checkpoint_store = store

    with pytest.raises(GraphPausedException):
        await graph.process(fallback_to_env_vars=False)
    checkpoint_1 = await store.load_by_run_id(graph.run_id)
    assert checkpoint_1 is not None

    first_request = checkpoint_1.pause_context["data"]["request_id"]
    resumed_1 = resume_graph_with_decision(
        checkpoint_1,
        store,
        first_request,
        {"action_id": "approve", "values": {}},
    )
    # The sibling HumanInput has no decision yet and must be un-built so it re-pauses.
    for name in ("venue", "catering"):
        assert resumed_1.get_vertex(name).built is False

    with pytest.raises(GraphPausedException):
        await resumed_1.process(fallback_to_env_vars=False)
    checkpoint_2 = await store.load_by_run_id(graph.run_id)
    assert checkpoint_2 is not None

    second_request = checkpoint_2.pause_context["data"]["request_id"]
    assert second_request != first_request

    resumed_2 = resume_graph_with_decision(
        checkpoint_2,
        store,
        second_request,
        {"action_id": "approve", "values": {}},
    )
    await resumed_2.process(fallback_to_env_vars=False)

    assert len(resumed_2.human_input_decisions) == 2
    assert [resumed_2.get_vertex(n).built for n in ("venue", "catering")] == [True, True]
    outputs = [resumed_2.get_vertex(f"out_{n}").results["message"].text for n in ("venue", "catering")]
    assert outputs == ["Approve venue", "Approve catering"]


async def test_inactive_human_input_is_not_unbuilt_on_resume():
    graph = _parallel_human_input_graph()
    store = InMemoryCheckpointStore()
    graph.set_run_id(uuid4().hex)
    graph.job_id = graph.run_id
    graph.checkpointing_enabled = True
    graph.checkpoint_store = store

    with pytest.raises(GraphPausedException):
        await graph.process(fallback_to_env_vars=False)
    checkpoint = await store.load_by_run_id(graph.run_id)
    assert checkpoint is not None

    first_request = checkpoint.pause_context["data"]["request_id"]
    other = "venue" if first_request.startswith("catering:") else "catering"
    checkpoint.vertex_results[other].state = VertexStates.INACTIVE.name

    resumed = resume_graph_with_decision(
        checkpoint,
        store,
        first_request,
        {"action_id": "approve", "values": {}},
    )
    assert resumed.get_vertex(other).built is True
