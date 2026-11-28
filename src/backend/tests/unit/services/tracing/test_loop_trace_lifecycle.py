"""Regression tests for Loop trace lifecycle behavior (issue #16312)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections import defaultdict
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from tests.unit.services.tracing.test_langfuse_orphan_generation import _build_real_langfuse_client_or_skip

LOOP_ITEMS = ["first", "second", "third"]
LOOP_FLOW_SPEC = """\
name: Loop Trace
nodes:
  CL: CreateList
  L: LoopComponent
  P: ParserComponent
  TC: TypeConverterComponent
  POST: ParserComponent
  O: ChatOutput
edges:
  CL.list -> L.data
  L.item -> P.input_data
  P.parsed_text -> TC.input_data
  TC.data_output -> L.item
  L.done -> POST.input_data
  POST.parsed_text -> O.input_value
config:
  P.mode: Stringify
  TC.output_type: JSON
"""


@pytest.fixture(autouse=True)
def langfuse_env_vars():
    """Set fake credentials so the in-memory Langfuse tracer can initialize."""
    with patch.dict(
        os.environ,
        {
            "LANGFUSE_SECRET_KEY": "sk-lf-test",  # pragma: allowlist secret
            "LANGFUSE_PUBLIC_KEY": "pk-lf-test",
            "LANGFUSE_HOST": "http://localhost:3000",
        },
    ):
        yield


@pytest.fixture(autouse=True)
def reset_langfuse_shared_client():
    """Keep the cached Langfuse client isolated between tracing tests."""
    from langflow.services.tracing.langfuse import _reset_shared_client_for_tests

    _reset_shared_client_for_tests()
    yield
    _reset_shared_client_for_tests()


def _build_loop_flow() -> dict:
    """Build a multi-iteration Loop fixture with saved input data."""
    from lfx.graph.flow_builder.builder import build_flow_from_spec

    id_counts: defaultdict[str, int] = defaultdict(int)

    def stable_id(component_type: str) -> str:
        id_counts[component_type] += 1
        return f"{component_type}-{id_counts[component_type]:05d}"

    with patch("lfx.graph.flow_builder.component._generate_id", side_effect=stable_id):
        built = build_flow_from_spec(LOOP_FLOW_SPEC)

    assert "flow" in built, f"Expected flow, got: {built}"
    create_list_id = built["node_id_map"]["CL"]
    create_list_node = next(node for node in built["flow"]["data"]["nodes"] if node["id"] == create_list_id)
    create_list_node["data"]["node"]["template"]["texts"]["value"] = LOOP_ITEMS.copy()
    return built


def _loop_flow_json(built: dict | None = None) -> str:
    """Serialize the flow with Create List input stored in its template."""
    from langflow.services.database.models.flow.model import FlowCreate

    built = built or _build_loop_flow()
    return json.dumps(FlowCreate(**built["flow"]).model_dump(mode="json"))


class _InertTracer:
    """A provider placeholder whose readiness stays false after construction."""

    ready = False

    def __init__(self, **kwargs) -> None:
        pass


@contextlib.contextmanager
def _real_tracing_service():
    """Install the production tracing service with an in-memory Langfuse exporter."""
    pytest.importorskip("langfuse")
    import langflow.services.tracing.langfuse as langfuse_module
    from langflow.services.tracing.langfuse import LangFuseTracer
    from langflow.services.tracing.service import TracingService
    from lfx.services.settings.base import Settings
    from lfx.services.settings.service import SettingsService
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    client = _build_real_langfuse_client_or_skip(provider)

    settings = Settings()
    settings.deactivate_tracing = False
    service = TracingService(SettingsService(settings, MagicMock()))
    start_tracers = AsyncMock(wraps=service.start_tracers)
    end_event = asyncio.Event()
    real_end_tracers = service.end_tracers

    async def signal_end(*args, **kwargs):
        try:
            return await real_end_tracers(*args, **kwargs)
        finally:
            end_event.set()

    end_tracers = AsyncMock(wraps=signal_end)
    stop_worker = AsyncMock(wraps=service._stop)
    service.start_tracers = start_tracers
    service.end_tracers = end_tracers
    service._stop = stop_worker

    try:
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                patch.object(langfuse_module, "_get_or_create_shared_client", lambda config: client)  # noqa: ARG005
            )
            stack.enter_context(
                patch("langflow.services.tracing.service._get_langfuse_tracer", return_value=LangFuseTracer)
            )
            stack.enter_context(patch("lfx.services.deps.get_tracing_service", return_value=service))
            stack.enter_context(patch("lfx.graph.graph.base.get_tracing_service", return_value=service))
            for name in ("langsmith", "langwatch", "arize_phoenix", "opik", "traceloop", "native", "openlayer"):
                stack.enter_context(
                    patch(f"langflow.services.tracing.service._get_{name}_tracer", return_value=_InertTracer)
                )
            yield service, exporter, start_tracers, end_tracers, stop_worker, end_event
    finally:
        client.shutdown()


def _assert_worker_stopped(start_tracers, end_tracers, stop_worker) -> None:
    assert start_tracers.await_count == 1
    assert end_tracers.await_count == 1
    assert stop_worker.await_count == 1
    trace_context = stop_worker.await_args.args[0]
    assert trace_context.running is False
    assert trace_context.worker_task is None


def _assert_loop_spans(exporter, built: dict) -> None:
    spans = exporter.get_finished_spans()
    loop_parser_id = built["node_id_map"]["P"]
    post_loop_parser_id = built["node_id_map"]["POST"]
    component_ids = {span.attributes.get("langfuse.observation.metadata.component_id") for span in spans}

    assert loop_parser_id in component_ids, "loop-body Parser span was not persisted"
    assert post_loop_parser_id in component_ids, "post-Loop Parser span was not persisted"
    assert spans
    assert len({span.context.trace_id for span in spans}) == 1


@pytest.mark.asyncio
async def test_multi_iteration_loop_reuses_parent_trace_and_cleans_worker() -> None:
    """Persist Loop spans under one parent trace and stop the worker at trace end."""
    from lfx.graph.graph.base import Graph

    built = _build_loop_flow()
    graph = Graph.from_payload(
        built["flow"],
        flow_id=str(uuid4()),
        flow_name="Loop Trace",
        user_id="test-user",
    )
    with _real_tracing_service() as (_service, exporter, start_tracers, end_tracers, stop_worker, end_event):
        graph._tracing_service = _service
        graph._tracing_service_initialized = True
        graph.session_id = "loop-session"
        graph.prepare()

        [result async for result in graph.async_start(config={"output": {"cache": False}})]
        await asyncio.gather(*graph._end_trace_tasks)
        await asyncio.wait_for(end_event.wait(), timeout=10)

        loop = graph.get_vertex(built["node_id_map"]["L"]).custom_component
        assert len(loop.ctx[f"{loop._id}_data"]) == 3
        assert len(loop.ctx[f"{loop._id}_aggregated"]) == 3

        _assert_worker_stopped(start_tracers, end_tracers, stop_worker)
        _assert_loop_spans(exporter, built)

        spans = exporter.get_finished_spans()
        assert sum(span.name == "Type Convert" for span in spans) >= 3
        assert any(span.name == "Chat Output" for span in spans)


@pytest.mark.asyncio
@pytest.mark.parametrize("entrypoint", ["run", "build"])
async def test_loop_trace_lifecycle_through_http(client, logged_in_headers, created_api_key, entrypoint) -> None:
    """Verify run and build-stream endpoints execute the Loop and persist its spans."""
    from tests.unit.build_utils import build_flow, create_flow, get_build_events

    built = _build_loop_flow()
    flow_id = await create_flow(client, _loop_flow_json(built), logged_in_headers)

    with _real_tracing_service() as (_service, exporter, start_tracers, end_tracers, stop_worker, end_event):
        if entrypoint == "run":
            response = await client.post(
                f"api/v1/run/{flow_id}",
                json={
                    "input_value": "",
                    "input_type": "text",
                    "output_type": "text",
                    "tweaks": {},
                    "stream": False,
                },
                headers={"x-api-key": created_api_key.api_key},
            )
            assert response.status_code == 200, response.text
        else:
            build_response = await build_flow(client, flow_id, logged_in_headers)
            events_response = await get_build_events(client, build_response["job_id"], logged_in_headers)
            assert events_response.status_code == 200, events_response.text
            events = [json.loads(line) for line in events_response.text.splitlines() if line.strip()]
            assert any(event.get("event") == "end" for event in events)

        await asyncio.wait_for(end_event.wait(), timeout=10)
        _assert_worker_stopped(start_tracers, end_tracers, stop_worker)
        _assert_loop_spans(exporter, built)


@pytest.mark.asyncio
async def test_failing_loop_ends_parent_trace_with_error(
    monkeypatch, client, logged_in_headers, created_api_key
) -> None:
    """Pass a loop-body failure to end_tracers and stop the trace worker."""
    from lfx.graph.graph.base import Graph

    from tests.unit.build_utils import create_flow

    built = _build_loop_flow()
    flow_id = await create_flow(client, _loop_flow_json(built), logged_in_headers)
    loop_parser_id = built["node_id_map"]["P"]
    loop_body_error = "loop body failed"
    original_build_vertex = Graph.build_vertex

    async def fail_loop_body(graph, vertex_id, **kwargs):
        if vertex_id == loop_parser_id:
            raise RuntimeError(loop_body_error)
        return await original_build_vertex(graph, vertex_id, **kwargs)

    monkeypatch.setattr(Graph, "build_vertex", fail_loop_body)

    with _real_tracing_service() as (_service, _exporter, start_tracers, end_tracers, stop_worker, end_event):
        response = await client.post(
            f"api/v1/run/{flow_id}",
            json={
                "input_value": "",
                "input_type": "text",
                "output_type": "text",
                "tweaks": {},
                "stream": False,
            },
            headers={"x-api-key": created_api_key.api_key},
        )
        assert response.status_code == 500, response.text
        await asyncio.wait_for(end_event.wait(), timeout=10)

        _assert_worker_stopped(start_tracers, end_tracers, stop_worker)
        end_args = end_tracers.await_args.args
        end_kwargs = end_tracers.await_args.kwargs
        error = end_kwargs.get("error", end_args[1] if len(end_args) > 1 else None)
        assert isinstance(error, Exception)
        assert loop_body_error in str(error)
