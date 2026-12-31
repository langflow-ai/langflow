"""How often a server reads the shared maintenance flag.

Each write request asks whether database maintenance is on. These tests replace the database
read and count it, so they show which requests share a read and when a change is seen.
"""

from __future__ import annotations

import asyncio
import contextlib

import pytest
from langflow.api.utils import migration_pause
from langflow.services.maintenance import state
from sqlalchemy.exc import OperationalError


class FlagReads:
    """The shared flag as the database holds it, and how many times it was read."""

    def __init__(self) -> None:
        self.enabled = False
        self.count = 0
        self.fail = False
        self.release: asyncio.Event | None = None

    async def __call__(self, _session) -> bool:
        self.count += 1
        if self.release is not None:
            await self.release.wait()
        if self.fail:
            statement = "read"
            raise OperationalError(statement, {}, None)
        return self.enabled


@pytest.fixture
def flag(monkeypatch) -> FlagReads:
    reads = FlagReads()

    @contextlib.asynccontextmanager
    async def no_session():
        yield None

    monkeypatch.setattr(migration_pause, "session_scope_readonly", no_session)
    monkeypatch.setattr(migration_pause, "maintenance_enabled", reads)
    monkeypatch.setattr(migration_pause, "_maintenance_read", None)
    monkeypatch.setattr(migration_pause, "_maintenance_reading", None)
    return reads


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch) -> Clock:
    now = Clock()
    monkeypatch.setattr(migration_pause.time, "monotonic", now)
    return now


async def test_requests_within_the_read_time_share_one_read(flag, clock):
    assert await migration_pause._database_pause_status() is False
    clock.now += migration_pause.MAINTENANCE_READ_TTL / 2
    assert await migration_pause._database_pause_status() is False
    assert flag.count == 1


async def test_concurrent_requests_wait_for_the_same_read(flag, clock):  # noqa: ARG001
    flag.release = asyncio.Event()
    waiting = [asyncio.create_task(migration_pause._database_pause_status()) for _ in range(20)]
    await asyncio.sleep(0)
    flag.release.set()
    assert await asyncio.gather(*waiting) == [False] * 20
    assert flag.count == 1


async def test_a_cancelled_request_does_not_cancel_the_shared_read(flag, clock):  # noqa: ARG001
    flag.release = asyncio.Event()
    first = asyncio.create_task(migration_pause._database_pause_status())
    second = asyncio.create_task(migration_pause._database_pause_status())
    await asyncio.sleep(0)
    first.cancel()
    flag.release.set()
    assert await second is False
    assert flag.count == 1


async def test_a_change_by_another_server_is_seen_when_the_read_time_ends(flag, clock):
    assert await migration_pause._database_pause_status() is False
    flag.enabled = True
    clock.now += migration_pause.MAINTENANCE_READ_TTL
    assert await migration_pause._database_pause_status() is True
    assert flag.count == 2


async def test_a_change_by_this_server_is_seen_at_once(flag, clock, monkeypatch):  # noqa: ARG001
    assert await migration_pause._database_pause_status() is False
    flag.enabled = True
    monkeypatch.setattr(state, "_changes_here", state.changes_here() + 1)
    assert await migration_pause._database_pause_status() is True
    assert flag.count == 2


@pytest.mark.parametrize("invalidate", ["expiry", "local_commit"])
async def test_a_later_request_starts_a_new_read_after_invalidation(flag, clock, monkeypatch, invalidate):
    first_query_finished = asyncio.Event()
    release_first_session = asyncio.Event()

    @contextlib.asynccontextmanager
    async def finish_first_query_before_closing_session():
        yield None
        if flag.count == 1:
            first_query_finished.set()
            await release_first_session.wait()

    monkeypatch.setattr(migration_pause, "session_scope_readonly", finish_first_query_before_closing_session)
    earlier = asyncio.create_task(migration_pause._database_pause_status())
    await first_query_finished.wait()

    flag.enabled = True
    if invalidate == "expiry":
        clock.now += migration_pause.MAINTENANCE_READ_TTL
    else:
        monkeypatch.setattr(state, "_changes_here", state.changes_here() + 1)

    later = asyncio.create_task(migration_pause._database_pause_status())
    await asyncio.sleep(0)
    release_first_session.set()

    assert await asyncio.gather(earlier, later) == [False, True]
    assert flag.count == 2


async def test_a_failed_read_pauses_writes_and_is_not_kept(flag, clock):  # noqa: ARG001
    flag.fail = True
    assert await migration_pause._database_pause_status() is None
    flag.fail = False
    assert await migration_pause._database_pause_status() is False
    assert flag.count == 2


async def test_a_read_made_on_another_event_loop_is_not_used(flag, clock):  # noqa: ARG001
    assert await migration_pause._database_pause_status() is False
    _loop, changes, began, enabled = migration_pause._maintenance_read
    migration_pause._maintenance_read = (object(), changes, began, enabled)
    assert await migration_pause._database_pause_status() is False
    assert flag.count == 2
