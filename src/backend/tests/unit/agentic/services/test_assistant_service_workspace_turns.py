"""Workspace turns read and propose; they never edit the canvas.

A workspace turn (a run trace, versions, a new flow, an API key) runs with the
canvas read-only, so it needs no restore point: a snapshot there would only
become a no-op restore target and take the "Revert" button from the last edit.
Every card the turn proposes reaches the UI exactly once, even when the model
is retried or the turn then fails.
"""

import json
from contextlib import ExitStack
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from langflow.agentic.services.action_events import propose_action
from langflow.agentic.services.assistant_service import execute_flow_with_validation_streaming
from langflow.agentic.services.flow_types import FlowExecutionError, IntentResult
from lfx.mcp.flow_builder_tools import is_canvas_read_only

MODULE = "langflow.agentic.services.assistant_service"
FLOW_ID = str(uuid4())
USER_ID = str(uuid4())
MALFORMED_TOOL_CALL = "Error building Component Agent: error parsing tool call: raw='{}]' (status code: 500)."


def _parse(events: list[str]) -> list[dict]:
    payloads = []
    for event in events:
        payloads.extend(json.loads(line[6:]) for line in event.splitlines() if line.startswith("data: "))
    return payloads


async def _run(*, intent: str, factory, restore_mock: AsyncMock | None = None, max_retries: int = 0) -> list[dict]:
    with ExitStack() as stack:
        stack.enter_context(
            patch(
                f"{MODULE}.classify_intent",
                new_callable=AsyncMock,
                return_value=IntentResult(intent=intent, translation="t"),
            )
        )
        stack.enter_context(patch(f"{MODULE}.execute_flow_file_streaming", side_effect=factory))
        stack.enter_context(patch(f"{MODULE}._get_current_flow_summary", new_callable=AsyncMock, return_value=None))
        stack.enter_context(patch(f"{MODULE}.create_restore_point", restore_mock or AsyncMock(return_value=None)))
        stack.enter_context(patch(f"{MODULE}.drain_flow_events", return_value=[]))
        stack.enter_context(patch("asyncio.sleep", new_callable=AsyncMock))
        events = [
            event
            async for event in execute_flow_with_validation_streaming(
                flow_filename="TestFlow",
                input_value="why did my last run fail?",
                global_variables={"FLOW_ID": FLOW_ID},
                user_id=USER_ID,
                max_retries=max_retries,
            )
        ]
    return _parse(events)


def _answer(seen: dict | None = None):
    def factory(**_kwargs):
        if seen is not None:
            seen["read_only"] = is_canvas_read_only()

        async def gen():
            yield "token", "Your last run failed in the OpenAI step."
            yield "end", {"result": "Your last run failed in the OpenAI step."}

        return gen()

    return factory


@pytest.mark.asyncio
async def test_a_workspace_turn_runs_with_a_read_only_canvas_and_takes_no_restore_point():
    seen: dict = {}
    restore_mock = AsyncMock(return_value="version-ws")

    payloads = await _run(intent="workspace", factory=_answer(seen), restore_mock=restore_mock)

    assert seen["read_only"] is True
    restore_mock.assert_not_awaited()
    complete = next(p for p in payloads if p.get("event") == "complete")
    assert "restore_version_id" not in complete["data"]


@pytest.mark.asyncio
async def test_a_build_turn_keeps_the_canvas_writable():
    seen: dict = {}

    await _run(intent="build_flow", factory=_answer(seen))

    assert seen["read_only"] is False


@pytest.mark.asyncio
async def test_a_retry_after_a_malformed_tool_call_shows_the_card_once():
    attempts = {"count": 0}

    def factory(**_kwargs):
        attempts["count"] += 1
        attempt = attempts["count"]

        async def gen():
            propose_action("create_api_key", {"name": f"langflow-assistant: script (try {attempt})"})
            yield "token", "Proposed an API key."
            if attempt == 1:
                raise FlowExecutionError(original_error_message=MALFORMED_TOOL_CALL)
            yield "end", {"result": "Proposed an API key."}

        return gen()

    payloads = await _run(intent="workspace", factory=factory, max_retries=3)

    assert attempts["count"] == 2
    cards = [p for p in payloads if p.get("event") == "action_proposal"]
    assert [card["payload"]["name"] for card in cards] == ["langflow-assistant: script (try 1)"]


@pytest.mark.asyncio
async def test_a_build_turn_retried_after_its_card_completes_instead_of_failing():
    attempts = {"count": 0}

    def factory(**_kwargs):
        attempts["count"] += 1
        attempt = attempts["count"]

        async def gen():
            propose_action("create_flow", {"name": "Echo", "data": {"nodes": [], "edges": []}})
            yield "token", "Proposed a new flow 'Echo'."
            if attempt == 1:
                raise FlowExecutionError(original_error_message=MALFORMED_TOOL_CALL)
            yield "end", {"result": "Proposed a new flow 'Echo'."}

        return gen()

    payloads = await _run(intent="build_flow", factory=factory, max_retries=3)

    kinds = [p.get("event") for p in payloads]
    assert attempts["count"] == 2
    assert kinds.count("action_proposal") == 1
    assert "error" not in kinds
    assert "complete" in kinds


@pytest.mark.asyncio
async def test_a_card_queued_before_a_failure_still_reaches_the_ui():
    def factory(**_kwargs):
        async def gen():
            yield "token", "Checking..."
            propose_action("create_api_key", {"name": "langflow-assistant: script"})
            raise FlowExecutionError(original_error_message="Rate limit reached (429)")
            yield "end", {}

        return gen()

    payloads = await _run(intent="workspace", factory=factory)

    kinds = [p.get("event") for p in payloads]
    assert "action_proposal" in kinds
    assert "error" in kinds
    assert kinds.index("action_proposal") < kinds.index("error")


@pytest.mark.asyncio
async def test_a_schedule_the_tool_turned_down_answers_with_the_reason():
    from langflow.agentic.services.action_events import refuse_action

    reason = "This flow already has a schedule (component ScheduleTrigger-1)."

    def factory(**_kwargs):
        async def gen():
            refuse_action()
            yield "token", reason
            yield "end", {"result": reason}

        return gen()

    payloads = await _run(intent="build_flow", factory=factory, max_retries=3)

    kinds = [p.get("event") for p in payloads]
    assert "error" not in kinds
    complete = next(p for p in payloads if p.get("event") == "complete")
    assert complete["data"]["result"] == reason
