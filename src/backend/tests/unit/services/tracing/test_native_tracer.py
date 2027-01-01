"""Unit tests for NativeTracer and NativeCallbackHandler."""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from langchain_core.tools import StructuredTool
from langflow.services.database.models.traces.model import SpanStatus, SpanType
from langflow.services.tracing.native import (
    COMPONENT_EXECUTION_ATTRIBUTE,
    COMPONENT_ID_ATTRIBUTE,
    COMPONENT_LOGS_KEY,
    COMPONENT_OUTPUT_NAMES_ATTRIBUTE,
    NativeTracer,
    component_execution_number,
)
from langflow.services.tracing.span_sorting import resolve_span_uuids, topological_sort_spans
from langgraph.graph import START, StateGraph

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_tracer(
    flow_id: str | None = None,
    session_id: str | None = None,
    trace_id: UUID | None = None,
) -> NativeTracer:
    tid = trace_id or uuid4()
    return NativeTracer(
        trace_name=f"Test Flow - {flow_id or 'flow-123'}",
        trace_type="chain",
        project_name="test-project",
        trace_id=tid,
        flow_id=flow_id or "flow-123",
        user_id="user-1",
        session_id=session_id,
    )


# ---------------------------------------------------------------------------
# _is_enabled / ready
# ---------------------------------------------------------------------------


class TestIsEnabled:
    def test_enabled_by_default(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LANGFLOW_NATIVE_TRACING", None)
            assert NativeTracer._is_enabled() is True

    @pytest.mark.parametrize("value", ["false", "False", "FALSE", "0", "no"])
    def test_disabled_by_env_var(self, value):
        with patch.dict(os.environ, {"LANGFLOW_NATIVE_TRACING": value}):
            assert NativeTracer._is_enabled() is False

    @pytest.mark.parametrize("value", ["true", "True", "1", "yes"])
    def test_enabled_by_env_var(self, value):
        with patch.dict(os.environ, {"LANGFLOW_NATIVE_TRACING": value}):
            assert NativeTracer._is_enabled() is True

    def test_ready_property_reflects_is_enabled(self):
        with patch.dict(os.environ, {"LANGFLOW_NATIVE_TRACING": "false"}):
            tracer = _make_tracer()
            assert tracer.ready is False

        with patch.dict(os.environ, {"LANGFLOW_NATIVE_TRACING": "true"}):
            tracer = _make_tracer()
            assert tracer.ready is True


# ---------------------------------------------------------------------------
# __init__ defaults
# ---------------------------------------------------------------------------


class TestInit:
    def test_session_id_defaults_to_trace_id(self):
        tid = uuid4()
        tracer = NativeTracer(
            trace_name="Flow",
            trace_type="chain",
            project_name="proj",
            trace_id=tid,
            flow_id="flow-1",
            session_id=None,
        )
        assert tracer.session_id == str(tid)

    def test_session_id_uses_provided_value(self):
        tracer = _make_tracer(session_id="my-session")
        assert tracer.session_id == "my-session"

    def test_flow_id_extracted_from_trace_name_when_not_provided(self):
        tid = uuid4()
        tracer = NativeTracer(
            trace_name="My Flow - flow-abc",
            trace_type="chain",
            project_name="proj",
            trace_id=tid,
            flow_id=None,
        )
        assert tracer.flow_id == "flow-abc"

    def test_flow_id_uses_full_trace_name_when_no_separator(self):
        tid = uuid4()
        tracer = NativeTracer(
            trace_name="NoSeparatorHere",
            trace_type="chain",
            project_name="proj",
            trace_id=tid,
            flow_id=None,
        )
        assert tracer.flow_id == "NoSeparatorHere"


# ---------------------------------------------------------------------------
# add_trace / end_trace
# ---------------------------------------------------------------------------


class TestAddEndTrace:
    def test_add_trace_stores_span(self):
        tracer = _make_tracer()
        tracer.add_trace(
            trace_id="comp-1",
            trace_name="My Component (comp-1)",
            trace_type="chain",
            inputs={"key": "value"},
            metadata={"meta": "data"},
        )
        assert "comp-1" in tracer.spans
        span = tracer.spans["comp-1"]
        assert span["name"] == "My Component"
        assert span["inputs"] == {"key": "value"}

    def test_add_trace_sets_current_component_id(self):
        tracer = _make_tracer()
        tracer.add_trace("comp-1", "Comp (comp-1)", "chain", {})
        assert tracer._current_component_id == "comp-1"

    def test_add_trace_noop_when_not_ready(self):
        with patch.dict(os.environ, {"LANGFLOW_NATIVE_TRACING": "false"}):
            tracer = _make_tracer()
        tracer.add_trace("comp-1", "Comp", "chain", {})
        assert "comp-1" not in tracer.spans

    def test_end_trace_moves_span_to_completed(self):
        tracer = _make_tracer()
        tracer.add_trace("comp-1", "My Component (comp-1)", "chain", {"in": "val"})
        tracer.end_trace("comp-1", "My Component", outputs={"out": "result"})

        assert "comp-1" not in tracer.spans
        assert len(tracer.completed_spans) == 1
        span = tracer.completed_spans[0]
        assert span["name"] == "My Component"
        assert span["status"] == SpanStatus.OK
        assert span["outputs"] == {"out": "result"}
        assert span["error"] is None

    def test_end_trace_with_error(self):
        tracer = _make_tracer()
        tracer.add_trace("comp-1", "Comp (comp-1)", "chain", {})
        err = ValueError("something broke")
        tracer.end_trace("comp-1", "Comp", error=err)

        span = tracer.completed_spans[0]
        assert span["status"] == SpanStatus.ERROR
        assert span["error"] == "something broke"
        assert span["outputs"]["error"] == "something broke"

    def test_end_trace_with_an_error_without_a_message(self):
        tracer = _make_tracer()
        tracer.add_trace("comp-1", "Comp (comp-1)", "chain", {})
        tracer.end_trace("comp-1", "Comp", error=TimeoutError())

        [span] = tracer.completed_spans
        assert (span["status"], span["error"]) == (SpanStatus.ERROR, "TimeoutError")
        assert span["outputs"]["error"] == "TimeoutError"

    def test_end_trace_with_logs(self):
        tracer = _make_tracer()
        tracer.add_trace("comp-1", "Comp (comp-1)", "chain", {})
        log = MagicMock()
        log.model_dump.return_value = {"message": "log entry"}
        tracer.end_trace("comp-1", "Comp", logs=[log])

        span = tracer.completed_spans[0]
        assert span["outputs"]["logs"] == [{"message": "log entry"}]

    def test_end_trace_noop_for_unknown_trace_id(self):
        tracer = _make_tracer()
        tracer.end_trace("nonexistent", "Comp")
        assert len(tracer.completed_spans) == 0

    def test_end_trace_noop_when_not_ready(self):
        with patch.dict(os.environ, {"LANGFLOW_NATIVE_TRACING": "false"}):
            tracer = _make_tracer()
        tracer.end_trace("comp-1", "Comp")
        assert len(tracer.completed_spans) == 0

    def test_end_trace_clears_current_component_id(self):
        tracer = _make_tracer()
        tracer.add_trace("comp-1", "Comp (comp-1)", "chain", {})
        tracer.end_trace("comp-1", "Comp")
        assert tracer._current_component_id is None


class TestFinalizePendingSpans:
    """Force-completion of spans that started but never received an end_trace.

    A span whose end event raced the trace worker teardown must still be flushed, otherwise
    the terminal component (e.g. Chat Output) is silently missing from the persisted trace.
    """

    def test_pending_span_is_force_completed(self):
        tracer = _make_tracer()
        tracer.add_trace("out-1", "Chat Output (out-1)", "chain", {"in": "val"})
        tracer.end_trace("comp-1", "Other")  # noop; out-1 deliberately left unended

        tracer._finalize_pending_spans()

        assert "out-1" not in tracer.spans
        names = [s["name"] for s in tracer.completed_spans]
        assert "Chat Output" in names
        span = next(s for s in tracer.completed_spans if s["name"] == "Chat Output")
        assert span["status"] == SpanStatus.OK
        assert span["inputs"] == {"in": "val"}

    def test_already_ended_spans_are_untouched(self):
        tracer = _make_tracer()
        tracer.add_trace("comp-1", "Comp (comp-1)", "chain", {})
        tracer.end_trace("comp-1", "Comp", outputs={"out": "x"})

        tracer._finalize_pending_spans()

        assert len(tracer.completed_spans) == 1
        assert tracer.completed_spans[0]["outputs"] == {"out": "x"}

    def test_noop_when_no_pending_spans(self):
        tracer = _make_tracer()
        tracer._finalize_pending_spans()
        assert tracer.completed_spans == []

    def test_end_trace_includes_token_attributes(self):
        tracer = _make_tracer()
        tracer.add_trace("comp-1", "Comp (comp-1)", "llm", {})
        # Simulate token accumulation from a child LangChain span
        tracer._component_tokens["comp-1"] = {
            "gen_ai.usage.input_tokens": 10,
            "gen_ai.usage.output_tokens": 20,
        }
        tracer.end_trace("comp-1", "Comp")

        span = tracer.completed_spans[0]
        assert span["attributes"]["gen_ai.usage.input_tokens"] == 10
        assert span["attributes"]["gen_ai.usage.output_tokens"] == 20

    def test_end_trace_no_token_attributes_when_zero(self):
        tracer = _make_tracer()
        tracer.add_trace("comp-1", "Comp (comp-1)", "chain", {})
        tracer.end_trace("comp-1", "Comp")

        span = tracer.completed_spans[0]
        assert "prompt_tokens" not in span["attributes"]
        assert "total_tokens" not in span["attributes"]


# ---------------------------------------------------------------------------
# Component identity attributes (read by the run inspector)
# ---------------------------------------------------------------------------


def _vertex(vertex_id: str) -> SimpleNamespace:
    return SimpleNamespace(id=vertex_id)


class TestComponentIdentityAttributes:
    def test_component_span_records_its_vertex_execution_and_output_names(self):
        tracer = _make_tracer()
        span_id = tracer.reserve_component_span("ChatInput-ab12c")
        tracer.add_trace(span_id, "Chat Input (ChatInput-ab12c)", "chain", {}, vertex=_vertex("ChatInput-ab12c"))
        tracer.end_trace(span_id, "Chat Input", outputs={"message": {"text": "hi"}})

        attributes = tracer.completed_spans[0]["attributes"]
        assert attributes[COMPONENT_ID_ATTRIBUTE] == "ChatInput-ab12c"
        assert attributes[COMPONENT_EXECUTION_ATTRIBUTE] == 1
        assert attributes[COMPONENT_OUTPUT_NAMES_ATTRIBUTE] == ["message"]

    def test_repeated_builds_count_executions_from_one(self):
        tracer = _make_tracer()
        for value in ("one", "two", "three"):
            span_id = tracer.reserve_component_span("Echo-x1")
            tracer.add_trace(span_id, "Echo (Echo-x1)", "chain", {"row": value}, vertex=_vertex("Echo-x1"))
            tracer.end_trace(span_id, "Echo", outputs={"echo": value})

        spans = tracer.completed_spans
        assert [span["id"] for span in spans] == ["Echo-x1", "Echo-x1#2", "Echo-x1#3"]
        assert [span["attributes"][COMPONENT_EXECUTION_ATTRIBUTE] for span in spans] == [1, 2, 3]
        assert {span["attributes"][COMPONENT_ID_ATTRIBUTE] for span in spans} == {"Echo-x1"}

    def test_output_names_leave_out_the_merged_error_and_logs(self):
        tracer = _make_tracer()
        tracer.add_trace("Check-1", "Check (Check-1)", "chain", {}, vertex=_vertex("Check-1"))
        tracer.end_trace(
            "Check-1", "Check", outputs={"result": "ok"}, error=ValueError("boom"), logs=[{"message": "checked"}]
        )

        span = tracer.completed_spans[0]
        assert span["outputs"] == {"result": "ok", "error": "boom", "logs": [{"message": "checked"}]}
        assert span["attributes"][COMPONENT_OUTPUT_NAMES_ATTRIBUTE] == ["result"]

    def test_output_names_include_an_output_named_error(self):
        tracer = _make_tracer()
        tracer.add_trace("Check-1", "Check (Check-1)", "chain", {}, vertex=_vertex("Check-1"))
        tracer.end_trace("Check-1", "Check", outputs={"error": "a value, not a failure"})

        span = tracer.completed_spans[0]
        assert span["error"] is None
        assert span["attributes"][COMPONENT_OUTPUT_NAMES_ATTRIBUTE] == ["error"]

    def test_an_output_named_logs_keeps_its_value_when_the_component_also_logs(self):
        tracer = _make_tracer()
        tracer.add_trace("Audit-1", "Audit (Audit-1)", "chain", {}, vertex=_vertex("Audit-1"))
        tracer.end_trace("Audit-1", "Audit", outputs={"logs": "an output value"}, logs=[{"message": "audited"}])

        span = tracer.completed_spans[0]
        assert span["outputs"] == {"logs": "an output value", COMPONENT_LOGS_KEY: [{"message": "audited"}]}
        assert span["attributes"][COMPONENT_OUTPUT_NAMES_ATTRIBUTE] == ["logs"]

    def test_an_output_named_error_keeps_its_value_when_the_component_fails(self):
        tracer = _make_tracer()
        tracer.add_trace("Check-1", "Check (Check-1)", "chain", {}, vertex=_vertex("Check-1"))
        tracer.end_trace("Check-1", "Check", outputs={"error": "an output value"}, error=ValueError("boom"))

        span = tracer.completed_spans[0]
        assert span["outputs"] == {"error": "an output value"}
        assert span["error"] == "boom"

    def test_event_spans_keep_merging_error_and_logs_under_their_usual_keys(self):
        tracer = _make_tracer()
        tracer.add_trace("hitl-1", "Human In The Loop", "chain", {}, {}, None)
        tracer.end_trace(
            "hitl-1", "Human In The Loop", outputs={"logs": "value"}, error=ValueError("boom"), logs=[{"message": "m"}]
        )

        assert tracer.completed_spans[0]["outputs"] == {"logs": [{"message": "m"}], "error": "boom"}

    def test_a_build_without_outputs_records_an_empty_name_list(self):
        tracer = _make_tracer()
        tracer.add_trace("Note-1", "Note (Note-1)", "chain", {}, vertex=_vertex("Note-1"))
        tracer.end_trace("Note-1", "Note", outputs={})

        span = tracer.completed_spans[0]
        assert span["outputs"] is None
        assert span["attributes"][COMPONENT_OUTPUT_NAMES_ATTRIBUTE] == []

    def test_event_spans_without_a_vertex_carry_no_component_identity(self):
        tracer = _make_tracer()
        tracer.add_trace("hitl-1", "Human In The Loop", "chain", {}, {}, None)
        tracer.end_trace("hitl-1", "Human In The Loop", outputs={"decision": "approve"})

        attributes = tracer.completed_spans[0]["attributes"]
        assert COMPONENT_ID_ATTRIBUTE not in attributes
        assert COMPONENT_OUTPUT_NAMES_ATTRIBUTE not in attributes

    def test_an_unended_build_keeps_its_identity_but_no_output_names(self):
        tracer = _make_tracer()
        span_id = tracer.reserve_component_span("ChatOutput-z9")
        tracer.add_trace(span_id, "Chat Output (ChatOutput-z9)", "chain", {}, vertex=_vertex("ChatOutput-z9"))

        tracer._finalize_pending_spans()

        span = tracer.completed_spans[0]
        assert span["outputs"] is None
        assert span["attributes"] == {COMPONENT_ID_ATTRIBUTE: "ChatOutput-z9", COMPONENT_EXECUTION_ATTRIBUTE: 1}

    def test_token_rollups_sit_beside_component_identity(self):
        tracer = _make_tracer()
        tracer.add_trace("Agent-1", "Agent (Agent-1)", "agent", {}, vertex=_vertex("Agent-1"))
        tracer._component_tokens["Agent-1"] = {"gen_ai.usage.input_tokens": 7, "gen_ai.usage.output_tokens": 3}
        tracer.end_trace("Agent-1", "Agent", outputs={"response": "done"})

        attributes = tracer.completed_spans[0]["attributes"]
        assert attributes["gen_ai.usage.input_tokens"] == 7
        assert attributes["gen_ai.usage.output_tokens"] == 3
        assert attributes[COMPONENT_ID_ATTRIBUTE] == "Agent-1"

    def test_langchain_spans_carry_no_component_identity(self):
        tracer = _make_tracer()
        tracer.add_trace("Agent-1", "Agent (Agent-1)", "agent", {}, vertex=_vertex("Agent-1"))
        span_id = uuid4()
        tracer.add_langchain_span(span_id, "ChatOpenAI", "llm", {"prompt": "hi"})
        tracer.end_langchain_span(span_id, outputs={"text": "hello"}, component_span_id="Agent-1")

        langchain_span = tracer.completed_spans[0]
        assert langchain_span["span_source"] == "langchain"
        assert not any(key.startswith("langflow.component.") for key in langchain_span["attributes"])

    @pytest.mark.parametrize(
        ("span_id", "expected"),
        [("Echo-x1", 1), ("Echo-x1#2", 2), ("Echo-x1#12", 12), ("Echo-x1#", 1), ("Other-1#3", 1)],
    )
    def test_component_execution_number(self, span_id, expected):
        assert component_execution_number(span_id, "Echo-x1") == expected


# ---------------------------------------------------------------------------
# _map_trace_type
# ---------------------------------------------------------------------------


class TestMapTraceType:
    @pytest.mark.parametrize(
        ("input_type", "expected"),
        [
            ("chain", SpanType.CHAIN),
            ("llm", SpanType.LLM),
            ("tool", SpanType.TOOL),
            ("retriever", SpanType.RETRIEVER),
            ("embedding", SpanType.EMBEDDING),
            ("parser", SpanType.PARSER),
            ("agent", SpanType.AGENT),
            ("CHAIN", SpanType.CHAIN),
            ("LLM", SpanType.LLM),
            ("unknown_type", SpanType.CHAIN),  # fallback
            ("", SpanType.CHAIN),  # fallback
        ],
    )
    def test_map_trace_type(self, input_type, expected):
        assert NativeTracer._map_trace_type(input_type) == expected


# ---------------------------------------------------------------------------
# end() — scheduling flush task
# ---------------------------------------------------------------------------


class TestEnd:
    @pytest.mark.asyncio
    async def test_end_creates_flush_task(self):
        tracer = _make_tracer()
        tracer.add_trace("comp-1", "Comp (comp-1)", "chain", {})
        tracer.end_trace("comp-1", "Comp", outputs={"out": "val"})

        with patch.object(tracer, "_flush_to_database", new_callable=AsyncMock) as mock_flush:
            mock_flush.return_value = None
            tracer.end(inputs={}, outputs={})
            assert tracer._flush_task is not None
            await tracer._flush_task

        mock_flush.assert_called_once()

    @pytest.mark.asyncio
    async def test_end_noop_when_not_ready(self):
        with patch.dict(os.environ, {"LANGFLOW_NATIVE_TRACING": "false"}):
            tracer = _make_tracer()
        tracer.end(inputs={}, outputs={})
        assert tracer._flush_task is None

    def test_end_logs_error_when_no_event_loop(self):
        tracer = _make_tracer()
        tracer.add_trace("comp-1", "Comp (comp-1)", "chain", {})
        tracer.end_trace("comp-1", "Comp")

        with patch("langflow.services.tracing.native.logger") as mock_logger:
            with patch("asyncio.get_running_loop", side_effect=RuntimeError("no loop")):
                tracer.end(inputs={}, outputs={})
            mock_logger.error.assert_called_once()
            assert tracer._flush_task is None


# ---------------------------------------------------------------------------
# wait_for_flush
# ---------------------------------------------------------------------------


class TestWaitForFlush:
    @pytest.mark.asyncio
    async def test_wait_for_flush_awaits_task(self):
        tracer = _make_tracer()
        completed = []

        async def fake_flush():
            completed.append(True)

        tracer._flush_task = asyncio.create_task(fake_flush())
        await tracer.wait_for_flush()
        assert completed == [True]

    @pytest.mark.asyncio
    async def test_wait_for_flush_noop_when_no_task(self):
        tracer = _make_tracer()
        # Should not raise
        await tracer.wait_for_flush()

    @pytest.mark.asyncio
    async def test_wait_for_flush_swallows_task_exception(self):
        tracer = _make_tracer()

        async def failing_flush():
            msg = "flush error"
            raise RuntimeError(msg)

        tracer._flush_task = asyncio.create_task(failing_flush())
        # Should not raise
        await tracer.wait_for_flush()


# ---------------------------------------------------------------------------
# _flush_to_database
# ---------------------------------------------------------------------------


class TestFlushToDatabase:
    @pytest.mark.asyncio
    async def test_flush_invalid_flow_id_logs_error_and_continues(self):
        tracer = _make_tracer(flow_id="not-a-uuid")
        tracer.add_trace("comp-1", "Comp (comp-1)", "chain", {})
        tracer.end_trace("comp-1", "Comp")

        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("langflow.services.tracing.native.logger") as mock_logger,
            patch("lfx.services.deps.session_scope", return_value=mock_session),
        ):
            await tracer._flush_to_database()

        mock_logger.error.assert_called_once()
        # Verify it continued and attempted to persist with a sentinel flow_id
        assert mock_session.merge.call_count >= 2

    @pytest.mark.asyncio
    async def test_flush_writes_trace_and_spans(self):
        flow_id = str(uuid4())
        tracer = _make_tracer(flow_id=flow_id)
        tracer.add_trace("comp-1", "Comp (comp-1)", "chain", {"in": "val"})
        tracer.end_trace("comp-1", "Comp", outputs={"out": "result"})

        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        with patch("lfx.services.deps.session_scope", return_value=mock_session):
            await tracer._flush_to_database()

        # merge should be called at least twice: once for trace, once for span
        assert mock_session.merge.call_count >= 2

    @pytest.mark.asyncio
    async def test_flush_uses_uuid5_for_non_uuid_span_id(self):
        flow_id = str(uuid4())
        tracer = _make_tracer(flow_id=flow_id)
        # Manually add a completed span with a non-UUID string id
        tracer.completed_spans.append(
            {
                "id": "not-a-uuid-string",
                "name": "Span",
                "span_type": SpanType.CHAIN,
                "inputs": {},
                "outputs": None,
                "start_time": datetime.now(tz=timezone.utc),
                "end_time": datetime.now(tz=timezone.utc),
                "latency_ms": 10,
                "status": SpanStatus.OK,
                "error": None,
                "attributes": {},
            }
        )

        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        with patch("lfx.services.deps.session_scope", return_value=mock_session):
            # Should not raise even with non-UUID span id
            await tracer._flush_to_database()

        assert mock_session.merge.call_count >= 1

    @pytest.mark.asyncio
    async def test_flush_error_status_when_span_has_error(self):
        flow_id = str(uuid4())
        tracer = _make_tracer(flow_id=flow_id)
        tracer.add_trace("comp-1", "Comp (comp-1)", "chain", {})
        tracer.end_trace("comp-1", "Comp", error=ValueError("boom"))

        captured_traces = []

        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        async def capture_merge(obj):
            captured_traces.append(obj)

        mock_session.merge = capture_merge

        with patch("lfx.services.deps.session_scope", return_value=mock_session):
            await tracer._flush_to_database()

        # First merged object is the TraceTable
        from langflow.services.database.models.traces.model import TraceTable

        trace_obj = next((o for o in captured_traces if isinstance(o, TraceTable)), None)
        assert trace_obj is not None
        assert trace_obj.status == SpanStatus.ERROR

    @pytest.mark.asyncio
    async def test_flush_calculates_total_tokens_from_spans(self):
        flow_id = str(uuid4())
        tracer = _make_tracer(flow_id=flow_id)
        tracer.completed_spans = [
            {
                "id": str(uuid4()),
                "name": "Span1",
                "span_type": SpanType.LLM,
                "inputs": {},
                "outputs": None,
                "start_time": datetime.now(tz=timezone.utc),
                "end_time": datetime.now(tz=timezone.utc),
                "latency_ms": 10,
                "status": SpanStatus.OK,
                "error": None,
                "attributes": {"gen_ai.usage.input_tokens": 30, "gen_ai.usage.output_tokens": 20},
                "span_source": "langchain",
            },
            {
                "id": str(uuid4()),
                "name": "Span2",
                "span_type": SpanType.LLM,
                "inputs": {},
                "outputs": None,
                "start_time": datetime.now(tz=timezone.utc),
                "end_time": datetime.now(tz=timezone.utc),
                "latency_ms": 5,
                "status": SpanStatus.OK,
                "error": None,
                "attributes": {"gen_ai.usage.input_tokens": 20, "gen_ai.usage.output_tokens": 10},
                "span_source": "langchain",
            },
        ]

        captured_traces = []
        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        async def capture_merge(obj):
            captured_traces.append(obj)

        mock_session.merge = capture_merge

        with patch("lfx.services.deps.session_scope", return_value=mock_session):
            await tracer._flush_to_database()

        from langflow.services.database.models.traces.model import TraceTable

        trace_obj = next((o for o in captured_traces if isinstance(o, TraceTable)), None)
        assert trace_obj is not None
        assert trace_obj.total_tokens == 80


# ---------------------------------------------------------------------------
# add_langchain_span / end_langchain_span
# ---------------------------------------------------------------------------


class TestLangchainSpans:
    def test_add_langchain_span_stores_span(self):
        tracer = _make_tracer()
        span_id = uuid4()
        tracer.add_langchain_span(
            span_id=span_id,
            name="ChatOpenAI gpt-4",
            span_type="llm",
            inputs={"prompts": ["hello"]},
            model_name="gpt-4",
        )
        assert span_id in tracer.langchain_spans
        assert tracer.langchain_spans[span_id]["model_name"] == "gpt-4"

    def test_add_langchain_span_noop_when_not_ready(self):
        with patch.dict(os.environ, {"LANGFLOW_NATIVE_TRACING": "false"}):
            tracer = _make_tracer()
        span_id = uuid4()
        tracer.add_langchain_span(span_id, "LLM", "llm", {})
        assert span_id not in tracer.langchain_spans

    def test_end_langchain_span_moves_to_completed(self):
        tracer = _make_tracer()
        span_id = uuid4()
        tracer.add_langchain_span(span_id, "ChatOpenAI gpt-4", "llm", {"prompts": ["hi"]})
        tracer.end_langchain_span(
            span_id=span_id,
            outputs={"text": "response"},
            prompt_tokens=10,
            completion_tokens=20,
            total_tokens=30,
        )

        assert span_id not in tracer.langchain_spans
        assert len(tracer.completed_spans) == 1
        span = tracer.completed_spans[0]
        assert span["status"] == SpanStatus.OK
        assert span["attributes"]["gen_ai.usage.input_tokens"] == 10
        assert span["attributes"]["gen_ai.usage.output_tokens"] == 20

    def test_end_langchain_span_with_error(self):
        tracer = _make_tracer()
        span_id = uuid4()
        tracer.add_langchain_span(span_id, "LLM", "llm", {})
        tracer.end_langchain_span(span_id, error="timeout error")

        span = tracer.completed_spans[0]
        assert span["status"] == SpanStatus.ERROR
        assert span["error"] == "timeout error"

    @pytest.mark.parametrize(
        ("error", "status", "text"),
        [(TimeoutError(), SpanStatus.ERROR, "TimeoutError"), (asyncio.CancelledError(), SpanStatus.OK, "")],
    )
    def test_step_that_ends_with_an_error_without_a_message(self, error, status, text):
        """LangChain reports a stopped run as CancelledError(). Stopping a run isn't a failure."""
        tracer = _make_tracer()
        callback = tracer.get_langchain_callback()
        run_id = uuid4()
        callback.on_chain_start({}, {}, run_id=run_id)
        callback.on_chain_error(error, run_id=run_id)

        [span] = tracer.completed_spans
        assert (span["status"], span["error"]) == (status, text)

    def test_end_langchain_span_accumulates_tokens_to_component(self):
        tracer = _make_tracer()
        tracer._current_component_id = "comp-1"
        span_id = uuid4()
        tracer.add_langchain_span(span_id, "LLM", "llm", {})
        tracer.end_langchain_span(
            span_id,
            prompt_tokens=5,
            completion_tokens=10,
            total_tokens=15,
        )

        assert tracer._component_tokens["comp-1"]["gen_ai.usage.input_tokens"] == 5
        assert tracer._component_tokens["comp-1"]["gen_ai.usage.output_tokens"] == 10

    def test_end_langchain_span_noop_for_unknown_span_id(self):
        tracer = _make_tracer()
        tracer.end_langchain_span(uuid4())
        assert len(tracer.completed_spans) == 0

    def test_end_langchain_span_noop_when_not_ready(self):
        with patch.dict(os.environ, {"LANGFLOW_NATIVE_TRACING": "false"}):
            tracer = _make_tracer()
        tracer.end_langchain_span(uuid4())
        assert len(tracer.completed_spans) == 0

    def test_end_langchain_span_includes_model_name_in_attributes(self):
        tracer = _make_tracer()
        span_id = uuid4()
        tracer.add_langchain_span(span_id, "ChatOpenAI gpt-4", "llm", {}, model_name="gpt-4")
        tracer.end_langchain_span(span_id)

        span = tracer.completed_spans[0]
        assert span["attributes"]["gen_ai.response.model"] == "gpt-4"


# ---------------------------------------------------------------------------
# get_langchain_callback
# ---------------------------------------------------------------------------


class TestGetLangchainCallback:
    def test_returns_none_when_not_ready(self):
        with patch.dict(os.environ, {"LANGFLOW_NATIVE_TRACING": "false"}):
            tracer = _make_tracer()
        assert tracer.get_langchain_callback() is None

    def test_returns_callback_handler_when_ready(self):
        tracer = _make_tracer()
        callback = tracer.get_langchain_callback()
        assert callback is not None
        from langflow.services.tracing.native_callback import NativeCallbackHandler

        assert isinstance(callback, NativeCallbackHandler)

    def test_callback_has_parent_span_id_when_component_active(self):
        from langflow.services.tracing.native_callback import NativeCallbackHandler

        tracer = _make_tracer()
        tracer._current_component_id = "comp-1"
        callback = tracer.get_langchain_callback()
        assert callback is not None
        assert isinstance(callback, NativeCallbackHandler)
        assert callback.parent_span_id is not None

    def test_callback_has_no_parent_span_id_when_no_component(self):
        from langflow.services.tracing.native_callback import NativeCallbackHandler

        tracer = _make_tracer()
        tracer._current_component_id = None
        callback = tracer.get_langchain_callback()
        assert callback is not None
        assert isinstance(callback, NativeCallbackHandler)
        assert callback.parent_span_id is None

    def test_agent_called_as_a_tool_records_each_step_once(self):
        """An agent that is a tool of another agent brings its own callback into the call."""
        tracer = _make_tracer()
        outer, inner = tracer.get_langchain_callback(), tracer.get_langchain_callback()
        helper = StateGraph(dict).add_node("think", lambda state: state).add_edge(START, "think").compile(name="helper")
        ask = StructuredTool.from_function(
            func=lambda: helper.invoke({"go": 1}, {"callbacks": [inner]}), name="ask", description="Ask the helper"
        )
        ask.invoke({}, {"callbacks": [outer]})

        node, graph, tool = tracer.completed_spans
        assert tool["span_type"] == SpanType.TOOL
        assert str(graph["parent_span_id"]) == tool["id"]
        assert str(node["parent_span_id"]) == graph["id"]


# ---------------------------------------------------------------------------
# _topological_sort_spans
# ---------------------------------------------------------------------------


class TestTopologicalSortSpans:
    """Verify that spans are sorted so parents appear before children.

    This is critical for PostgreSQL which enforces FK constraints at INSERT time.
    """

    @staticmethod
    def _make_span(span_id, parent_id=None) -> tuple[dict, UUID, UUID | None]:
        """Helper to create a resolved (span_data, span_uuid, parent_uuid) tuple."""
        span_data = {"id": str(span_id), "name": f"span-{span_id}"}
        return (span_data, span_id, parent_id)

    def test_no_parents(self):
        a, b, c = uuid4(), uuid4(), uuid4()
        items = [self._make_span(a), self._make_span(b), self._make_span(c)]
        result = topological_sort_spans(items)
        assert [r[1] for r in result] == [a, b, c]

    def test_child_after_parent(self):
        parent_id = uuid4()
        child_id = uuid4()
        # Child comes first in the input list
        items = [self._make_span(child_id, parent_id), self._make_span(parent_id)]
        result = topological_sort_spans(items)
        uuids = [r[1] for r in result]
        assert uuids.index(parent_id) < uuids.index(child_id)

    def test_deep_nesting(self):
        root = uuid4()
        mid = uuid4()
        leaf = uuid4()
        # Reverse order: leaf, mid, root
        items = [
            self._make_span(leaf, mid),
            self._make_span(mid, root),
            self._make_span(root),
        ]
        result = topological_sort_spans(items)
        uuids = [r[1] for r in result]
        assert uuids.index(root) < uuids.index(mid) < uuids.index(leaf)

    def test_parent_outside_batch(self):
        """Spans referencing a missing parent are detached before insertion."""
        external_parent = uuid4()
        child_id = uuid4()
        items = [self._make_span(child_id, external_parent)]
        result = topological_sort_spans(items)
        assert len(result) == 1
        assert result[0][1] == child_id
        assert result[0][2] is None

    def test_mixed_roots_and_children(self):
        root_a = uuid4()
        child_a = uuid4()
        root_b = uuid4()
        items = [
            self._make_span(child_a, root_a),
            self._make_span(root_b),
            self._make_span(root_a),
        ]
        result = topological_sort_spans(items)
        uuids = [r[1] for r in result]
        assert uuids.index(root_a) < uuids.index(child_a)

    def test_cycle_two_node(self):
        """Spans forming a 2-node cycle should not cause errors or drop spans."""
        a = uuid4()
        b = uuid4()
        items = [
            self._make_span(a, b),
            self._make_span(b, a),
        ]
        result = topological_sort_spans(items)
        # Ensure all spans are present and no infinite loop / exception occurs.
        uuids = [r[1] for r in result]
        assert len(uuids) == 2
        assert set(uuids) == {a, b}

    def test_self_parent_span(self):
        """A span that lists itself as its own parent should still be returned."""
        span_id = uuid4()
        items = [
            self._make_span(span_id, span_id),
        ]
        result = topological_sort_spans(items)
        uuids = [r[1] for r in result]
        assert len(uuids) == 1
        assert uuids[0] == span_id

    def test_empty_input(self):
        result = topological_sort_spans([])
        assert result == []

    def test_cycle_does_not_mutate_original_span_data(self):
        """Verify cycle resolution doesn't mutate the original span dicts."""
        a = uuid4()
        b = uuid4()
        span_a = {"id": str(a), "name": "span-a", "parent_span_id": b}
        span_b = {"id": str(b), "name": "span-b", "parent_span_id": a}
        items = [(span_a, a, b), (span_b, b, a)]
        topological_sort_spans(items)
        # Original dicts should retain their parent_span_id values
        assert span_a["parent_span_id"] == b
        assert span_b["parent_span_id"] == a


# ---------------------------------------------------------------------------
# resolve_span_uuids
# ---------------------------------------------------------------------------


class TestResolveSpanUuids:
    """Verify UUID resolution for span IDs and parent IDs."""

    def test_valid_uuid_string_id(self):
        trace_id = uuid4()
        span_id = uuid4()
        spans = [{"id": str(span_id), "name": "span"}]
        result = resolve_span_uuids(spans, trace_id)
        assert len(result) == 1
        assert result[0][1] == span_id
        assert result[0][2] is None

    def test_non_uuid_string_id_uses_uuid5(self):
        from uuid import uuid5 as _uuid5

        from langflow.services.tracing.span_sorting import LANGFLOW_SPAN_NAMESPACE

        trace_id = uuid4()
        spans = [{"id": "not-a-uuid", "name": "span"}]
        result = resolve_span_uuids(spans, trace_id)
        expected = _uuid5(LANGFLOW_SPAN_NAMESPACE, f"{trace_id}-not-a-uuid")
        assert result[0][1] == expected

    def test_parent_as_uuid_instance(self):
        trace_id = uuid4()
        span_id = uuid4()
        parent_id = uuid4()
        spans = [{"id": str(span_id), "name": "span", "parent_span_id": parent_id}]
        result = resolve_span_uuids(spans, trace_id)
        assert result[0][2] == parent_id

    def test_parent_as_valid_uuid_string(self):
        trace_id = uuid4()
        span_id = uuid4()
        parent_id = uuid4()
        spans = [{"id": str(span_id), "name": "span", "parent_span_id": str(parent_id)}]
        result = resolve_span_uuids(spans, trace_id)
        assert result[0][2] == parent_id

    def test_parent_as_non_uuid_string(self):
        from uuid import uuid5 as _uuid5

        from langflow.services.tracing.span_sorting import LANGFLOW_SPAN_NAMESPACE

        trace_id = uuid4()
        span_id = uuid4()
        spans = [{"id": str(span_id), "name": "span", "parent_span_id": "invalid-parent"}]
        result = resolve_span_uuids(spans, trace_id)
        expected_parent = _uuid5(LANGFLOW_SPAN_NAMESPACE, f"{trace_id}-invalid-parent")
        assert result[0][2] == expected_parent

    def test_no_parent_span_id_key(self):
        trace_id = uuid4()
        span_id = uuid4()
        spans = [{"id": str(span_id), "name": "span"}]
        result = resolve_span_uuids(spans, trace_id)
        assert result[0][2] is None

    def test_empty_input(self):
        result = resolve_span_uuids([], uuid4())
        assert result == []


# ---------------------------------------------------------------------------
# _flush_to_database with parent/child spans
# ---------------------------------------------------------------------------


class TestFlushParentChildOrder:
    @pytest.mark.asyncio
    async def test_flush_inserts_parent_before_child(self):
        """Verify that the DB merge order respects parent -> child ordering."""
        flow_id = str(uuid4())
        tracer = _make_tracer(flow_id=flow_id)

        parent_uuid = uuid4()
        child_uuid = uuid4()

        # Deliberately add child first to simulate the problematic ordering
        tracer.completed_spans = [
            {
                "id": str(child_uuid),
                "name": "Child Span",
                "span_type": SpanType.CHAIN,
                "inputs": {},
                "outputs": None,
                "start_time": datetime.now(tz=timezone.utc),
                "end_time": datetime.now(tz=timezone.utc),
                "latency_ms": 5,
                "status": SpanStatus.OK,
                "error": None,
                "attributes": {},
                "span_source": "component",
                "parent_span_id": parent_uuid,
            },
            {
                "id": str(parent_uuid),
                "name": "Parent Span",
                "span_type": SpanType.CHAIN,
                "inputs": {},
                "outputs": None,
                "start_time": datetime.now(tz=timezone.utc),
                "end_time": datetime.now(tz=timezone.utc),
                "latency_ms": 10,
                "status": SpanStatus.OK,
                "error": None,
                "attributes": {},
                "span_source": "component",
            },
        ]

        merged_objects = []
        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        async def capture_merge(obj):
            merged_objects.append(obj)

        mock_session.merge = capture_merge

        with patch("lfx.services.deps.session_scope", return_value=mock_session):
            await tracer._flush_to_database()

        from langflow.services.database.models.traces.model import SpanTable

        span_objects = [o for o in merged_objects if isinstance(o, SpanTable)]
        assert len(span_objects) == 2
        # Parent (no parent_span_id) must come before child
        assert span_objects[0].id == parent_uuid
        assert span_objects[1].id == child_uuid
        assert span_objects[1].parent_span_id == parent_uuid

    async def test_flush_detaches_span_from_missing_parent(self):
        """A missing parent must not leave an invalid self-referential FK."""
        tracer = _make_tracer(flow_id=str(uuid4()))
        tracer.completed_spans = [
            {
                "id": str(uuid4()),
                "name": "Orphan Span",
                "span_type": SpanType.CHAIN,
                "inputs": {},
                "outputs": None,
                "start_time": datetime.now(tz=timezone.utc),
                "end_time": datetime.now(tz=timezone.utc),
                "latency_ms": 5,
                "status": SpanStatus.OK,
                "error": None,
                "attributes": {},
                "span_source": "langchain",
                "parent_span_id": uuid4(),
            }
        ]

        merged_objects = []
        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)

        async def capture_merge(obj):
            merged_objects.append(obj)

        mock_session.merge = capture_merge

        with patch("lfx.services.deps.session_scope", return_value=mock_session):
            await tracer._flush_to_database()

        from langflow.services.database.models.traces.model import SpanTable

        span_objects = [obj for obj in merged_objects if isinstance(obj, SpanTable)]
        assert len(span_objects) == 1
        assert span_objects[0].parent_span_id is None
