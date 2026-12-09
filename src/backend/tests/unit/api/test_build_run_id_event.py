"""A canvas build tells the client which run it is, and that run is the one the tracer records.

The run inspector reads component records by run ID. Before ``vertices_sorted`` carried
``run_id``, the canvas only knew the queue job ID, which is not the ID the trace is stored under.
A foreground build also started its tracers under one ID and then moved the graph to another.
This drives the real build route with the native tracer on and reads the record back through
the inspector API.
"""

from __future__ import annotations

import asyncio
import json
from uuid import UUID

import pytest
from langflow.services.database.models.traces.model import TraceTable
from langflow.services.deps import get_queue_service, session_scope
from langflow.services.tracing.service import TracingService

from tests.unit.build_utils import build_flow, create_flow, get_build_events

_VENDOR_TRACERS = ("langsmith", "langwatch", "langfuse", "arize_phoenix", "opik", "traceloop", "openlayer")


@pytest.fixture
def deactivate_tracing(monkeypatch):
    """Overrides the suite-wide autouse fixture: the app under test must trace for real."""
    monkeypatch.setenv("LANGFLOW_DEACTIVATE_TRACING", "false")
    yield
    monkeypatch.undo()


@pytest.fixture
def native_tracing_only(client, monkeypatch) -> TracingService:  # noqa: ARG001 - the app must be up first
    from lfx.services.deps import get_tracing_service

    service = get_tracing_service()
    assert isinstance(service, TracingService)
    assert not service.deactivated
    for name in _VENDOR_TRACERS:
        monkeypatch.setattr(service, f"_initialize_{name}_tracer", lambda _context: None)
    monkeypatch.setenv("LANGFLOW_NATIVE_TRACING", "true")
    return service


@pytest.mark.usefixtures("native_tracing_only")
async def test_vertices_sorted_names_the_run_the_trace_is_recorded_under(
    client, json_memory_chatbot_no_llm, logged_in_headers
):
    flow_id = await create_flow(client, json_memory_chatbot_no_llm, logged_in_headers)
    job_id = (await build_flow(client, flow_id, logged_in_headers, json={"inputs": {"input_value": "hello"}}))["job_id"]
    _, _, job_task, _ = get_queue_service().get_queue_data(job_id)
    events = await get_build_events(client, job_id, logged_in_headers)
    assert events.status_code == 200, events.text
    parsed = [json.loads(line) for line in events.text.splitlines() if line.strip()]
    sorted_event = next(event for event in parsed if event.get("event") == "vertices_sorted")

    run_id = sorted_event["data"]["run_id"]
    assert run_id

    # The job drains its callbacks, including the trace flush, after the stream closes.
    await asyncio.wait_for(asyncio.shield(job_task), timeout=15)
    async with session_scope() as session:
        trace = await session.get(TraceTable, UUID(run_id))
    assert trace is not None
    assert trace.flow_id == flow_id

    record = await client.get(
        f"api/v1/monitor/runs/{run_id}/components/ChatInput-vsgM1",
        params={"flow_id": str(flow_id)},
        headers=logged_in_headers,
    )
    assert record.status_code == 200, record.text
    body = record.json()
    assert body["state"] == "recorded"
    assert body["resolved_by"] == "attribute"
    [execution] = body["executions"]
    assert execution["outputs_recorded"] is True
    assert execution["inputs"]["value"]["input_value"] == "hello"
    assert execution["outputs"]["value"]["message"]["text"] == "hello"
