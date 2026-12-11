"""Bounded in-process executor: N concurrent workers draining an asyncio queue."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from langflow.api.utils import migration_pause
from langflow.services.background_execution.executor import InProcessExecutor

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractAsyncContextManager

    from sqlalchemy.ext.asyncio import AsyncSession


@pytest.fixture(autouse=True)
def maintenance_not_paused(monkeypatch):
    """Answer the shared maintenance flag "not paused" for every test in this module.

    A worker asks write_admission() before it starts a job, and that asks
    migration_pause._database_pause_status() for the shared flag. The no-argument read goes
    through process-wide state that another test in the same process may have left in a
    shape this module cannot control; an unreadable flag reads as "paused", the worker
    sleeps a second before asking again, and a couple of refusals outlast the two seconds
    test_runs_submitted_job waits for. That makes the timing depend on test order rather
    than on the executor.

    What runs here is the executor's scheduling. The pause itself is covered against a real
    database and a real loop by tests/unit/api/utils/test_maintenance_flag_read.py and
    tests/unit/services/test_noop_session_maintenance.py, so the flag is answered directly
    and no database is touched. The stub keeps the (session_maker, *, warn) signature of the
    function it replaces, so a future signature change fails here instead of being absorbed.
    """

    async def not_paused(
        session_maker: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,  # noqa: ARG001
        *,
        warn: bool = True,  # noqa: ARG001
    ) -> bool:
        return False

    monkeypatch.setattr(migration_pause, "_database_pause_status", not_paused)


@pytest.fixture
async def executor():
    ex = InProcessExecutor(max_concurrency=2)
    await ex.start()
    yield ex
    await ex.stop()


async def test_runs_submitted_job(executor):
    done = asyncio.Event()

    async def work():
        done.set()

    await executor.submit("job-1", work)
    await asyncio.wait_for(done.wait(), timeout=2)
    assert done.is_set()


async def test_worker_waits_out_a_migration_pause(monkeypatch):
    # The worker asks for admission before it starts a job. An unreadable flag refuses
    # admission, so the job must survive the refusal and still run once a later read comes
    # back as "not paused" — that retry is the path a real migration pause takes.
    answers = iter([None, False])

    async def pause_then_resume(
        session_maker: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,  # noqa: ARG001
        *,
        warn: bool = True,  # noqa: ARG001
    ) -> bool | None:
        return next(answers, False)

    monkeypatch.setattr(migration_pause, "_database_pause_status", pause_then_resume)
    ex = InProcessExecutor(max_concurrency=1)
    await ex.start()
    ran = asyncio.Event()

    async def work():
        ran.set()

    try:
        await ex.submit("paused-job", work)
        await asyncio.wait_for(ran.wait(), timeout=5)
        assert ran.is_set()
    finally:
        await ex.stop()


async def test_respects_max_concurrency(executor):
    running = 0
    peak = 0
    release = asyncio.Event()

    async def work():
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await release.wait()
        running -= 1

    for i in range(5):
        await executor.submit(f"job-{i}", work)
    # Let workers pick up; with max_concurrency=2 at most 2 run at once.
    await asyncio.sleep(0.2)
    assert peak == 2
    release.set()


async def test_cancel_in_flight_job(executor):
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def work():
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    await executor.submit("job-cancel", work)
    await asyncio.wait_for(started.wait(), timeout=2)
    assert await executor.cancel("job-cancel") is True
    await asyncio.wait_for(cancelled.wait(), timeout=2)


async def test_cancel_unknown_job_returns_false(executor):
    assert await executor.cancel("nope") is False


@pytest.mark.parametrize("worker_first", [True, False])
async def test_loop_shutdown_cancels_busy_worker(worker_first):
    executor = InProcessExecutor(max_concurrency=1)
    await executor.start()
    started = asyncio.Event()

    async def work():
        started.set()
        await asyncio.Event().wait()

    try:
        await executor.submit("shutdown-job", work)
        await asyncio.wait_for(started.wait(), timeout=2)
        job = executor._in_flight["shutdown-job"]
        worker = executor._workers[0]
        tasks = [worker, job] if worker_first else [job, worker]
        for task in tasks:
            task.cancel()

        # Runner.close cancels all pending tasks before waiting for their completion.
        # Use a bounded wait so a swallowed worker cancellation cannot hang pytest.
        done, pending = await asyncio.wait(tasks, timeout=1)
        assert not pending
        assert all(task.done() for task in done)
        assert not executor._in_flight
    finally:
        await executor.stop()


async def test_worker_survives_a_failing_job(executor):
    second_ran = asyncio.Event()

    async def boom():
        raise ValueError("boom")  # noqa: EM101

    async def ok():
        second_ran.set()

    await executor.submit("job-boom", boom)
    await executor.submit("job-ok", ok)
    await asyncio.wait_for(second_ran.wait(), timeout=2)
    assert second_ran.is_set()


async def test_stop_does_not_start_a_job_that_was_still_queued():
    # stop() snapshots _in_flight before it awaits the cancelled job, so a worker that
    # survives that cancellation must not pick up the next queued job: it would run
    # unwatched while the event loop is torn down.
    ex = InProcessExecutor(max_concurrency=1)
    await ex.start()
    started = asyncio.Event()
    queued_started = asyncio.Event()

    async def busy():
        started.set()
        await asyncio.Event().wait()

    async def queued():
        queued_started.set()

    try:
        await ex.submit("busy", busy)
        await asyncio.wait_for(started.wait(), timeout=2)
        await ex.submit("queued", queued)

        await ex.stop()

        assert not queued_started.is_set()
        assert not ex._in_flight
    finally:
        await ex.stop()


async def test_stop_preserves_a_job_claimed_by_an_idle_worker():
    ex = InProcessExecutor(max_concurrency=2)
    started = asyncio.Event()
    release = asyncio.Event()
    queued_runs = 0

    async def busy():
        started.set()
        await asyncio.Event().wait()

    async def queued():
        nonlocal queued_runs
        queued_runs += 1
        await release.wait()

    await ex.start()
    try:
        await ex.submit("busy", busy)
        await asyncio.wait_for(started.wait(), timeout=2)
        # The other worker is already waiting in queue.get(). It can claim this
        # job while stop() waits for the busy job's cancellation to finish.
        await ex.submit("queued", queued)
        await ex.stop()

        assert queued_runs == 0
        assert not ex._in_flight
        assert ex._queue.qsize() == 1

        release.set()
        await ex.start()
        await asyncio.wait_for(ex._queue.join(), timeout=2)
        assert queued_runs == 1
        assert not ex._in_flight
    finally:
        release.set()
        await ex.stop()
        await asyncio.sleep(0)
