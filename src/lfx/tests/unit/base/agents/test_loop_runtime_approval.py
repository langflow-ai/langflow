"""HarnessLoopRuntime pauses a tool batch the caller names when it has savers, and refuses one it cannot pause.

Real middleware (the Agent's ToolApprovalMiddleware and a real Permission flow) and real LangGraph savers, built by
the Agent's job saver (`job_saver`) over one store. The runtime takes any saver per batch name, so the kind here is
the test's own. A runtime per run, as the Agent builds one per run, so every resume is a runtime that starts with no
bookkeeping.
"""

import asyncio
import gc
import re

import pytest
from langchain.agents.middleware import ModelCallLimitMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from lfx.base.agents.loop_runtime import LOOP_APPROVAL_UNSUPPORTED, BatchPause, HarnessLoopRuntime, ToolCallsPaused
from lfx.components.models_and_agents.agent_helpers.permission_middleware import ToolApprovalMiddleware
from lfx.components.models_and_agents.agent_helpers.tool_approval import job_saver
from lfx.graph.checkpoint.store import InMemoryCheckpointStore
from lfx.graph.exceptions import NestedHITLUnsupportedError

from tests.unit.base.agents.loop_runtime_helpers import (
    ScriptedModel,
    SeesAtFinish,
    blocked_send_agent,
    build,
    drive,
    human_turn,
    make_runtime,
    run_packaged,
    scripted_call,
)
from tests.unit.components.models_and_agents.agent_helpers.test_permission_flows import source

REFUSAL = re.escape(LOOP_APPROVAL_UNSUPPORTED)


def savers(store):
    """One saver per batch in one job."""
    return lambda name: job_saver("job-1", "run-1", f"batch:{name}", store, resume=True)


def approve(interrupt) -> dict:
    return {"decisions": [{"type": "approve"}], "reviewed_action": interrupt.value["action_requests"][0]}


def reject(interrupt) -> dict:
    return {
        "decisions": [{"type": "reject", "message": "no"}],
        "reviewed_action": interrupt.value["action_requests"][0],
    }


def ask() -> ToolApprovalMiddleware:
    return ToolApprovalMiddleware({"wipe": {"allowed_decisions": ["approve", "reject"]}}, policy="ask")


def wipe_and_note(ran: list):
    @tool
    def wipe(path: str) -> str:
        """Delete things."""
        ran.append(path)
        return f"wiped {path}"

    @tool
    def note(text: str) -> str:
        """Write a note."""
        ran.append(text)
        return "noted"

    return [note, wipe]


@pytest.mark.parametrize(("with_savers", "named"), [(False, True), (True, False)], ids=["no-savers", "unnamed"])
async def test_a_gated_call_is_refused_before_any_call_runs_when_its_batch_cannot_pause(with_savers, named):
    ran: list = []
    runtime = HarnessLoopRuntime(
        model=None,
        tools=wipe_and_note(ran),
        system_prompt=None,
        middleware=[ask()],
        savers=savers(InMemoryCheckpointStore()) if with_savers else None,
    )
    calls = [scripted_call("note", {"text": "first"}, "n1"), scripted_call("wipe", {"path": "/"}, "w1")]
    pause = BatchPause("b1", approve) if named else None

    with pytest.raises(NestedHITLUnsupportedError, match=REFUSAL):
        await runtime.tool_calls([HumanMessage("hi"), AIMessage("", tool_calls=calls)], pause=pause)

    assert ran == []


def _tool_messages(messages) -> list[tuple]:
    return [(m.name, m.status, m.content) for m in messages if isinstance(m, ToolMessage)]


async def test_block_all_tools_blocks_a_tool_that_asks_for_approval_in_a_batch_that_can_pause():
    component, model, p_ran = blocked_send_agent()
    p_messages, _, _ = await run_packaged(component, model)
    component, model, r_ran = blocked_send_agent()
    runtime = HarnessLoopRuntime(
        model=model,
        tools=component.tools,
        system_prompt=component.system_prompt,
        middleware=component._build_middleware(model),
        savers=savers(InMemoryCheckpointStore()),
    )
    messages = await runtime.model_call([HumanMessage("hi")])

    # Nothing gates the tool under "Block all tools", so the batch does not pause and the block answers the call.
    results = await runtime.tool_calls(messages, pause=BatchPause("b1", approve))

    assert _tool_messages(results) == _tool_messages(p_messages)
    assert r_ran == p_ran == []


@pytest.mark.usefixtures("flows")
async def test_a_permission_flow_that_rejects_answers_in_a_batch_that_can_pause_like_the_packaged_agent():
    def gated_delete():
        component, model, tools, effects = build()
        tools[1].metadata = {**(tools[1].metadata or {}), "approval_actions": ["approve", "reject"]}
        model.script = [[scripted_call("delete_file", {"path": "/etc/hosts"}, "d1")]]
        return component, model, effects

    component, model, p_effects = gated_delete()
    p_messages, _, _ = await run_packaged(component, model)
    component, model, r_effects = gated_delete()
    runtime = HarnessLoopRuntime(
        model=model,
        tools=component.tools,
        system_prompt=component.system_prompt,
        middleware=component._build_middleware(model),
        savers=savers(InMemoryCheckpointStore()),
    )

    r_messages = await drive(runtime, [HumanMessage("Clean up.", id="h1")])

    assert _tool_messages(r_messages) == _tool_messages(p_messages)
    assert _tool_messages(r_messages) == [("delete_file", "error", "Permission flow: deletes are not allowed.")]
    assert r_effects == p_effects == []


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_a_runtime_rebuilt_after_a_pause_resumes_the_batch_with_the_bookkeeping_before_it(decision):
    store, ran, watcher = InMemoryCheckpointStore(), [], SeesAtFinish()

    def runtime():
        return HarnessLoopRuntime(
            model=ScriptedModel(script=[[scripted_call("wipe", {"path": "/"}, "w1")]] * 2),
            tools=wipe_and_note(ran),
            system_prompt="s",
            middleware=[ModelCallLimitMiddleware(run_limit=1), ask(), watcher],
            savers=savers(store),
        )

    before = runtime()
    messages = await before.model_call([HumanMessage("hi")])
    with pytest.raises(ToolCallsPaused) as paused:
        await before.tool_calls(messages, pause=BatchPause("b1", approve))
    assert paused.value.interrupt.value["action_requests"][0]["name"] == "wipe"
    assert ran == []

    after = runtime()
    answer = approve if decision == "approve" else reject
    (result,) = await after.tool_calls(messages, pause=BatchPause("b1", answer))
    last = await after.model_call([*messages, result])
    await after.finish()

    assert ran == (["/"] if decision == "approve" else [])
    assert result.status == ("success" if decision == "approve" else "error")
    # The model call made before the pause counts toward the limit of one, so the run ends instead of asking again.
    assert after.stopped
    assert "limit" in last[-1].content.lower()
    assert watcher.seen == [["hi", "", result.content, last[-1].content]]


async def test_two_calls_that_ask_wait_in_turn_and_each_runs_once():
    store, ran, asked, answered = InMemoryCheckpointStore(), [], [], set()
    calls = [scripted_call("wipe", {"path": "/a"}, "w1"), scripted_call("wipe", {"path": "/b"}, "w2")]
    messages = [HumanMessage("hi"), AIMessage("", tool_calls=calls)]

    def answer(interrupt):
        return approve(interrupt) if interrupt.id in answered else None

    results = None
    for _ in range(3):
        runtime = HarnessLoopRuntime(
            model=None, tools=wipe_and_note(ran), system_prompt=None, middleware=[ask()], savers=savers(store)
        )
        try:
            results = await runtime.tool_calls(messages, pause=BatchPause("b1", answer))
            break
        except ToolCallsPaused as paused:
            asked.append(paused.interrupt.value["action_requests"][0]["tool_call_id"])
            answered.add(paused.interrupt.id)

    assert asked == ["w1", "w2"]
    assert ran == ["/a", "/b"]
    assert [m.tool_call_id for m in results] == ["w1", "w2"]


async def test_two_calls_that_ask_leave_no_unretrieved_interrupt_behind():
    unretrieved: list = []
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: unretrieved.append(context["message"]))
    calls = [scripted_call("wipe", {"path": "/a"}, "w1"), scripted_call("wipe", {"path": "/b"}, "w2")]
    runtime = HarnessLoopRuntime(
        model=None,
        tools=wipe_and_note([]),
        system_prompt=None,
        middleware=[ask()],
        savers=savers(InMemoryCheckpointStore()),
    )
    try:
        with pytest.raises(ToolCallsPaused):
            await runtime.tool_calls(
                [HumanMessage("hi"), AIMessage("", tool_calls=calls)], pause=BatchPause("b1", approve)
            )
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(previous)

    assert unretrieved == []


async def test_an_answer_of_none_asks_again_for_the_same_interrupt_and_runs_nothing():
    store, ran = InMemoryCheckpointStore(), []
    call = scripted_call("wipe", {"path": "/"}, "w1")
    messages = [HumanMessage("hi"), AIMessage("", tool_calls=[call])]
    asked = []
    for _ in range(2):
        runtime = HarnessLoopRuntime(
            model=None, tools=wipe_and_note(ran), system_prompt=None, middleware=[ask()], savers=savers(store)
        )
        with pytest.raises(ToolCallsPaused) as paused:
            await runtime.tool_calls(messages, pause=BatchPause("b1", lambda _interrupt: None))
        asked.append(paused.value.interrupt.id)

    assert asked[0] == asked[1]
    assert ran == []


async def test_a_permission_flow_that_asks_pauses_the_batch_and_each_call_runs_once(tmp_path):
    binding, _, _ = source(tmp_path, action="ask")
    component, model, _, effects = build(harness=False, permission_binding=binding.model_dump_json())
    component._user_id = "test-user"
    component._vertex.graph.context = {"project_dir": str(tmp_path)}
    store = InMemoryCheckpointStore()
    messages = await make_runtime(component, model).model_call(human_turn())
    asked, results = [], None

    for _ in range(3):
        runtime = HarnessLoopRuntime(
            model=model,
            tools=component.tools,
            system_prompt=component.system_prompt,
            middleware=component._build_middleware(model),
            savers=savers(store),
        )
        try:
            results = await runtime.tool_calls(messages, pause=BatchPause("b1", approve))
            break
        except ToolCallsPaused as paused:
            asked.append(paused.interrupt.value["action_requests"][0]["name"])

    assert sorted(asked) == ["delete_file", "search"]
    assert effects == [("search", "cats"), ("delete_file", "/etc/hosts")]
    assert [m.tool_call_id for m in results] == ["c1", "c2"]


async def test_a_permission_flow_that_asks_in_a_batch_that_cannot_pause_fails_with_the_refusal(tmp_path):
    binding, _, _ = source(tmp_path, action="ask")
    component, model, _, effects = build(harness=False, permission_binding=binding.model_dump_json())
    component._user_id = "test-user"
    component._vertex.graph.context = {"project_dir": str(tmp_path)}
    runtime = make_runtime(component, model)
    messages = await runtime.model_call(human_turn())

    # Only the call shows it asks, and it fails with the text the up-front refusal gives.
    with pytest.raises(NestedHITLUnsupportedError, match=REFUSAL):
        await runtime.tool_calls(messages)

    assert effects == []
