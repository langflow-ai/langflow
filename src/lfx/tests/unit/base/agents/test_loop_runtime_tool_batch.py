"""HarnessLoopRuntime's tool batch against the packaged Agent and create_agent.

Each test runs the same script both ways and compares what the model and the tools saw. The harness tests use the
real `AgentComponent._build_middleware` list, with the reviewed flows scripted by the `flows` fixture.
"""

from typing import Annotated

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import InjectedToolCallId, tool
from langgraph.types import Command
from lfx.base.agents.loop_runtime import RETURN_DIRECT, HarnessLoopRuntime, pending_tool_calls

from tests.unit.base.agents.loop_runtime_helpers import (
    answer,
    blocked_send_agent,
    both_paths,
    build,
    drive,
    echo,
    make_runtime,
    run_packaged,
    scripted_call,
)


def _tool_messages(messages):
    return [(m.name, m.status, m.content) for m in messages if isinstance(m, ToolMessage)]


async def test_block_all_tools_blocks_a_tool_that_asks_for_approval_like_the_packaged_agent():
    component, model, p_ran = blocked_send_agent()
    p_messages, _, _ = await run_packaged(component, model)
    component, model, r_ran = blocked_send_agent()

    r_messages = await drive(make_runtime(component, model), [HumanMessage("hi")])

    assert _tool_messages(r_messages) == _tool_messages(p_messages)
    assert _tool_messages(r_messages)[0][1] == "error"
    assert r_messages[-1].content == p_messages[-1].content == "done"
    assert r_ran == p_ran == []


@pytest.mark.usefixtures("flows")
async def test_a_permission_flow_that_rejects_a_tool_that_asks_for_approval_rejects_it_like_the_packaged_agent():
    def gated_delete():
        component, model, tools, effects = build()
        tools[1].metadata = {**(tools[1].metadata or {}), "approval_actions": ["approve", "reject"]}
        model.script = [[scripted_call("delete_file", {"path": "/etc/hosts"}, "d1")]]
        return component, model, effects

    component, model, p_effects = gated_delete()
    p_messages, _, _ = await run_packaged(component, model)
    component, model, r_effects = gated_delete()

    r_messages = await drive(make_runtime(component, model), [HumanMessage("Clean up.", id="h1")])

    assert _tool_messages(r_messages) == _tool_messages(p_messages)
    assert _tool_messages(r_messages) == [("delete_file", "error", "Permission flow: deletes are not allowed.")]
    assert r_effects == p_effects == []


@tool
def noted(tool_call_id: Annotated[str, InjectedToolCallId]) -> Command:
    """Answer with a Command that carries the tool's result and a note."""
    return Command(
        update={
            "flag": "set",
            "messages": [ToolMessage("tool result", tool_call_id=tool_call_id), AIMessage("note by the tool")],
        }
    )


async def test_every_message_of_a_tools_command_joins_the_history_in_order_like_create_agent():
    (p_model, _, p_messages), (r_model, _, r_messages) = await both_paths(
        lambda _log: [], tools=(noted,), script=[[scripted_call("noted", {}, "n1")]]
    )

    assert [m.content for m in r_messages] == [m.content for m in p_messages]
    assert [m.content for m in r_messages][2:4] == ["tool result", "note by the tool"]
    assert [[m.content for m in seen] for seen in r_model.seen] == [[m.content for m in seen] for seen in p_model.seen]


async def test_a_return_direct_turn_that_also_calls_an_unknown_tool_ends_the_run_like_create_agent():
    script = [[scripted_call("answer", {"text": "final"}, "a1"), scripted_call("provider_search", {"q": "x"}, "p1")]]

    (p_model, _, p_messages), (r_model, _, r_messages) = await both_paths(
        lambda _log: [], tools=(answer, echo), script=script
    )

    assert len(r_model.seen) == len(p_model.seen) == 1
    assert [m.content for m in r_messages] == [m.content for m in p_messages]


async def test_only_a_batch_that_ended_the_run_carries_the_mark():
    runtime = HarnessLoopRuntime(model=None, tools=[answer, echo], system_prompt=None, middleware=[])
    mixed = [scripted_call("answer", {"text": "a"}, "a1"), scripted_call("echo", {"text": "x"}, "e1")]

    results = await runtime.tool_calls([HumanMessage("hi"), AIMessage("", tool_calls=mixed)])

    assert not runtime.stopped
    assert [RETURN_DIRECT in m.response_metadata for m in results] == [False, False]

    (result,) = await runtime.tool_calls(
        [HumanMessage("hi"), AIMessage("", tool_calls=[scripted_call("answer", {"text": "b"}, "a2")])]
    )

    assert runtime.stopped
    assert result.response_metadata[RETURN_DIRECT] is True


def test_pending_tool_calls_are_the_calls_of_the_ai_message_that_ends_the_history():
    calls = [scripted_call("echo", {}, "c1")]
    asks = AIMessage("", tool_calls=calls)

    assert pending_tool_calls([HumanMessage("go"), asks]) == calls
    assert pending_tool_calls([HumanMessage("go"), asks, ToolMessage("done", tool_call_id="c1")]) == []
    assert pending_tool_calls([HumanMessage("go"), AIMessage("answer")]) == []
    assert pending_tool_calls([]) == []


def _plain_runtime():
    return HarnessLoopRuntime(model=None, tools=[echo], system_prompt=None, middleware=[])


async def test_a_history_that_does_not_end_in_tool_calls_runs_nothing():
    runtime = _plain_runtime()

    assert await runtime.tool_calls([HumanMessage("hi")]) == []
    assert await runtime.tool_calls([HumanMessage("hi"), AIMessage("done")]) == []
    assert await runtime.tool_calls([]) == []


@pytest.mark.parametrize("name", ["echo", "nope"])
async def test_the_ai_message_that_ends_the_history_names_the_calls(name):
    runtime = _plain_runtime()
    call = scripted_call(name, {"text": "x"}, "c1")

    (result,) = await runtime.tool_calls([HumanMessage("hi"), AIMessage("", tool_calls=[call])])

    assert result.tool_call_id == "c1"
    assert (result.status == "error") is (name == "nope")
