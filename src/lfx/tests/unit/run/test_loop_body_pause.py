"""A Human Input or an asking Agent in a Loop or While Loop body refuses, instead of running its branch undecided.

Nothing suspends a loop iteration, so the refusal comes before any later step runs, and a nested
flow's refusal keeps its type through Run Flow. A While Loop carries only the decision of the vertex that
feeds back, so a step before that vertex refuses too. Real graphs, driven by the CLI HITL driver over a SQLite store.
"""

from __future__ import annotations

import pytest
from lfx.components.flow_controls.human_input import HumanInput
from lfx.exceptions.component import ComponentBuildError
from lfx.graph.exceptions import LOOP_BODY_HITL_UNSUPPORTED, NestedHITLUnsupportedError

from tests.unit.run._pause_flows import (
    ScriptedAgent,
    drive,
    graph_from,
    loop_body_payload,
    while_body_payload,
    wrapper_payload,
    write_flow,
)

pytestmark = pytest.mark.usefixtures("_allow_test_components")

# The step that asks, and the handles it takes the row's message on and passes it on from.
STEPS = [
    pytest.param(lambda: HumanInput(_id="step"), "prompt", "branch_approve", id="human_input"),
    pytest.param(lambda: ScriptedAgent(_id="step", tool_policy="ask"), "input_value", "response", id="agent"),
]


async def _refusal(graph, store) -> tuple[ComponentBuildError, list[dict]]:
    requests: list[dict] = []

    async def keep(request: dict) -> None:
        requests.append(request)

    with pytest.raises(ComponentBuildError) as caught:
        await drive(graph, store, on_pause=keep)
    return caught.value, requests


@pytest.mark.parametrize("body", [loop_body_payload, while_body_payload], ids=["loop", "while_loop"])
@pytest.mark.parametrize(("asking", "into", "out"), STEPS)
async def test_a_decision_in_a_loop_body_refuses_before_any_later_step_runs(asking, into, out, body, tmp_path, store):
    marker = tmp_path / "marker.txt"
    marker.write_text("")

    error, requests = await _refusal(graph_from(body(asking(), marker, into=into, out=out)), store)

    assert LOOP_BODY_HITL_UNSUPPORTED in str(error)
    assert requests == []
    assert marker.read_text() == ""


@pytest.mark.parametrize(("asking", "into", "out"), STEPS)
async def test_a_decision_in_a_loop_body_of_a_nested_flow_refuses(asking, into, out, tmp_path, store):
    marker = tmp_path / "marker.txt"
    marker.write_text("")
    write_flow(tmp_path, "child", loop_body_payload(asking(), marker, into=into, out=out))

    error, requests = await _refusal(graph_from(wrapper_payload("child", tmp_path)), store)

    # The child runs with checkpointing on, so the refusal comes from the Loop body and must reach the parent.
    assert isinstance(error.__cause__, NestedHITLUnsupportedError)
    assert LOOP_BODY_HITL_UNSUPPORTED in str(error)
    assert requests == []
    assert marker.read_text() == ""
