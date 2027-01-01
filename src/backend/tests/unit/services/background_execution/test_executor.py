"""Bounded in-process executor: N concurrent workers draining an asyncio queue."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from langflow.api.utils import migration_pause
from langflow.services.background_execution.executor import InProcessExecutor

# Only stops a deadlocked test. A loaded CI runner can take seconds over a step that is instant locally.
_HANG_GUARD_S = 30


@pytest.fixture(autouse=True)
def unpaused_database(monkeypatch):
    # These tests own the worker pool, not an application database. Keep admission
    # explicit so a global database left by another test cannot hold their jobs.
    monkeypatch.setattr("langflow.api.utils.migration_pause._database_pause_status", AsyncMock(return_value=False))


@pytest.fixture(autouse=True)
def _maintenance_off(monkeypatch):
    """These tests are about the worker pool, not about admission.

    A worker starts a job only once write_admission lets it in, and that reads the shared
    maintenance flag from whatever database this process last set up. When an earlier test
    leaves that read unavailable or slow, the worker keeps waiting and every wait here times
    out. Answer "not paused" so the result does not depend on test order.
    """

    async def not_paused() -> bool:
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
    await asyncio.wait_for(done.wait(), timeout=_HANG_GUARD_S)
    assert done.is_set()


async def test_respects_max_concurrency(executor):
    running = 0
    peak = 0
    pool_is_full = asyncio.Event()
    release = asyncio.Event()

    async def work():
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        if running == 2:
            pool_is_full.set()
        await release.wait()
        running -= 1

    for i in range(5):
        await executor.submit(f"job-{i}", work)
    await asyncio.wait_for(pool_is_full.wait(), timeout=_HANG_GUARD_S)
    # Both workers are busy. Give a third job the chance to start before checking that none did.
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
    await asyncio.wait_for(started.wait(), timeout=_HANG_GUARD_S)
    assert await executor.cancel("job-cancel") is True
    await asyncio.wait_for(cancelled.wait(), timeout=_HANG_GUARD_S)


async def test_cancel_unknown_job_returns_false(executor):
    assert await executor.cancel("nope") is False


async def test_worker_survives_a_failing_job(executor):
    second_ran = asyncio.Event()

    async def boom():
        raise ValueError("boom")  # noqa: EM101

    async def ok():
        second_ran.set()

    await executor.submit("job-boom", boom)
    await executor.submit("job-ok", ok)
    await asyncio.wait_for(second_ran.wait(), timeout=_HANG_GUARD_S)
    assert second_ran.is_set()
