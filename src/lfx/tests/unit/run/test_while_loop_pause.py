"""The vertex that feeds a While Loop back may pause the loop's graph, and the decision resumes that iteration.

Chat Input -> While Loop, whose feedback vertex (Asks) asks for a decision, with a Last Row -> Marker branch beside
it, and Last Message -> Chat Output. Real graphs, driven by the CLI HITL driver over a SQLite store, so every pause
goes through a durable checkpoint and every resume restores the graph from it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from lfx.exceptions.component import ComponentBuildError
from lfx.graph.exceptions import LOOP_BODY_HITL_UNSUPPORTED, NestedHITLUnsupportedError

from tests.unit.run._pause_flows import (
    Marker,
    asking_while_loop_payload,
    drive,
    edge,
    graph_from,
    hitl_payload,
    nested_while_loop_payload,
    node,
    run_flow_feedback_payload,
    write_flow,
)

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.usefixtures("_allow_test_components")


@pytest.fixture
def marker(tmp_path) -> Path:
    path = tmp_path / "marker.txt"
    path.write_text("")
    return path


def answer(outputs: dict) -> str:
    return outputs["c_out"]["message"].text


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_the_feedback_vertex_pauses_the_loop_and_the_decision_resumes_its_iteration(decision, marker, store):
    requests, outputs = await drive(graph_from(asking_while_loop_payload(marker)), store, decision)

    (request,) = requests
    # The While Loop's prefix, the iteration's number, then the request of the vertex that asked.
    assert request["request_id"] == "wl:job-1:nested:0:asks:job-1"
    assert request["prompt"] == "Go on?"
    assert answer(outputs) == f"answer {decision}"
    # Asks ran before the pause and again with the decision. The iteration stopped at the pause, so the branch a
    # layer after Asks ran only in the resumed iteration.
    assert marker.read_text().split() == ["asks", "asks", "sibling"]


async def test_the_resumed_iteration_starts_from_what_the_feedback_vertex_fed_back(marker, store):
    requests, outputs = await drive(graph_from(asking_while_loop_payload(marker, answer_at=3, stamp=True)), store)

    # Stamp ran before Asks, so Asks fed back two rows when it asked. Resumed from those, Stamp adds a third and
    # Asks answers in the same iteration. Resumed from the While Loop's own one-row state, it would ask again.
    assert [r["request_id"] for r in requests] == ["wl:job-1:nested:0:asks:job-1"]
    assert answer(outputs) == "answer approve"


async def test_each_iteration_asks_with_its_own_request(marker, store):
    requests, outputs = await drive(graph_from(asking_while_loop_payload(marker, answer_at=2)), store)

    assert [r["request_id"] for r in requests] == [
        "wl:job-1:nested:0:asks:job-1",
        "wl:job-1:nested:1:asks:job-1",
    ]
    assert answer(outputs) == "answer approve"


async def test_an_iteration_that_paused_counts_toward_max_iterations(marker, store):
    with pytest.raises(ComponentBuildError, match=r"Max Iterations \(2\)"):
        await drive(graph_from(asking_while_loop_payload(marker, answer_at=99, max_iterations=2)), store)

    # Two iterations, each asked and then run with its decision, and no third one.
    assert marker.read_text().split().count("asks") == 4


async def test_a_run_that_cannot_pause_refuses_the_feedback_vertex(marker):
    graph = graph_from(asking_while_loop_payload(marker))

    with pytest.raises(ComponentBuildError) as caught:
        async for _ in graph.async_start(inputs=[{"input_value": "hello"}]):
            pass

    assert LOOP_BODY_HITL_UNSUPPORTED in str(caught.value)
    assert "sibling" not in marker.read_text()


async def test_an_inner_while_loop_that_feeds_the_outer_one_back_does_not_carry_its_bodys_pause(marker, store):
    # The outer iteration builds only the inner loop's body, not the Done output that feeds the outer loop back, so
    # it cannot keep the state an inner pause resumes from. The inner body's ask is refused like any loop body's.
    with pytest.raises(ComponentBuildError) as caught:
        await drive(graph_from(nested_while_loop_payload(marker)), store)

    assert LOOP_BODY_HITL_UNSUPPORTED in str(caught.value)


async def test_a_run_flow_that_feeds_the_loop_back_refuses_a_child_that_would_pause_before_it_runs(
    tmp_path, marker, store
):
    # The iteration carries the Run Flow's pause, but it keeps no checkpoint, so it cannot hold the child's state.
    child = hitl_payload()
    child["nodes"].append(node(Marker(_id="child_ran", path=str(marker), tag="child")))
    child["edges"].append(edge("c_in", "child_ran", "message"))
    write_flow(tmp_path, "child", child)

    with pytest.raises(ComponentBuildError) as caught:
        await drive(graph_from(run_flow_feedback_payload("child", tmp_path)), store)

    # The While Loop's error wraps the Run Flow's, which wraps the refusal: the loop body's, not the one that asks
    # for a parent run that can pause.
    assert isinstance(caught.value.__cause__.__cause__, NestedHITLUnsupportedError)
    assert LOOP_BODY_HITL_UNSUPPORTED in str(caught.value)
    # The Run Flow feeds the loop back and the run can pause, so the refusal has to say why its child still cannot.
    assert "a flow that it runs (Run Flow) cannot" in str(caught.value)
    assert marker.read_text() == ""
