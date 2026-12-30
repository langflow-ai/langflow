"""The queue keeps a finished job for a grace period, but not the trace of its run, which holds the run's data."""

import asyncio
import gc
import weakref
from unittest.mock import AsyncMock
from uuid import uuid4

import fakeredis.aioredis as fakeredis_aio
import pytest
from langflow.services.job_queue.service import JobQueueService, RedisJobQueueService
from langflow.services.tracing.service import TraceContext, trace_context_var


@pytest.fixture(autouse=True)
def unpaused_database(monkeypatch):
    # These tests have no application database to ask for a maintenance pause.
    monkeypatch.setattr("langflow.api.utils.migration_pause._database_pause_status", AsyncMock(return_value=False))


@pytest.fixture(params=["memory", "redis"])
async def queue_service(request, monkeypatch):
    if request.param == "memory":
        service = JobQueueService()
    else:
        service = RedisJobQueueService()
        monkeypatch.setattr(service, "_make_client", fakeredis_aio.FakeRedis)
    service.start()
    yield service
    await service.stop()


def _start_trace() -> weakref.ref[TraceContext]:
    trace = TraceContext(uuid4(), "run", "project", "user", "session")
    trace_context_var.set(trace)
    return weakref.ref(trace)


def _start_job(service: JobQueueService, coro) -> asyncio.Task:
    job_id = str(uuid4())
    service.create_queue(job_id)
    service.start_job(job_id, coro)
    return service._queues[job_id][2]


async def _wait_until_done(task: asyncio.Task) -> None:
    await asyncio.wait({task})
    if not task.cancelled():
        task.exception()  # retrieved, so that asyncio doesn't log it


async def _is_released(trace: weakref.ref[TraceContext]) -> bool:
    """Whether the trace leaves memory once the short tasks around the job are done, long before the grace period."""
    for _ in range(10):
        gc.collect()
        if trace() is None:
            return True
        await asyncio.sleep(0.05)
    return False


async def _succeed() -> None:
    await asyncio.sleep(0)


async def _fail() -> None:
    msg = "job failed"
    raise RuntimeError(msg)


@pytest.mark.parametrize("job", [_succeed, _fail])
async def test_should_release_trace_of_the_run_that_started_a_finished_job(queue_service, job):
    trace = _start_trace()
    task = _start_job(queue_service, job())
    trace_context_var.set(None)  # the run itself is over

    await _wait_until_done(task)

    assert task in [task for _, _, task, _ in queue_service._queues.values()]
    assert await _is_released(trace)


async def test_should_release_trace_when_job_is_cancelled_before_it_starts(queue_service):
    trace = _start_trace()
    task = _start_job(queue_service, _succeed())
    trace_context_var.set(None)

    task.cancel()
    await _wait_until_done(task)

    assert task.cancelled()
    assert await _is_released(trace)


async def test_should_release_trace_that_the_job_started(queue_service):
    traces = []

    async def build() -> None:
        traces.append(_start_trace())

    task = _start_job(queue_service, build())
    await _wait_until_done(task)

    assert await _is_released(traces[0])


async def test_should_keep_trace_for_the_running_job_and_for_the_caller(queue_service):
    trace = _start_trace()
    seen = []

    async def job() -> None:
        await asyncio.sleep(0)
        seen.append(trace_context_var.get())

    task = _start_job(queue_service, job())
    await _wait_until_done(task)

    assert seen == [trace()]
    assert trace_context_var.get() is trace() is not None
