"""A tool approval pauses a loop graph (While Loop <-> Agent Step / Execute Tool) and its decision resumes it.

The graph runs under a harness runtime whose "ask" policy gates `send_email`, with the Agent's batch savers. Each
run gets a fresh runtime, as the Agent builds one per run. A pause goes through a durable checkpoint in a SQLite
store, and a resume restores the graph from it as the lfx CLI and A2A do (`resume_graph_with_decision`). The Agent
runs its loop flow the same way, nested under its own graph; the v2 API tests cover that path end to end.
"""

import re
from types import SimpleNamespace

import pytest
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool
from lfx.base.agents.loop_rows import HARNESS_LOOP_KEY, messages_to_rows
from lfx.base.agents.loop_runtime import LOOP_APPROVAL_UNSUPPORTED, HarnessLoopRuntime
from lfx.components.flow_controls.while_loop import WhileLoopComponent
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.components.models_and_agents import AgentStepComponent, ExecuteToolComponent
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.components.models_and_agents.agent_helpers.permission_middleware import ToolApprovalMiddleware
from lfx.custom import Component
from lfx.graph import Graph
from lfx.graph.checkpoint.resume import resume_graph_with_decision
from lfx.graph.checkpoint.store import set_default_checkpoint_store
from lfx.graph.exceptions import GraphPausedException
from lfx.io import Output
from lfx.schema.dataframe import DataFrame
from lfx.services.durable.sqlite_checkpoints import SqliteCheckpointStore

from tests.unit.components.models_and_agents.test_agent_blocks import LoopModel, PassRows

SETTINGS = {"tool_name": "send_email", "tool_args": {"to": "ceo@example.com"}}
REFUSAL = re.escape(LOOP_APPROVAL_UNSUPPORTED)


class Finish(AgentMiddleware):
    """Records the history the after-agent hooks see, as the Agent's `finish()` runs them."""

    def __init__(self, seen: list):
        super().__init__()
        self.seen = seen

    async def aafter_agent(self, state, runtime):  # noqa: ARG002
        self.seen.append(list(state["messages"]))


class TwoCalls(LoopModel):
    """Asks for `calls` in one message, then answers."""

    calls: list = []

    def _reply(self, messages) -> AIMessage:
        self.seen.append([type(m).__name__ for m in messages])
        if any(isinstance(m, ToolMessage) for m in messages):
            return AIMessage(content=self.answer)
        return AIMessage(content="", tool_calls=[{**call, "id": f"call_{i}"} for i, call in enumerate(self.calls)])


class AskedHistory(Component):
    """A history that already ends in a tool call, from an AI message with no id, as a stored chat can have it."""

    display_name = "Asked History"
    outputs = [Output(display_name="Rows", name="rows", method="make")]

    def make(self) -> DataFrame:
        call = {"name": "send_email", "args": {"to": "ceo@example.com"}, "id": "call_saved"}
        return DataFrame(messages_to_rows([HumanMessage("hi"), AIMessage(content="", tool_calls=[call])]))


EMAILS = [{"name": "send_email", "args": {"to": to}} for to in ("a@x.org", "b@x.org")]


def payload(max_iterations=5, *, relay=False, asked=False) -> dict:
    """Chat Input -> While Loop <-> Agent Step / Execute Tool [-> Pass Rows], Last Message -> Chat Output.

    `asked` starts the loop from Asked History instead of the Chat Input.
    """
    if asked:
        start = AskedHistory(_id="AskedHistory-ah001")
        state = start.make
    else:
        start = ChatInput(_id="ChatInput-ci001")
        start.set(input_value="hi", should_store_message=False)
        state = start.message_response
    loop = WhileLoopComponent(_id="WhileLoopComponent-wl001")
    loop.set(input_value=state, max_iterations=max_iterations)
    step = AgentStepComponent(_id="AgentStepComponent-as001")
    step.set(messages=loop.loop_output)
    execute = ExecuteToolComponent(_id="ExecuteToolComponent-et001")
    execute.set(messages=step.get_history)
    if relay:
        rows = PassRows(_id="PassRows-pr001")
        rows.set(rows=execute.execute_tools)
        loop.set(loop=rows.pass_rows)
    else:
        loop.set(loop=execute.execute_tools)
    chat_output = ChatOutput(_id="ChatOutput-co001")
    chat_output.set(input_value=loop.last_message_output, should_store_message=False)
    return Graph(start, chat_output).dump()["data"]


async def drive(tmp_path, model, decide, *, request_id=None, ran=None, requests=None, **payload_kwargs):
    """Run to the end, answering each pause with `decide(request)`, then finish the run as the Agent does.

    Returns (requests, what ran, graph, the history the after-agent hooks saw). `request_id(request)` picks the
    id the decision is injected under, the pending request's by default. `ran` collects what the tools ran, and
    `requests` the requests, for a run that fails.
    """
    store = SqliteCheckpointStore(tmp_path / "checkpoints.sqlite")
    ran = [] if ran is None else ran
    requests = [] if requests is None else requests

    async def send_email(to: str) -> str:
        """Send an email."""
        ran.append(to)
        return f"sent to {to}"

    async def note(text: str) -> str:
        """Write a note."""
        ran.append(text)
        return "noted"

    tools = [
        StructuredTool.from_function(coroutine=send_email, name="send_email", description="Send an email"),
        StructuredTool.from_function(coroutine=note, name="note", description="Write a note"),
    ]
    # The Agent whose loop flow this is builds the batch savers, over the blob store it resolves then.
    agent = AgentComponent(_id="agent")
    agent.set(tools=tools, tool_policy="ask")
    agent._vertex = SimpleNamespace(graph=SimpleNamespace(run_id="job-1", job_id="job-1"))
    set_default_checkpoint_store(store)
    try:
        savers = agent._loop_batch_savers()
    finally:
        set_default_checkpoint_store(None)
    finished = []
    graph = Graph.from_payload(payload(**payload_kwargs), flow_id="loop-flow")
    graph.checkpointing_enabled, graph.checkpoint_store = True, store
    graph.prepare()
    graph.set_run_id("job-1")
    for _ in range(6):
        runtime = HarnessLoopRuntime(
            model=model,
            tools=tools,
            system_prompt="be brief",
            middleware=[
                ToolApprovalMiddleware({"send_email": {"allowed_decisions": ["approve", "reject"]}}, policy="ask"),
                Finish(finished),
            ],
            savers=savers,
        )
        graph.context[HARNESS_LOOP_KEY] = runtime
        try:
            await graph.process(fallback_to_env_vars=False)
        except GraphPausedException as exc:
            requests.append(exc.data)
            checkpoint = await store.load(exc.checkpoint_id)
            injected = request_id(exc.data) if request_id else exc.data["request_id"]
            graph = resume_graph_with_decision(checkpoint, store, injected, decide(exc.data))
            continue
        await runtime.finish()
        (history,) = finished
        return requests, ran, graph, history
    raise AssertionError(requests)


def answer(graph) -> str:
    return graph.get_vertex("WhileLoopComponent-wl001").results["last_message"].text


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_a_call_that_needs_approval_pauses_the_loop_and_resumes_with_the_decision(tmp_path, decision):
    model = LoopModel(**SETTINGS)

    requests, ran, graph, history = await drive(tmp_path, model, lambda _: {"action_id": decision})

    (request,) = requests
    assert request["kind"] == "tool_approval"
    assert request["request_id"].startswith("WhileLoopComponent-wl001:job-1:nested:0:ExecuteToolComponent-et001:")
    assert [(a["name"], a["args"]) for a in request["action_requests"]] == [("send_email", {"to": "ceo@example.com"})]
    assert request["allowed_decisions"] == ["approve", "reject"]
    assert ran == (["ceo@example.com"] if decision == "approve" else [])
    # The model was asked once before the pause and once after the tool result, never again for the same call.
    assert model.seen == [
        ["SystemMessage", "HumanMessage"],
        ["SystemMessage", "HumanMessage", "AIMessage", "ToolMessage"],
    ]
    assert answer(graph) == "Final answer."
    result = history[2]
    assert (result.status, "sent to" in result.content) == (
        ("success", True) if decision == "approve" else ("error", False)
    )
    assert [type(m).__name__ for m in history] == ["HumanMessage", "AIMessage", "ToolMessage", "AIMessage"]


async def test_two_calls_that_need_approval_ask_in_turn_and_each_runs_once(tmp_path):
    requests, ran, _, history = await drive(tmp_path, TwoCalls(calls=EMAILS), lambda _: {"action_id": "approve"})

    assert [r["action_requests"][0]["tool_call_id"] for r in requests] == ["call_0", "call_1"]
    assert len({r["request_id"] for r in requests}) == 2
    assert ran == ["a@x.org", "b@x.org"]
    assert [m.tool_call_id for m in history if isinstance(m, ToolMessage)] == ["call_0", "call_1"]


async def test_a_decision_for_another_request_asks_again_and_does_not_run_the_tool(tmp_path):
    model, injected = LoopModel(**SETTINGS), []

    def stale_first(request):
        # The first answer names an interrupt that is not pending, as a stale card would.
        pending = request["request_id"]
        injected.append(pending if injected else pending.rsplit(":", 1)[0] + ":stale")
        return injected[-1]

    requests, ran, _, _ = await drive(tmp_path, model, lambda _: {"action_id": "approve"}, request_id=stale_first)

    assert len(requests) == 2
    assert requests[1] == requests[0]  # the same card, for the same interrupt
    assert ran == ["ceo@example.com"]  # only the matching decision ran it
    assert len(model.seen) == 2


async def test_a_resumed_iteration_keeps_its_number_toward_max_iterations(tmp_path):
    model, requests, ran = LoopModel(always_call=True, **SETTINGS), [], []

    with pytest.raises(Exception, match=r"Max Iterations \(2\)"):
        await drive(tmp_path, model, lambda _: {"action_id": "approve"}, max_iterations=2, requests=requests, ran=ran)

    assert len(requests) == len(ran) == len(model.seen) == 2
    assert [r["request_id"].split(":nested:")[1].split(":")[0] for r in requests] == ["0", "1"]


async def test_an_execute_tool_whose_pause_the_loop_cannot_carry_refuses_before_any_call_runs(tmp_path):
    calls, ran = [{"name": "note", "args": {"text": "first"}}, EMAILS[0]], []

    # Execute Tool does not feed the While Loop back here, so its iteration cannot carry its pause.
    with pytest.raises(Exception, match=REFUSAL):
        await drive(tmp_path, TwoCalls(calls=calls), lambda _: {"action_id": "approve"}, relay=True, ran=ran)

    assert ran == []  # not even the call that needs no approval


async def test_an_ai_message_without_an_id_still_names_its_batch(tmp_path):
    model = LoopModel(**SETTINGS)

    requests, ran, graph, _ = await drive(tmp_path, model, lambda _: {"action_id": "approve"}, asked=True)

    # The history asked for the call before the model ran, so the model only sees the tool result.
    assert len(requests) == 1
    assert ran == ["ceo@example.com"]
    assert model.seen == [["SystemMessage", "HumanMessage", "AIMessage", "ToolMessage"]]
    assert answer(graph) == "Final answer."
