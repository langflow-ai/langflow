from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest
from langflow.services.tracing.service import TracingService
from langflow.services.tracing.traceloop import TraceloopTracer, _fill_unknown_model
from opentelemetry import trace
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


@contextmanager
def _mock_withheld():
    yield


@pytest.fixture
def tracer_provider():
    return TracerProvider()


@pytest.fixture
def mock_traceloop_tracer(monkeypatch, tracer_provider):
    monkeypatch.setenv("TRACELOOP_API_KEY", "test-key")
    monkeypatch.setenv("TRACELOOP_BASE_URL", "https://api.traceloop.com")

    monkeypatch.setattr("langflow.services.tracing.traceloop._application_telemetry_withheld", _mock_withheld)
    monkeypatch.setattr("traceloop.sdk.Traceloop.init", MagicMock())
    monkeypatch.setattr("opentelemetry.trace.get_tracer", tracer_provider.get_tracer)

    tracer = TraceloopTracer(
        trace_name="test_flow",
        trace_type="chain",
        project_name="test_project",
        trace_id=uuid.uuid4(),
    )
    assert tracer.ready is True
    return tracer


def test_traceloop_component_context_scope_when_not_ready():
    tracer = TraceloopTracer.__new__(TraceloopTracer)
    tracer._ready = False
    initial_span = trace.get_current_span()
    with tracer.component_context_scope("id", "name"):
        assert trace.get_current_span() == initial_span


def test_traceloop_component_context_scope_activates_and_restores_span(mock_traceloop_tracer, tracer_provider):
    trace_id = "component_123"
    trace_name = "OpenAI Model"

    initial_span = trace.get_current_span()

    with mock_traceloop_tracer.component_context_scope(trace_id, trace_name):
        current_span = trace.get_current_span()
        assert current_span is not None
        assert current_span != initial_span
        assert current_span.is_recording()
        assert trace_id in mock_traceloop_tracer.child_spans
        assert current_span == mock_traceloop_tracer.child_spans[trace_id]

        # A child span created inside the scope should inherit trace_id and have parent = current_span
        otel_tracer = tracer_provider.get_tracer("test")
        with otel_tracer.start_as_current_span("openai.chat") as llm_span:
            assert llm_span.get_span_context().trace_id == current_span.get_span_context().trace_id
            assert llm_span.parent.span_id == current_span.get_span_context().span_id

    # Outside the scope, context should be restored
    assert trace.get_current_span() == initial_span


def test_traceloop_root_span_ignores_ambient_span(monkeypatch, tracer_provider):
    """The flow root must not parent onto the (unexported) HTTP request span."""
    monkeypatch.setenv("TRACELOOP_API_KEY", "test-key")
    monkeypatch.setattr("langflow.services.tracing.traceloop._application_telemetry_withheld", _mock_withheld)
    monkeypatch.setattr("traceloop.sdk.Traceloop.init", MagicMock())
    monkeypatch.setattr("opentelemetry.trace.get_tracer", tracer_provider.get_tracer)

    http_span = tracer_provider.get_tracer("opentelemetry.instrumentation.fastapi").start_span("POST /run")
    with trace.use_span(http_span, end_on_exit=True):
        tracer = TraceloopTracer(trace_name="flow", trace_type="chain", project_name="p", trace_id=uuid.uuid4())

    assert tracer.ready is True
    assert tracer.root_span.parent is None
    assert tracer.root_span.get_span_context().trace_id != http_span.get_span_context().trace_id


def test_traceloop_add_and_end_trace_preserves_scope_span(mock_traceloop_tracer):
    trace_id = "comp_1"
    trace_name = "Custom Component"

    with mock_traceloop_tracer.component_context_scope(trace_id, trace_name):
        span = mock_traceloop_tracer.child_spans[trace_id]
        mock_vertex = MagicMock()
        mock_vertex.id = "vertex_abc"

        mock_traceloop_tracer.add_trace(
            trace_id=trace_id,
            trace_name=trace_name,
            trace_type="tool",
            inputs={"prompt": "hello"},
            metadata={"model": "gpt-4o"},
            vertex=mock_vertex,
        )
        # Should reuse the existing span from component_context_scope
        assert mock_traceloop_tracer.child_spans[trace_id] == span
        assert span.attributes["vertex_id"] == "vertex_abc"
        assert json.loads(span.attributes["inputs"]) == {"prompt": "hello"}

    mock_traceloop_tracer.end_trace(
        trace_id=trace_id,
        trace_name=trace_name,
        outputs={"result": "world"},
    )
    assert trace_id not in mock_traceloop_tracer.child_spans


@pytest.mark.asyncio
async def test_tracing_service_activates_traceloop_scope_during_component_run(monkeypatch, tracer_provider):
    monkeypatch.setenv("TRACELOOP_API_KEY", "test-key")
    monkeypatch.setenv("TRACELOOP_BASE_URL", "https://api.traceloop.com")
    monkeypatch.setattr("langflow.services.tracing.traceloop._application_telemetry_withheld", _mock_withheld)
    monkeypatch.setattr("traceloop.sdk.Traceloop.init", MagicMock())
    monkeypatch.setattr("opentelemetry.trace.get_tracer", tracer_provider.get_tracer)

    settings_service = MagicMock()
    settings_service.settings.deactivate_tracing = False
    tracing_service = TracingService(settings_service=settings_service)

    run_id = uuid.uuid4()
    await tracing_service.start_tracers(
        run_id=run_id,
        run_name="test_run",
        user_id="user_1",
        session_id="session_1",
        project_name="test_project",
    )

    traceloop_tracer = tracing_service.get_tracer("traceloop")
    assert traceloop_tracer is not None
    assert isinstance(traceloop_tracer, TraceloopTracer)
    assert traceloop_tracer.ready is True

    mock_component = MagicMock()
    mock_component.get_vertex.return_value = None
    mock_component.trace_type = "tool"
    mock_component.trace_name = "Component_1"

    async with tracing_service.trace_component(mock_component, "Component_1", {"input": "test"}):
        active_span = trace.get_current_span()
        assert active_span is not None
        assert active_span.is_recording()
        # Create an LLM span inside component execution
        test_tracer = tracer_provider.get_tracer("test_llm")
        with test_tracer.start_as_current_span("watsonx.generate") as llm_span:
            assert llm_span.get_span_context().trace_id == active_span.get_span_context().trace_id
            assert llm_span.parent.span_id == active_span.get_span_context().span_id

    await tracing_service.end_tracers(outputs={"result": "ok"})


@pytest.mark.usefixtures("mock_traceloop_tracer")
def test_traceloop_init_receives_model_postprocess_callback():
    from traceloop.sdk import Traceloop

    assert Traceloop.init.call_args.kwargs["span_postprocess_callback"] is _fill_unknown_model


def test_fill_unknown_model_uses_ls_model_name():
    class UnfreezeAndPostprocess(SpanProcessor):
        # Mirrors what Traceloop does around span_postprocess_callback.
        def on_end(self, span):
            span._attributes._immutable = False
            try:
                _fill_unknown_model(span)
            finally:
                span._attributes._immutable = True

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(UnfreezeAndPostprocess())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("t")

    ls_model = "traceloop.association.properties.ls_model_name"
    with tracer.start_as_current_span(
        "unknown",
        attributes={ls_model: "ibm/granite", "gen_ai.request.model": "unknown", "gen_ai.response.model": "unknown"},
    ):
        pass
    with tracer.start_as_current_span(
        "known",
        attributes={ls_model: "ibm/granite", "gen_ai.request.model": "gpt-4o", "gen_ai.response.model": "gpt-4o-2024"},
    ):
        pass
    with tracer.start_as_current_span("no_ls", attributes={"gen_ai.request.model": "unknown"}):
        pass

    spans = {s.name: s.attributes for s in exporter.get_finished_spans()}
    assert spans["unknown"]["gen_ai.request.model"] == "ibm/granite"
    assert spans["unknown"]["gen_ai.response.model"] == "ibm/granite"
    assert spans["known"]["gen_ai.request.model"] == "gpt-4o"
    assert spans["known"]["gen_ai.response.model"] == "gpt-4o-2024"
    assert spans["no_ls"]["gen_ai.request.model"] == "unknown"
