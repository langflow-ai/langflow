"""Two Human Input nodes that pause in the same layer each get their own decision (LE-3782).

A checkpoint reports one pause request. Each paused node still finishes its build with an empty
placeholder output, so the node whose request was not reported used to look answered on resume:
its branch ran with that empty output and nobody was asked for it.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from lfx.components.flow_controls.human_input import HumanInput
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.graph import Graph
from lfx.graph.checkpoint.resume import compute_resume_layer, resume_graph_with_decision
from lfx.graph.checkpoint.store import InMemoryCheckpointStore
from lfx.graph.exceptions import GraphPausedException
from lfx.io import Output
from lfx.run.hitl import run_graph_with_human_input

GATES = ("venue", "catering")
APPROVE = {"action_id": "approve", "values": {}}


def _parallel_gates_graph() -> Graph:
    graph = Graph()
    for name in GATES:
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
        graph.add_component(gate, name)
        graph.add_component(ChatOutput().set(should_store_message=False), f"out_{name}")
        graph.add_component_edge(name, ("branch_approve", "input_value"), f"out_{name}")
    return graph


async def _paused_run() -> tuple[Graph, InMemoryCheckpointStore, GraphPausedException]:
    graph = _parallel_gates_graph()
    store = InMemoryCheckpointStore()
    graph.set_run_id(uuid4().hex)
    graph.job_id = graph.run_id
    graph.checkpointing_enabled = True
    graph.checkpoint_store = store
    with pytest.raises(GraphPausedException) as paused:
        await graph.process(fallback_to_env_vars=False)
    return graph, store, paused.value


def _gate_of(request_id: str, run_id: str) -> str:
    return request_id.removesuffix(f":{run_id}")


def _output_text(graph: Graph, gate: str) -> str:
    return graph.get_vertex(f"out_{gate}").results["message"].text


async def test_should_ask_for_the_other_gate_when_one_parallel_gate_is_answered():
    graph, store, first = await _paused_run()
    run_id = graph.run_id
    first_gate = _gate_of(first.data["request_id"], run_id)
    other_gate = next(gate for gate in GATES if gate != first_gate)

    resumed = resume_graph_with_decision(await store.load_by_run_id(run_id), store, first.data["request_id"], APPROVE)
    with pytest.raises(GraphPausedException) as second:
        await resumed.process(fallback_to_env_vars=False)

    assert second.value.data["request_id"] == f"{other_gate}:{run_id}"
    assert second.value.data["prompt"] == f"Approve {other_gate}"
    assert not resumed.get_vertex(f"out_{other_gate}").built

    final = resume_graph_with_decision(
        await store.load_by_run_id(run_id), store, second.value.data["request_id"], APPROVE
    )
    await final.process(fallback_to_env_vars=False)

    assert final.human_input_decisions.keys() == {f"{gate}:{run_id}" for gate in GATES}
    assert [_output_text(final, gate) for gate in GATES] == ["Approve venue", "Approve catering"]


async def test_should_rerun_the_unreported_gate_when_its_checkpoint_is_restored():
    # Server and `lfx serve` resumes restore the checkpoint themselves, so the checkpoint
    # must not record the gate nobody was asked about as already built.
    graph, store, first = await _paused_run()
    other_gate = next(gate for gate in GATES if gate != _gate_of(first.data["request_id"], graph.run_id))

    restored = Graph.resume_from_checkpoint(await store.load_by_run_id(graph.run_id), checkpoint_store=store)

    assert not restored.get_vertex(other_gate).built
    assert other_gate in compute_resume_layer(restored)
    assert f"out_{other_gate}" not in compute_resume_layer(restored)


async def test_should_ask_each_parallel_gate_once_when_driven_to_completion():
    prompts: list[str] = []

    def approve(request: dict) -> dict:
        prompts.append(request["prompt"])
        return APPROVE

    graph = _parallel_gates_graph()
    graph.set_run_id(uuid4().hex)
    await run_graph_with_human_input(graph, decision_provider=approve)

    assert sorted(prompts) == ["Approve catering", "Approve venue"]


@pytest.mark.parametrize(
    ("label", "later_request"),
    [
        ("another pause request", {"reason": "human_input_required", "data": {"request_id": "chat_output:RUN1"}}),
        ("a pause probe", {}),
    ],
)
async def test_should_rerun_a_paused_vertex_when_a_later_pause_replaces_its_request(label, later_request):
    # Agent tool approvals add a nonce to the request id; the replaced vertex must still be found.
    store = InMemoryCheckpointStore()
    graph = Graph(ChatInput(_id="chat_input"), ChatOutput(_id="chat_output"))
    graph.set_run_id("RUN1")
    graph.checkpointing_enabled = True
    graph.checkpoint_store = store
    for vertex in graph.vertices:
        vertex.built = True

    graph.request_pause(reason="human_input_required", data={"request_id": "chat_input:RUN1:interrupt-1"})
    graph.request_pause(**later_request)
    with pytest.raises(GraphPausedException) as paused:
        await graph.check_and_handle_pause()

    checkpoint = await store.load(paused.value.checkpoint_id)
    assert checkpoint.vertex_results["chat_input"].built is False, label
    assert checkpoint.vertex_results["chat_output"].built is True, label
