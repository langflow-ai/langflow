"""When a failed tool call fails the whole run. Only the model isn't real."""

from __future__ import annotations

from contextlib import suppress
from itertools import count
from uuid import uuid4

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware, ToolRetryMiddleware
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool, ToolException
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.traces.model import SpanStatus, TraceTable
from langflow.services.tracing.native import NativeTracer
from lfx.services.deps import session_scope


class OfflineModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):  # noqa: ARG002
        return self

    def _generate(self, *args, **kwargs):
        result = super()._generate(*args, **kwargs)
        if result.generations[0].text == "cut off":
            raise TimeoutError  # Without a text, like the error of a run that hits its time limit.
        return result


def _tools():
    attempts = count()

    def refuse():
        msg = "refused"
        raise ToolException(msg)

    def work_the_second_time():
        return "open" if next(attempts) else refuse()

    def tool(name, function, **options):
        return StructuredTool.from_function(function, name=name, description="Read a ticket.", **options)

    return [
        tool("works", lambda: "open"),
        tool("raises", refuse),
        tool("returns_error", refuse, handle_tool_error=True),
        tool("works_when_retried", work_the_second_time),
    ]


def _agent(*turns, call_id=None, tools=None):
    """An agent that stops after three model calls. In each turn, its model calls the tool of that name or answers."""
    tools = tools or _tools()
    names = {tool.name for tool in tools}

    def response(turn):
        call = {"id": call_id or uuid4().hex, "name": turn, "args": {}}
        if turn == "broken call":
            return AIMessage("Let me see.", invalid_tool_calls=[{**call, "args": "{", "error": None}])
        return AIMessage("Let me see.", tool_calls=[call]) if turn in names else AIMessage(turn)

    model = OfflineModel(responses=[response(turn) for turn in turns])
    middleware = [ModelCallLimitMiddleware(run_limit=3), ToolRetryMiddleware(max_retries=1, initial_delay=0)]
    return create_agent(model, tools=tools, middleware=middleware)


async def _run_status(*components, shared_tools=()):
    """Run the steps of each component, save the trace, and read the status of the run."""
    flow_id = uuid4()
    async with session_scope() as session:
        session.add(Flow(id=flow_id, name="Agent"))
    tracer = NativeTracer("Agent", "chain", "project", uuid4(), flow_id=str(flow_id))
    callbacks = []
    for number, _ in enumerate(components):
        tracer.add_trace(f"Agent-{number}", "Agent", "agent", {})
        callbacks.append(tracer.get_langchain_callback())
    for tool in shared_tools:
        tool.callbacks = callbacks[-1:]  # Each agent sets its own, so the last one stays.
    for steps, callback in zip(components, callbacks, strict=True):
        for step in steps:
            with suppress(ToolException, TimeoutError):
                await step.ainvoke({"messages": []}, config={"callbacks": [callback]})
    await tracer._flush_to_database()
    async with session_scope() as session:
        return (await session.get(TraceTable, tracer.trace_id)).status


@pytest.mark.usefixtures("client")
@pytest.mark.parametrize("tool", ["raises", "returns_error", "works_when_retried"])
async def test_should_not_fail_a_run_whose_agent_answered_after_the_tool_error(tool):
    assert await _run_status([_agent(tool, "Done.")]) == SpanStatus.OK
    assert await _run_status([_agent(tool, "works", "Done.")]) == SpanStatus.OK


@pytest.mark.usefixtures("client")
async def test_should_not_fail_a_run_whose_agents_share_the_tool():
    tools = _tools()
    agents = [[_agent("raises", "Done.", tools=tools)] for _ in range(2)]

    assert await _run_status(*agents, shared_tools=tools) == SpanStatus.OK


@pytest.mark.usefixtures("client")
@pytest.mark.parametrize(
    "turns",
    [
        pytest.param(["raises", "raises", "raises"], id="the tool fails until the agent stops"),
        pytest.param(["raises", "works", "works"], id="the agent gets past the error, then stops without an answer"),
        pytest.param(["raises", "cut off"], id="the run is cut off before the answer"),
        pytest.param(["raises", " "], id="the last response is blank"),
        pytest.param(["raises", "broken call"], id="the last response has a broken tool call"),
    ],
)
async def test_should_fail_a_run_whose_agent_did_not_answer_after_the_tool_error(turns):
    assert await _run_status([_agent(*turns)]) == SpanStatus.ERROR
    # Only this agent can get past the error. The answer of another one doesn't count.
    assert await _run_status([_agent(*turns), _agent("raises", "Done.")]) == SpanStatus.ERROR
    # Not even if the model of another component gives its tool calls the same id.
    same_id = [_agent(*turns, call_id="call_0")], [_agent("raises", "Done.", call_id="call_0")]
    assert await _run_status(*same_id) == SpanStatus.ERROR


@pytest.mark.usefixtures("client")
async def test_should_fail_a_run_when_a_component_calls_a_failing_tool_without_an_agent():
    [_, raises, *_] = _tools()

    assert await _run_status([raises, _agent("raises", "Done.")]) == SpanStatus.ERROR
