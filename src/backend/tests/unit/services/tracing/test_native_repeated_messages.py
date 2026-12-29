"""The native trace doesn't repeat an agent's messages in each step. Only the model isn't real."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from langchain.agents import AgentState, create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langflow.serialization.serialization import serialize
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.traces.model import SpanTable, SpanType
from langflow.services.tracing.native import NativeTracer
from langflow.services.tracing.schema import Log
from langflow.services.tracing.span_sorting import leave_out_repeated_messages
from langgraph.checkpoint.memory import InMemorySaver
from lfx.base.agents.callback import AgentAsyncHandler
from lfx.services.deps import session_scope
from sqlmodel import select

QUESTION = {"messages": [("user", "Count.")]}


class OfflineModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):  # noqa: ARG002
        return self


@tool
def count(start: int) -> str:
    """Count."""
    return f"counted to {start + 1}"


class Visits(AgentState):
    visits: int


class CountVisits(AgentMiddleware):
    state_schema = Visits

    def before_model(self, state, runtime):  # noqa: ARG002
        return {"visits": state.get("visits", 0) + 1}


class EditQuestion(AgentMiddleware):
    """Change the first message after the tool call."""

    def before_model(self, state, runtime):  # noqa: ARG002
        question, *rest = state["messages"]
        return {"messages": [HumanMessage("Count again.", id=question.id)]} if rest else None


class StepInputs(BaseCallbackHandler):
    """What LangChain hands to each step, recorded without the tracer."""

    def __init__(self):
        self.all = []

    def on_chain_start(self, serialized, inputs, **kwargs):  # noqa: ARG002
        self.all.append(serialize(inputs))


def _agent(*middleware: AgentMiddleware, **options):
    """An agent that calls the tool once, then answers. In a second run it only answers."""
    call = {"id": "call-1", "name": "count", "args": {"start": 1}}
    model = OfflineModel(responses=[AIMessage("", tool_calls=[call]), AIMessage("done"), AIMessage("yes")])
    return create_agent(model, tools=[count], middleware=middleware, **options)


async def _run_and_save(agent, *, runs=1, **config):
    """Run the agent as a component does and save the trace.

    Returns the inputs of the steps, as LangChain gave them, as their spans have them, and as the agent's log has them.
    """
    flow_id = uuid4()
    async with session_scope() as session:
        session.add(Flow(id=flow_id, name="Agent"))
    tracer = NativeTracer("Agent", "chain", "project", uuid4(), flow_id=str(flow_id))
    tracer.add_trace("Agent-1", "Agent", "agent", {})
    given, logs = StepInputs(), []
    log = AgentAsyncHandler(lambda message, name=None: logs.append(Log(name=name, message=message, type="object")))
    for _ in range(runs):
        await agent.ainvoke(QUESTION, config={"callbacks": [given, log, tracer.get_langchain_callback()], **config})
        await asyncio.sleep(0.02)  # The next run has to start later, also with a coarse clock.
    tracer.end_trace("Agent-1", "Agent", logs=logs)
    await tracer._flush_to_database()

    async with session_scope() as session:
        saved = select(SpanTable).where(SpanTable.trace_id == tracer.trace_id).order_by(SpanTable.start_time)
        spans = (await session.exec(saved)).all()
    [component] = [span for span in spans if span.span_type == SpanType.AGENT]
    starts = [log["message"] for log in component.outputs["logs"] if log["message"]["type"] == "chain_start"]
    return (
        given.all,
        [(span.parent_span_id, span.inputs) for span in spans if span.span_type == SpanType.CHAIN],
        [(start["parent_run_id"], start["inputs"]) for start in starts],
    )


def _message_counts(steps):
    """How many messages each step left out, and how many it has. A tool's step has no messages."""
    return [(i.get("messages_in_earlier_steps", 0), len(i["messages"])) for _, i in steps if isinstance(i, dict)]


def _complete(steps):
    """Put back what each step left out, as docs/features/agent-messages-in-traces.md says."""
    messages, completed = {}, []
    for graph, inputs in steps:
        state = inputs
        if isinstance(inputs, dict):
            earlier = messages.get(graph, [])
            if inputs.get("messages_in_earlier_steps") == len(earlier):
                state = {**inputs, "messages": earlier + inputs["messages"]}
                del state["messages_in_earlier_steps"]
            messages[graph] = state["messages"]
        completed.append(state)
    return completed


@pytest.mark.usefixtures("client")
@pytest.mark.parametrize(
    ("middleware", "counts"),
    [
        # The agent itself, then the middleware and the model, before and after the two messages of the tool call.
        pytest.param(CountVisits(), [(0, 1), (0, 1), (1, 0), (1, 2), (3, 0)], id="only new messages"),
        # The model's second step has a changed question, so it has nothing in common with the step before.
        pytest.param(EditQuestion(), [(0, 1), (0, 1), (1, 0), (1, 2), (0, 3)], id="changed messages again"),
    ],
)
async def test_should_save_only_new_messages_and_lose_none(middleware, counts):
    given, steps, logged = await _run_and_save(_agent(middleware))

    assert _message_counts(steps) == _message_counts(logged) == counts
    assert _complete(steps) == _complete(logged) == given


@pytest.mark.usefixtures("client")
async def test_should_save_the_whole_conversation_that_a_run_continues():
    agent = _agent(checkpointer=InMemorySaver())
    given, steps, logged = await _run_and_save(agent, runs=2, configurable={"thread_id": "one"})

    # The second run gets one new question and has the four messages of the first run from its memory.
    assert _message_counts(steps) == _message_counts(logged) == [(0, 1), (0, 1), (1, 2), (0, 1), (0, 5)]
    assert _complete(steps) == _complete(logged) == given


def _span(start, *, parent=None, span_id=None, **fields):
    time = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=start)
    span = {
        "span_source": "langchain",
        "span_type": SpanType.CHAIN,
        "inputs": {"messages": ["a", "b"]},
        "outputs": None,
        "start_time": time,
        "end_time": time + timedelta(seconds=1),
        **fields,
    }
    return span, span_id or uuid4(), parent


def test_should_only_leave_out_what_the_step_before_in_the_same_graph_has():
    component, graph = uuid4(), uuid4()
    spans = [
        _span(3, parent=graph),  # Two parallel steps. This one started last and ended first.
        _span(2, parent=graph),
        _span(4, parent=graph, span_type=SpanType.LLM),
        _span(5, parent=graph, span_type=SpanType.LLM),
        _span(1, parent=component, span_id=graph),
        _span(6, parent=component),  # Another graph in the same component.
        _span(7),  # Steps of a stopped graph, which has no span.
        _span(8),
        _span(0, span_id=component, span_source="component"),
    ]
    before = deepcopy(spans)

    saved = leave_out_repeated_messages(spans)

    shortened = {**before[0][0], "inputs": {"messages_in_earlier_steps": 2, "messages": []}}
    assert saved == [(shortened, *before[0][1:]), *before[1:]]
    assert spans == before


@pytest.mark.parametrize(
    "whole",
    [
        pytest.param({"messages": [True]}, id="only the type changed"),
        pytest.param({"messages": [1, 2], "messages_in_earlier_steps": 5}, id="has its own count"),
    ],
)
def test_should_save_a_whole_step_and_continue_from_it(whole):
    graph, first, last = uuid4(), {"messages": [1]}, {"messages": [*whole["messages"], "new"]}
    steps = [_span(n, parent=graph, inputs=inputs) for n, inputs in enumerate([first, whole, last], 1)]

    _, *saved = leave_out_repeated_messages([_span(0, span_id=graph), *steps])

    shortened = {"messages_in_earlier_steps": len(whole["messages"]), "messages": ["new"]}
    assert [span["inputs"] for span, _, _ in saved] == [first, whole, shortened]
    assert _complete([(graph, span["inputs"]) for span, _, _ in saved]) == [first, whole, last]


def test_should_keep_the_order_of_steps_that_started_at_the_same_time():
    graph = uuid4()
    states = [{"messages": ["a"]}, {"messages": ["a", "b"]}, {"messages": ["a", "b", "c"]}]
    others = [_span(0, span_id=graph), _span(0, parent=graph, span_type=SpanType.LLM)]
    time = others[0][0]["start_time"]
    steps = [_span(0, parent=graph, inputs=state, end_time=time) for state in states]

    saved = leave_out_repeated_messages([*others, *steps])

    assert saved[:2] == others
    times = [time + timedelta(microseconds=n) for n in range(3)]
    assert [(span["start_time"], span["end_time"]) for span, _, _ in saved[2:]] == [(t, t) for t in times]
    assert _complete([(graph, span["inputs"]) for span, _, _ in saved[2:]]) == states


def test_should_only_shorten_the_starts_of_steps_in_a_log():
    # A component can log anything.
    step = {"type": "chain_start", "parent_run_id": "run", "inputs": {"messages": ["a"]}}
    messages = [
        step,
        "text",
        {"type": "chain_start"},
        {**step, "type": "note"},
        {**step, "parent_run_id": None},
        {**step, "parent_run_id": None},
        {**step, "parent_run_id": {}},
        {**step, "inputs": {"messages": None}},
        {**step, "inputs": {"messages": []}},
        step,
    ]
    # Two components can log the same step. Each log has to be complete.
    spans = [_span(n, outputs={"logs": [{"message": message} for message in messages]}) for n in range(2)]
    spans.append(_span(2, outputs={"logs": "text"}))

    assert leave_out_repeated_messages(spans) == spans


def test_should_not_change_the_log_that_the_tracer_holds():
    step = {"type": "chain_start", "parent_run_id": "run", "inputs": {"messages": ["a"]}}
    spans = [_span(0, outputs={"logs": [{"message": step}, {"message": step}]})]
    before = deepcopy(spans)

    [(saved, *_)] = leave_out_repeated_messages(spans)

    assert saved["outputs"]["logs"][1]["message"]["inputs"] == {"messages_in_earlier_steps": 1, "messages": []}
    assert spans == before
