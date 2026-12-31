"""A completed job may remain available for polling long after tracing ends."""

import asyncio
import sys
import uuid
from contextvars import ContextVar

import pytest
from langflow.services.job_queue.service import JobQueueService
from langflow.services.tracing.service import (
    ComponentTraceContext,
    TraceContext,
    component_context_var,
    trace_context_var,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "error", "cancel"])
async def test_queued_task_releases_only_its_own_trace_bindings(outcome):
    queue = JobQueueService()
    run = TraceContext(uuid.uuid4(), "run", "test", None, None)
    component = ComponentTraceContext("id", "component", "chain", None, {"payload": {}})
    marker: ContextVar[str | None] = ContextVar("test_marker", default=None)
    marker_token = marker.set("request")
    run_token = trace_context_var.set(run)
    component_token = component_context_var.set(component)
    started = asyncio.Event()
    seen = []

    async def job():
        seen.append((trace_context_var.get(), component_context_var.get(), marker.get()))
        started.set()
        if outcome == "error":
            msg = "job failed"
            raise ValueError(msg)
        if outcome == "cancel":
            await asyncio.Event().wait()

    try:
        queue.create_queue("job")
        queue.start_job("job", job())
        _, _, task, _ = queue.get_queue_data("job")
        assert task is not None
        await started.wait()
        if outcome == "error":
            with pytest.raises(ValueError, match="job failed"):
                await task
        elif outcome == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await task
        assert seen == [(run, component, "request")]
        assert queue.get_queue_data("job")[2] is task
        assert trace_context_var.get() is run
        assert component_context_var.get() is component
        if sys.version_info >= (3, 12):
            context = task.get_context()
            assert context.get(marker) == "request"
            assert context.get(trace_context_var) is None
            assert context.get(component_context_var) is None
    finally:
        component_context_var.reset(component_token)
        trace_context_var.reset(run_token)
        marker.reset(marker_token)
        await queue.stop()
