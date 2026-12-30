"""Bugfix LE-3790 — a question about the current flow must reach the user.

Repro: "What does my flow do? Just explain it, do not change it." was classified
build_flow. The agent answered in text, changed nothing, and the no-action build
guard retried it three times and then replaced the answer with "I couldn't apply
that change to the canvas". inspect_flow keeps the builder's read tools
(get_field_value) and skips the guard, like run_flow.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from langflow.agentic.services.assistant_service import (
    execute_flow_with_validation_streaming,
)
from langflow.agentic.services.flow_types import IntentResult

MODULE = "langflow.agentic.services.assistant_service"


def _intent(intent: str) -> IntentResult:
    return IntentResult(intent=intent, translation="what does my flow do?")


def _gen(events):
    async def g():
        for et, ed in events:
            yield et, ed

    return g()


async def _collect(agen):
    return [e async for e in agen]


@pytest.mark.asyncio
async def test_should_answer_flow_question_when_nothing_on_the_canvas_changes():
    captured: list[dict] = []

    def streaming_factory(**kw):
        captured.append(kw)
        return _gen([("end", {"result": "Your flow sends the chat input to Claude and shows the reply."})])

    with (
        patch(f"{MODULE}.classify_intent", new_callable=AsyncMock, return_value=_intent("inspect_flow")),
        patch(f"{MODULE}.execute_flow_file_streaming", side_effect=streaming_factory),
        patch(f"{MODULE}.drain_flow_events", return_value=[]),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        events = await _collect(
            execute_flow_with_validation_streaming(
                flow_filename="TestFlow",
                input_value="What does my flow do? Just explain it, do not change it.",
                global_variables={},
                model_name="claude-sonnet-5-5",
                max_retries=3,
            )
        )

    assert len(captured) == 1, f"A question must not be retried as a failed edit; executor ran {len(captured)}x"
    assert captured[0]["flow_filename"].startswith("flow_builder_assistant"), captured[0]["flow_filename"]
    assert not any('"event": "error"' in e for e in events), f"no-action error on a question. {events}"
    complete = next(e for e in events if '"event": "complete"' in e)
    assert "sends the chat input to Claude" in complete


@pytest.mark.asyncio
async def test_should_keep_field_edits_reviewable_on_an_inspect_turn():
    """A read-only turn must not open a path for live, unreviewed edits."""
    with (
        patch(f"{MODULE}.classify_intent", new_callable=AsyncMock, return_value=_intent("inspect_flow")),
        patch(f"{MODULE}.execute_flow_file_streaming", return_value=_gen([("end", {"result": "It is a chatbot."})])),
        patch(f"{MODULE}.drain_flow_events", return_value=[]),
        patch(f"{MODULE}.set_propose_existing_edits") as propose,
        patch(f"{MODULE}.create_restore_point", new_callable=AsyncMock) as restore_point,
    ):
        await _collect(
            execute_flow_with_validation_streaming(
                flow_filename="TestFlow",
                input_value="what does my flow do?",
                global_variables={},
            )
        )

    propose.assert_called_once_with(enabled=True)
    restore_point.assert_not_called()
