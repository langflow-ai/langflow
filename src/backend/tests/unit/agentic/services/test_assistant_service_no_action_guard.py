"""WS-2 / RC-2: a build/edit request producing no canvas action is not success.

Bug shape (report #1/#4, screenshots 2/6/7/8): intent is build_flow but the
agent only emits text — "Adicionei um segundo agente..." (nothing on the
canvas) or "Deseja que eu faça assim?" (asks to confirm an action the user
already requested). The streaming service used to emit a plain success
``complete`` for that text, so the UI showed it as done.

Fix shape: when ``is_flow_request`` and the run produced ZERO flow updates
(no add/connect/configure/propose_plan/set_flow) and no flow JSON, re-prompt
the agent to actually use its tools; if it still does nothing after the
retries, emit an explicit error instead of a misleading success.

Q&A (``question``) and read-only ``manage_files`` are intentionally NOT
guarded — a text-only answer is legitimate there.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from langflow.agentic.services.assistant_service import (
    execute_flow_with_validation_streaming,
)
from langflow.agentic.services.flow_types import IntentResult

MODULE = "langflow.agentic.services.assistant_service"


def _make_intent(intent: str) -> IntentResult:
    return IntentResult(intent=intent, translation="t")


async def _collect(agen):
    return [e async for e in agen]


@pytest.mark.asyncio
async def test_should_retry_build_flow_when_agent_emits_no_canvas_actions():
    """is_flow_request + zero flow updates → re-prompt instead of fake success."""
    call_count = 0

    def streaming_factory(**_kw):
        nonlocal call_count
        call_count += 1

        async def gen():
            yield "token", "I will add a second agent..."
            yield "end", {"result": "I will add a second agent..."}

        return gen()

    with (
        patch(f"{MODULE}.classify_intent", new_callable=AsyncMock, return_value=_make_intent("build_flow")),
        patch(f"{MODULE}.execute_flow_file_streaming", side_effect=streaming_factory),
        patch(f"{MODULE}.drain_flow_events", return_value=[]),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        events = await _collect(
            execute_flow_with_validation_streaming(
                flow_filename="TestFlow",
                input_value="adicione um segundo agente",
                global_variables={},
                max_retries=2,
            )
        )

    assert call_count >= 2, f"Expected a corrective retry, executor ran {call_count}x"
    # The run that produced nothing must NOT end in a success complete.
    success = [e for e in events if '"event": "complete"' in e]
    assert not success, f"A no-action build run must not emit a success complete. Events: {events}"
    assert any('"event": "error"' in e for e in events), "Expected an explicit error after no-action retries"


@pytest.mark.asyncio
async def test_should_succeed_build_flow_when_set_flow_emitted():
    """Regression (AC3): a build that DID mutate the canvas still succeeds."""
    flow_gen_calls = 0

    def streaming_factory(**_kw):
        nonlocal flow_gen_calls
        flow_gen_calls += 1

        async def gen():
            yield "end", {"result": "Built it."}

        return gen()

    drain = [[{"action": "set_flow", "flow": {"data": {"nodes": [], "edges": []}}}]] + [[]] * 12

    with (
        patch(f"{MODULE}.classify_intent", new_callable=AsyncMock, return_value=_make_intent("build_flow")),
        patch(f"{MODULE}.execute_flow_file_streaming", side_effect=streaming_factory),
        patch(f"{MODULE}.drain_flow_events", side_effect=drain),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        events = await _collect(
            execute_flow_with_validation_streaming(
                flow_filename="TestFlow",
                input_value="build a chatbot",
                global_variables={},
                max_retries=2,
            )
        )

    assert flow_gen_calls == 1, "A successful build must not retry"
    assert any('"event": "complete"' in e for e in events)
    assert not any('"event": "error"' in e for e in events)


@pytest.mark.asyncio
async def test_should_not_guard_question_intent_text_only():
    """Regression (AC2): Q&A text-only answers stay successful."""

    def streaming_factory(**_kw):
        async def gen():
            yield "token", "Langflow is a visual framework."
            yield "end", {"result": "Langflow is a visual framework."}

        return gen()

    with (
        patch(f"{MODULE}.classify_intent", new_callable=AsyncMock, return_value=_make_intent("question")),
        patch(f"{MODULE}.execute_flow_file_streaming", side_effect=streaming_factory),
        patch(f"{MODULE}.drain_flow_events", return_value=[]),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        events = await _collect(
            execute_flow_with_validation_streaming(
                flow_filename="TestFlow",
                input_value="what is langflow?",
                global_variables={},
                max_retries=2,
            )
        )

    assert any('"event": "complete"' in e for e in events), "Q&A must still complete successfully"
    assert not any('"event": "error"' in e for e in events)


@pytest.mark.asyncio
async def test_should_emit_error_not_fake_success_when_no_action_retries_exhausted():
    """Exhausted no-action retries → explicit error, never a 'done' message."""

    def streaming_factory(**_kw):
        async def gen():
            yield "end", {"result": "Adicionei um segundo agente."}

        return gen()

    with (
        patch(f"{MODULE}.classify_intent", new_callable=AsyncMock, return_value=_make_intent("build_flow")),
        patch(f"{MODULE}.execute_flow_file_streaming", side_effect=streaming_factory),
        patch(f"{MODULE}.drain_flow_events", return_value=[]),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        events = await _collect(
            execute_flow_with_validation_streaming(
                flow_filename="TestFlow",
                input_value="adicione um segundo agente",
                global_variables={},
                max_retries=1,
            )
        )

    assert any('"event": "error"' in e for e in events)
    assert not any('"event": "complete"' in e for e in events)


@pytest.mark.asyncio
async def test_should_name_the_model_in_no_action_error_so_users_know_what_to_change():
    """Tiny models write tool-call-shaped JSON as text; the error must blame the model, not the prompt."""

    def streaming_factory(**_kw):
        async def gen():
            yield "end", {"result": "Here is how you would build the flow: ..."}

        return gen()

    with (
        patch(f"{MODULE}.classify_intent", new_callable=AsyncMock, return_value=_make_intent("build_flow")),
        patch(f"{MODULE}.execute_flow_file_streaming", side_effect=streaming_factory),
        patch(f"{MODULE}.drain_flow_events", return_value=[]),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        events = await _collect(
            execute_flow_with_validation_streaming(
                flow_filename="TestFlow",
                input_value="crie um flow com 5 componentes aleatorios",
                global_variables={},
                model_name="qwen2.5:1.5b",
                max_retries=1,
            )
        )

    error_events = [e for e in events if '"event": "error"' in e]
    assert error_events, f"Expected an error event, got: {events}"
    assert "qwen2.5:1.5b" in error_events[0], "The error must name the model that produced no canvas actions"
    assert "larger" in error_events[0].lower(), "The error must suggest a larger/more capable model"


@pytest.mark.asyncio
async def test_should_fail_fast_without_retries_when_a_small_model_produces_no_actions():
    """Retrying a tiny model is predictably futile — one attempt, immediate model-naming error."""
    call_count = 0

    def streaming_factory(**_kw):
        nonlocal call_count
        call_count += 1

        async def gen():
            yield "end", {"result": "Step 1: search components..."}

        return gen()

    with (
        patch(f"{MODULE}.classify_intent", new_callable=AsyncMock, return_value=_make_intent("build_flow")),
        patch(f"{MODULE}.execute_flow_file_streaming", side_effect=streaming_factory),
        patch(f"{MODULE}.drain_flow_events", return_value=[]),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        events = await _collect(
            execute_flow_with_validation_streaming(
                flow_filename="TestFlow",
                input_value="crie um flow com 5 componentes aleatorios",
                global_variables={},
                model_name="qwen2.5:1.5b",
                max_retries=3,
            )
        )

    assert call_count == 1, f"A known-small model must not burn retries; executor ran {call_count}x"
    assert not any('"step": "retrying"' in e for e in events), "No retry spam for known-small models"
    error_events = [e for e in events if '"event": "error"' in e]
    assert error_events, "Expected an immediate error event"
    assert "qwen2.5:1.5b" in error_events[0]


@pytest.mark.asyncio
async def test_should_keep_retrying_no_action_for_large_models():
    """A 20B-class model deserves the corrective re-prompt — only known-small models fail fast."""
    call_count = 0

    def streaming_factory(**_kw):
        nonlocal call_count
        call_count += 1

        async def gen():
            yield "end", {"result": "I would build it like this..."}

        return gen()

    with (
        patch(f"{MODULE}.classify_intent", new_callable=AsyncMock, return_value=_make_intent("build_flow")),
        patch(f"{MODULE}.execute_flow_file_streaming", side_effect=streaming_factory),
        patch(f"{MODULE}.drain_flow_events", return_value=[]),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await _collect(
            execute_flow_with_validation_streaming(
                flow_filename="TestFlow",
                input_value="build a chatbot",
                global_variables={},
                model_name="gpt-oss:20b",
                max_retries=2,
            )
        )

    assert call_count >= 2, f"Large models must keep the corrective retry; executor ran {call_count}x"


@pytest.mark.asyncio
async def test_should_finish_build_flow_once_when_the_agent_proposes_an_action():
    """A proposal card is the action on a build turn: no retry, one card, a normal complete."""
    from langflow.agentic.services.action_events import propose_action, reset_action_events

    reset_action_events()
    runs = 0

    def streaming_factory(**_kw):
        nonlocal runs
        runs += 1

        async def gen():
            propose_action("create_flow", {"name": "Echo", "data": {"nodes": [], "edges": []}})
            yield "token", "Proposed a new flow 'Echo'."
            yield "end", {"result": "Proposed a new flow 'Echo'."}

        return gen()

    with (
        patch(f"{MODULE}.classify_intent", new_callable=AsyncMock, return_value=_make_intent("build_flow")),
        patch(f"{MODULE}.execute_flow_file_streaming", side_effect=streaming_factory),
        patch(f"{MODULE}.drain_flow_events", return_value=[]),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        events = await _collect(
            execute_flow_with_validation_streaming(
                flow_filename="TestFlow",
                input_value="build another flow that echoes",
                global_variables={},
                max_retries=3,
            )
        )

    assert runs == 1
    assert sum('"action_proposal"' in e for e in events) == 1
    assert not any('"event": "error"' in e for e in events)
    assert any('"event": "complete"' in e for e in events)


@pytest.mark.asyncio
async def test_should_preserve_model_explanation_when_no_action_retries_exhausted():
    """Bugfix #17273 — when retries exhaust with no canvas changes, keep the model's explanation."""

    def streaming_factory(**_kw):
        async def gen():
            yield "end", {"result": "Quantum Ledger Sync is not a built-in Langflow component."}

        return gen()

    with (
        patch(f"{MODULE}.classify_intent", new_callable=AsyncMock, return_value=_make_intent("build_flow")),
        patch(f"{MODULE}.execute_flow_file_streaming", side_effect=streaming_factory),
        patch(f"{MODULE}.drain_flow_events", return_value=[]),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        events = await _collect(
            execute_flow_with_validation_streaming(
                flow_filename="TestFlow",
                input_value="Add the built-in component Quantum Ledger Sync to my flow",
                global_variables={},
                model_name="claude-sonnet-5-5",
                max_retries=1,
            )
        )

    error_events = [e for e in events if '"event": "error"' in e]
    assert error_events, f"Expected an error event, got: {events}"
    assert "Quantum Ledger Sync is not a built-in Langflow component." in error_events[0]
    assert "couldn't apply that change to the canvas" in error_events[0]


@pytest.mark.asyncio
async def test_should_omit_blocked_explanation_when_no_action_retries_exhausted():
    """Output guardrail still filters explanations prepended to the no-action notice."""
    from types import SimpleNamespace

    def streaming_factory(**_kw):
        async def gen():
            yield "end", {"result": "Blocked unsafe explanation"}

        return gen()

    blocked = SimpleNamespace(is_safe=False, violation="unsafe_output")
    with (
        patch(f"{MODULE}.classify_intent", new_callable=AsyncMock, return_value=_make_intent("build_flow")),
        patch(f"{MODULE}.execute_flow_file_streaming", side_effect=streaming_factory),
        patch(f"{MODULE}.drain_flow_events", return_value=[]),
        patch(f"{MODULE}.check_content", return_value=blocked),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        events = await _collect(
            execute_flow_with_validation_streaming(
                flow_filename="TestFlow",
                input_value="Add a component to my flow",
                global_variables={},
                model_name="claude-sonnet-5-5",
                max_retries=1,
            )
        )

    error_events = [e for e in events if '"event": "error"' in e]
    assert error_events, f"Expected an error event, got: {events}"
    assert "Blocked unsafe explanation" not in error_events[0]
    assert "couldn't apply that change to the canvas" in error_events[0]
