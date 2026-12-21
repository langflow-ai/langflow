"""A failed tool call follows the caller's error policy, as a component's own error does.

The API sets ``Graph.expose_error_details`` per run: True for the flow's owner, False for any
other caller, and None when nothing sets it, as in ``lfx serve``. Only False hides the tool's
own message. A tool fails in one of two ways: it raises, and ``on_tool_error`` carries the
exception, or it handles its own error, and ``on_tool_end`` carries a ``ToolMessage`` with
``status="error"``. Langflow's component tools take the second path.
"""

import json
from typing import Any
from uuid import uuid4

import pytest
from langchain_core.messages import HumanMessage, ToolMessage
from lfx.base.agents.callback import AgentAsyncHandler
from lfx.base.agents.events import process_agent_events
from lfx.schema.content_types import ToolContent
from lfx.schema.message import Message

# The kind of detail only the flow's owner may see.
RAW_TOOL_ERROR = "connection to db.internal:5432 refused for svc_owner"
SAFE_TOOL_ERROR = "Tool execution failed."


def _raised() -> dict[str, Any]:
    return {"event": "on_tool_error", "name": "lookup", "run_id": "r1", "data": {"error": ValueError(RAW_TOOL_ERROR)}}


def _handled() -> dict[str, Any]:
    output = ToolMessage(content=RAW_TOOL_ERROR, tool_call_id="call-1", name="lookup", status="error")
    return {"event": "on_tool_end", "name": "lookup", "run_id": "r1", "data": {"output": output}}


FAILURES = pytest.mark.parametrize("failure", [_raised, _handled], ids=["raised", "handled"])


async def _run(terminal_event: dict[str, Any], *, expose_error_details: bool | None) -> tuple[Message, list[str]]:
    """Run one tool call to its terminal event. Return the final message and every publication's wire form."""
    published: list[str] = []

    async def _send(*, message: Message, **_kwargs) -> Message:
        dumped = message.model_dump()
        published.append(json.dumps(dumped, default=str))
        return await Message.create(**dumped)

    async def _events():
        yield {"event": "on_tool_start", "name": "lookup", "run_id": "r1", "data": {"input": {"q": "x"}}}
        yield terminal_event

    message = Message(content_blocks=[], sender="Machine", sender_name="AI")
    result = await process_agent_events(_events(), message, _send, expose_error_details=expose_error_details)
    return result, published


def _tool_block(message: Message) -> ToolContent:
    return next(block for block in message.content_blocks if isinstance(block, ToolContent))


def _wire(block: ToolContent) -> str:
    return json.dumps(block.model_dump(), default=str)


@FAILURES
async def test_other_callers_only_learn_that_the_tool_failed(failure):
    result, published = await _run(failure(), expose_error_details=False)

    assert SAFE_TOOL_ERROR in _wire(_tool_block(result))
    # Every publication streams the whole message, and the last one is the stored copy.
    assert published
    assert all(RAW_TOOL_ERROR not in publication for publication in published)
    assert RAW_TOOL_ERROR not in json.dumps(result.model_dump(), default=str)


async def test_a_raised_error_keeps_its_error_step_for_other_callers():
    result, _ = await _run(_raised(), expose_error_details=False)

    block = _tool_block(result)
    assert block.error == SAFE_TOOL_ERROR
    assert block.output is None
    assert block.header["title"] == "Error using **lookup**"


async def test_a_handled_error_keeps_its_error_status_for_other_callers():
    result, _ = await _run(_handled(), expose_error_details=False)

    output = _tool_block(result).output
    assert output["content"] == SAFE_TOOL_ERROR
    assert output["status"] == "error"
    assert output["tool_call_id"] == "call-1"


@FAILURES
@pytest.mark.parametrize("expose_error_details", [True, None], ids=["owner", "no-policy"])
async def test_owner_and_unset_policy_keep_the_tools_own_message(failure, expose_error_details):
    result, _ = await _run(failure(), expose_error_details=expose_error_details)

    wire = _wire(_tool_block(result))
    assert RAW_TOOL_ERROR in wire
    assert SAFE_TOOL_ERROR not in wire


async def test_a_successful_tool_output_reaches_other_callers_unchanged():
    output = ToolMessage(content="42 rows", tool_call_id="call-1", name="lookup", status="success")
    success = {"event": "on_tool_end", "name": "lookup", "run_id": "r1", "data": {"output": output}}

    result, _ = await _run(success, expose_error_details=False)

    assert _tool_block(result).output["content"] == "42 rows"


async def _agent_logs(*, expose_error_details: bool | None) -> tuple[str, ToolMessage]:
    """Log a failed tool's result and the next model call's input, as the agent's callback does.

    Both copies reach the caller in log events and in the vertex's build data.
    """
    logged: list[Any] = []
    handler = AgentAsyncHandler(
        lambda message, name=None: logged.append((name, message)), expose_error_details=expose_error_details
    )
    failed = ToolMessage(content=RAW_TOOL_ERROR, tool_call_id="call-1", name="lookup", status="error")

    await handler.on_tool_end(failed, run_id=uuid4())
    await handler.on_chain_start({}, {"messages": [HumanMessage(content="Look up x."), failed]}, run_id=uuid4())

    return json.dumps(logged, default=str), failed


async def test_agent_logs_hide_a_failed_tools_error_from_other_callers():
    logs, failed = await _agent_logs(expose_error_details=False)

    assert RAW_TOOL_ERROR not in logs
    assert SAFE_TOOL_ERROR in logs
    assert "Look up x." in logs
    # The callback must not rewrite the agent's own state, which the model still reads.
    assert failed.content == RAW_TOOL_ERROR


@pytest.mark.parametrize("expose_error_details", [True, None], ids=["owner", "no-policy"])
async def test_agent_logs_keep_the_tools_own_error_for_the_owner(expose_error_details):
    logs, _ = await _agent_logs(expose_error_details=expose_error_details)

    assert RAW_TOOL_ERROR in logs
    assert SAFE_TOOL_ERROR not in logs
