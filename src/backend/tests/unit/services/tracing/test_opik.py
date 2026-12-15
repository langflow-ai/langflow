"""Unit tests for the Opik tracer's span hand-off to the Opik client.

``SpanData`` (opik 2.x) carries fields such as ``source`` and ``environment`` that
``Opik.span()`` does not accept, so ending a component trace must not pass the whole
``SpanData.__dict__`` through.
"""

import inspect
import uuid
from unittest.mock import MagicMock

import pytest
from langflow.services.tracing.opik import OpikTracer

Opik = pytest.importorskip("opik").Opik


def _ready_tracer() -> OpikTracer:
    tracer = OpikTracer.__new__(OpikTracer)
    tracer._ready = True
    tracer.opik_trace_id = str(uuid.uuid4())
    tracer.spans = {}
    tracer._distributed_headers = None
    # Bind against the real signature so unknown keyword arguments raise TypeError like Opik.span() does.
    tracer._client = MagicMock(spec=Opik)
    tracer._client.span = MagicMock(side_effect=inspect.signature(Opik.span).bind_partial)
    return tracer


def test_end_trace_passes_only_span_parameters_accepted_by_opik():
    tracer = _ready_tracer()
    tracer.add_trace(
        trace_id="comp-1",
        trace_name="Chat Input (comp-1)",
        trace_type="chain",
        inputs={"input_value": "hi"},
        metadata={"key": "value"},
    )
    span = tracer.spans["comp-1"]

    tracer.end_trace(trace_id="comp-1", trace_name="Chat Input (comp-1)", outputs={"message": "hi"})

    tracer._client.span.assert_called_once()
    kwargs = tracer._client.span.call_args.kwargs
    assert set(kwargs) <= set(inspect.signature(Opik.span).parameters)
    assert kwargs["id"] == span.id
    assert kwargs["trace_id"] == tracer.opik_trace_id
    assert kwargs["name"] == "Chat Input"
    assert kwargs["input"] == {"input_value": "hi"}
    assert kwargs["output"] == {"message": "hi"}
    assert kwargs["metadata"] == {"key": "value"}
    assert kwargs["end_time"] is not None


def test_end_trace_records_error_info():
    tracer = _ready_tracer()
    tracer.add_trace(trace_id="comp-2", trace_name="Model (comp-2)", trace_type="chain", inputs={})

    tracer.end_trace(trace_id="comp-2", trace_name="Model (comp-2)", error=ValueError("boom"))

    kwargs = tracer._client.span.call_args.kwargs
    assert kwargs["error_info"]["exception_type"] == "ValueError"
