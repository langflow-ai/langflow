"""A Run Flow whose child holds a Human Input or an asking Agent pauses the parent and resumes the child.

Real graphs driven by the CLI HITL driver over a SQLite store, so the parent checkpoint goes through
JSON between the pause and the resume. The child's checkpoint rides inside the parent's, and the
decision for the nested request reaches the child at every depth.
"""

from __future__ import annotations

import re
import sqlite3
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from lfx.components.flow_controls.human_input import HumanInput
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.components.models_and_agents.agent_helpers.job_checkpoint_saver import agent_state_kind
from lfx.exceptions.component import ComponentBuildError
from lfx.graph import Graph
from lfx.graph.checkpoint.nested import NestedRunPaused, run_nested
from lfx.graph.checkpoint.request_ids import nested_request_prefix
from lfx.graph.exceptions import (
    LOOP_BODY_HITL_UNSUPPORTED,
    NESTED_HITL_PARENT_CANNOT_PAUSE,
    NESTED_HITL_UNSUPPORTED,
    PAUSING_VERTEX_HITL_UNSUPPORTED,
    NestedHITLUnsupportedError,
)
from lfx.helpers.flow import run_flow
from lfx.projects.runtime_artifacts import build_candidate

from tests.unit.run._pause_flows import (
    CHILD_ID,
    CallerState,
    NestedRunFlow,
    QuietAgent,
    StatefulRunFlow,
    agent_payload,
    candidate_runner_node,
    drive,
    edge,
    graph_from,
    hitl_payload,
    loop_body_payload,
    node,
    parent_graph,
    payload,
    tool_payload,
    two_decisions_payload,
    wrapper_payload,
    write_flow,
)

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.usefixtures("_allow_test_components")

PREFIX = nested_request_prefix("runner", "job-1")


@pytest.mark.parametrize("levels", [1, 2])
@pytest.mark.parametrize("action_id", ["approve", "reject"])
async def test_nested_human_input_pauses_once_and_the_decision_reaches_the_child(levels, action_id, tmp_path, store):
    requests, outputs = await drive(parent_graph(tmp_path, levels), store, action_id)

    (request,) = requests
    assert request["request_id"].startswith(PREFIX)
    assert request["request_id"].count(":nested:") == levels
    assert outputs["w_out"]["message"].get_text() == ("w_out:" * (levels - 1)) + f"out_{action_id}:hello"


async def test_a_finished_child_leaves_no_slot_in_a_later_checkpoint(tmp_path, store):
    write_flow(tmp_path, "child", hitl_payload())
    runner = NestedRunFlow(_id="runner", flow_name_selected="child", flow_id_selected=CHILD_ID, flows_dir=str(tmp_path))
    flow = payload(
        [
            node(ChatInput(_id="w_in", should_store_message=False)),
            node(runner),
            node(HumanInput(_id="w_hitl")),
            node(ChatOutput(_id="w_out", should_store_message=False)),
        ],
        [
            edge("w_in", "runner", "message"),
            edge("runner", "w_hitl", "text", field="prompt"),
            edge("w_hitl", "w_out", "branch_approve"),
        ],
    )
    slots = []

    async def keep_slots(_request):
        slots.append(len((await store.load_by_run_id("job-1")).child_checkpoints))

    requests, _ = await drive(graph_from(flow), store, on_pause=keep_slots)

    # The child's pause, then the parent's own Human Input once the child finished.
    assert len(requests) == 2
    assert slots == [1, 0]


async def test_a_child_output_built_before_the_pause_reaches_the_parent(tmp_path, store):
    write_flow(tmp_path, "child", hitl_payload(early=True))

    _, outputs = await drive(graph_from(wrapper_payload("child", tmp_path)), store)

    assert sorted(outputs["w_out"]["message"].get_text().split("|")) == ["out_approve:hello", "out_early:hello"]


@pytest.mark.parametrize("pausing_vertex", [None, "hitl"])
async def test_a_parent_that_cannot_pause_still_refuses_a_pausing_child(tmp_path, pausing_vertex):
    parent = parent_graph(tmp_path, 1)
    assert not parent.checkpointing_enabled
    runner = parent.get_vertex("runner").custom_component
    child = Graph.from_payload(hitl_payload(), flow_id=CHILD_ID)

    with pytest.raises(NestedHITLUnsupportedError) as caught:
        await run_nested(
            runner,
            child,
            lambda: run_flow(inputs={"input_value": "hi"}, user_id="u1", graph=child),
            pausing_vertex=pausing_vertex,
        )

    # Moving the approval to the parent would not help: the parent run itself has to be one that can pause.
    assert str(caught.value) == NESTED_HITL_PARENT_CANNOT_PAUSE


async def test_a_run_flow_in_a_loop_body_refuses_a_pausing_child(tmp_path, store):
    marker = tmp_path / "marker.txt"
    marker.write_text("")
    write_flow(tmp_path, "child", hitl_payload())
    runner = NestedRunFlow(_id="runner", flow_name_selected="child", flow_id_selected=CHILD_ID, flows_dir=str(tmp_path))
    flow = loop_body_payload(runner, marker, into="input_value", out="text")

    requests: list[dict] = []

    async def keep(request: dict) -> None:
        requests.append(request)

    with pytest.raises(ComponentBuildError) as caught:
        await drive(graph_from(flow), store, on_pause=keep)

    # Nothing suspends a loop iteration of the parent, so the approval has to move out of the loop body.
    assert LOOP_BODY_HITL_UNSUPPORTED in str(caught.value)
    assert requests == []
    assert marker.read_text() == ""


def _job(graph: Graph) -> Graph:
    """``graph`` as job-1, the run ``drive`` gives a graph."""
    graph.user_id, graph.session_id, graph.job_id = "u1", "sess", "job-1"
    graph.set_run_id("job-1")
    return graph


async def test_a_parent_that_carries_only_another_vertexs_pause_refuses_a_pausing_child_before_it_runs(tmp_path):
    parent = _job(parent_graph(tmp_path, 1))
    # As in a loop flow, which carries only its While Loop's pause.
    parent.checkpointing_enabled, parent.pausing_vertex_id = True, "loop"
    runner = parent.get_vertex("runner").custom_component
    child = Graph.from_payload(hitl_payload(), flow_id=CHILD_ID)

    with pytest.raises(NestedHITLUnsupportedError) as caught:
        await run_nested(runner, child, lambda: run_flow(inputs={"input_value": "hi"}, user_id="u1", graph=child))

    assert str(caught.value) == PAUSING_VERTEX_HITL_UNSUPPORTED
    assert not child.get_vertex("c_in").built


async def test_a_child_that_carries_one_vertexs_pause_pauses_the_parent_with_that_request(tmp_path):
    parent = _job(parent_graph(tmp_path, 1))
    parent.checkpointing_enabled = True
    runner = parent.get_vertex("runner").custom_component
    child = Graph.from_payload(hitl_payload(), flow_id=CHILD_ID)

    with pytest.raises(NestedRunPaused) as paused:
        await run_nested(
            runner,
            child,
            lambda: run_flow(inputs={"input_value": "hi"}, user_id="u1", graph=child),
            pausing_vertex="hitl",
        )

    assert paused.value.request["request_id"].startswith(PREFIX + "hitl:")
    assert paused.value.request == parent.pause_info["data"]


@pytest.mark.parametrize("pausable", [True, False])
async def test_a_child_that_carries_another_vertexs_pause_refuses_a_decision_before_it_runs(tmp_path, pausable):
    parent = _job(parent_graph(tmp_path, 1))
    # A parent that can pause would refuse it too, so the refusal does not send the user to run it that way.
    parent.checkpointing_enabled = pausable
    runner = parent.get_vertex("runner").custom_component
    child = Graph.from_payload(hitl_payload(), flow_id=CHILD_ID)

    with pytest.raises(NestedHITLUnsupportedError, match=re.escape(PAUSING_VERTEX_HITL_UNSUPPORTED)):
        await run_nested(
            runner,
            child,
            lambda: run_flow(inputs={"input_value": "hi"}, user_id="u1", graph=child),
            pausing_vertex="out_approve",
        )

    assert not child.get_vertex("c_in").built
    assert not parent.pause_requested


async def test_run_flow_called_as_a_tool_refuses_a_child_that_needs_a_decision(tmp_path, store):
    write_flow(tmp_path, "child", hitl_payload())

    requests, outputs = await drive(graph_from(tool_payload("child", tmp_path)), store)

    # An Agent tool call cannot pause, so the Agent gets the refusal instead of an empty result.
    assert requests == []
    assert NESTED_HITL_UNSUPPORTED in outputs["w_out"]["message"].get_text()


async def test_a_pause_in_the_parents_last_layer_pauses(tmp_path, store):
    write_flow(tmp_path, "child", hitl_payload())

    requests, outputs = await drive(graph_from(wrapper_payload("child", tmp_path, terminal=True)), store)

    assert len(requests) == 1
    assert outputs["runner"]["text"].get_text() == "out_approve:hello"


async def test_a_pause_in_the_childs_last_layer_pauses(tmp_path, store):
    write_flow(tmp_path, "child", agent_payload(terminal=True))

    requests, _ = await drive(graph_from(wrapper_payload("child", tmp_path)), store)

    # The child Agent is not an output vertex, so its answer does not reach the parent's output.
    assert [request["kind"] for request in requests] == ["tool_approval"]


async def test_a_child_inside_a_harness_candidate_refuses_before_it_runs(store):
    child_id, root_id = str(uuid4()), str(uuid4())
    candidate = build_candidate(
        root_id,
        [
            {"id": root_id, "name": "root", "data": payload([candidate_runner_node(child_id)], [])},
            {"id": child_id, "name": "child", "data": hitl_payload()},
        ],
    )
    graph = Graph.from_payload(candidate.definitions[root_id]["data"], flow_id=root_id, user_id="u1")
    candidate.bind(graph)
    graph.prepare()

    # Restore cannot look the child up in the candidate's definitions yet, so it must not pause.
    with pytest.raises(ComponentBuildError) as caught:
        await drive(graph, store)
    assert isinstance(caught.value.__cause__, NestedHITLUnsupportedError)
    assert str(caught.value.__cause__) == NESTED_HITL_UNSUPPORTED


@pytest.mark.parametrize("action_id", ["approve", "reject"])
async def test_nested_pause_keeps_a_child_agent_approval_state(action_id, tmp_path, store):
    write_flow(tmp_path, "child", agent_payload())
    child_run_ids = []

    async def keep_child_run_id(_request):
        child_run_ids.append(next(iter((await store.load_by_run_id("job-1")).child_checkpoints.values())).run_id)

    requests, outputs = await drive(
        graph_from(wrapper_payload("child", tmp_path)), store, action_id, on_pause=keep_child_run_id
    )

    (request,) = requests
    assert request["kind"] == "tool_approval"
    text = outputs["w_out"]["message"].get_text()
    # The resumed Agent read its saved approval: it ran the tool only when approved, and never restarted.
    assert text.startswith("c_out:done:")
    assert ("effect" in text) is (action_id == "approve")
    # The state belongs to the parent's job, apart from a parent Agent's state in the same job.
    (child_run_id,) = child_run_ids
    assert await store.load_blob("job-1", agent_state_kind(child_run_id, "agent")) is not None
    assert await store.load_blob(child_run_id, agent_state_kind(child_run_id, "agent")) is None


async def test_a_child_agent_in_a_loop_body_keeps_its_state_under_the_parent_job(tmp_path, store):
    marker = tmp_path / "marker.txt"
    marker.write_text("")
    quiet = QuietAgent(_id="step", tool_policy="ask")
    write_flow(tmp_path, "child", loop_body_payload(quiet, marker, into="input_value", out="response"))

    requests, _ = await drive(graph_from(wrapper_payload("child", tmp_path)), store)

    assert requests == []
    assert marker.read_text().split() == ["after-step", "loop-done"]
    # Retention and erasure delete approval state by job, so a loop iteration's Agent saves under the parent's.
    with sqlite3.connect(tmp_path / "checkpoints.sqlite") as conn:
        assert {job_id for (job_id,) in conn.execute("SELECT job_id FROM checkpoint_blobs")} == {"job-1"}


async def test_a_resumed_child_keeps_the_state_its_caller_attached(tmp_path, store):
    write_flow(tmp_path, "child", hitl_payload(approved=CallerState(_id="state")))

    _, outputs = await drive(graph_from(wrapper_payload("child", tmp_path, runner=StatefulRunFlow)), store)

    # CallerState runs only after the decision, so it reads the restored child.
    assert outputs["w_out"]["message"].get_text() == f"out_approve:run-flow|['{CHILD_ID}']|['extra-scope']|child"


async def test_a_child_changed_while_paused_refuses_to_resume(tmp_path, store):
    write_flow(tmp_path, "child", hitl_payload())

    async def edit_child(_request):
        write_flow(tmp_path, "child", hitl_payload(early=True))

    with pytest.raises(ComponentBuildError, match="changed while this run waited for a decision"):
        await drive(graph_from(wrapper_payload("child", tmp_path)), store, on_pause=edit_child)


def _two_pauses_in_one_layer(flows_dir: Path) -> dict:
    """Chat Input -> two Run Flows side by side, each running the Human Input flow."""
    write_flow(flows_dir, "level0", hitl_payload())
    runners = [
        NestedRunFlow(
            _id=f"runner_{n}", flow_name_selected="level0", flow_id_selected=CHILD_ID, flows_dir=str(flows_dir)
        )
        for n in ("a", "b")
    ]
    return payload(
        [node(ChatInput(_id="w_in", should_store_message=False)), *(node(r) for r in runners)],
        [edge("w_in", r._id, "message") for r in runners],
    )


async def test_two_pauses_in_one_layer_fail_instead_of_dropping_a_decision(tmp_path, store):
    with pytest.raises(ComponentBuildError, match="asked for a decision at the same time"):
        await drive(graph_from(_two_pauses_in_one_layer(tmp_path)), store)


async def test_two_pauses_in_one_layer_of_the_child_reach_the_parent_as_a_conflict(tmp_path, store):
    write_flow(tmp_path, "child", two_decisions_payload())

    with pytest.raises(ComponentBuildError, match="asked for a decision at the same time"):
        await drive(graph_from(wrapper_payload("child", tmp_path)), store)
