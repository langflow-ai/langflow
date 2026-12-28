import asyncio
import threading
from types import SimpleNamespace

import anyio
import pytest
from langflow.services.database.service import DatabaseService
from lfx.services.settings.base import Settings
from sqlalchemy import event
from sqlalchemy.engine import Engine


@pytest.mark.parametrize("cancellation", ["task", "cancel_scope"])
async def test_cancelling_a_write_transaction_releases_the_sqlite_write_lock(tmp_path, cancellation):
    """SQLAlchemy before 2.0.59 leaked the aiosqlite cursor here and kept the write lock (sqlalchemy#13831)."""
    settings = Settings.model_construct(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'langflow.db'}",
        config_dir=str(tmp_path),
        sqlite_pragmas={"journal_mode": "WAL", "busy_timeout": 1000},
    )
    service = DatabaseService(SimpleNamespace(settings=settings))
    loop = asyncio.get_running_loop()
    running, release = asyncio.Event(), threading.Event()

    def block_until_released():
        loop.call_soon_threadsafe(running.set)
        release.wait(5)
        return 1

    async def write_then_read():
        async with service.engine.begin() as connection:
            raw = await connection.get_raw_connection()
            await raw.driver_connection.create_function("block_until_released", 0, block_until_released)
            await connection.exec_driver_sql("UPDATE counter SET value = 1")
            await connection.exec_driver_sql("SELECT block_until_released()")

    try:
        async with service.engine.begin() as connection:
            await connection.exec_driver_sql("CREATE TABLE counter (id INTEGER PRIMARY KEY, value INTEGER)")
            await connection.exec_driver_sql("INSERT INTO counter VALUES (1, 0)")

        # Cancel while SQLite is running the SELECT inside the write transaction.
        if cancellation == "task":
            task = asyncio.create_task(write_then_read())
            await asyncio.wait_for(running.wait(), 5)
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            scope = anyio.CancelScope()

            async def write_in_scope():
                with scope:
                    await write_then_read()

            async with anyio.create_task_group() as task_group:
                task_group.start_soon(write_in_scope)
                await asyncio.wait_for(running.wait(), 5)
                scope.cancel()
            # A cancel scope cancels every await until the task leaves it, including the cursor and
            # connection closes queued behind the blocked SELECT, so the group exits before the release.
            release.set()

        async with service.engine.begin() as connection:
            assert (await connection.exec_driver_sql("SELECT value FROM counter")).scalar() == 0
            await connection.exec_driver_sql("UPDATE counter SET value = 2")
    finally:
        release.set()
        await service.teardown()
        event.remove(Engine, "connect", service.on_connection)


@pytest.mark.parametrize("cancelled", ["caller", "every_task"])
async def test_interrupting_a_connection_close_leaves_no_task_waiting(tmp_path, cancelled):
    """A close that SQLAlchemy interrupts by stopping the connection must still end.

    ``every_task`` is what the event loop does when it shuts down, so there the wait keeps the process
    from exiting.
    """
    settings = Settings.model_construct(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'langflow.db'}", config_dir=str(tmp_path)
    )
    service = DatabaseService(SimpleNamespace(settings=settings))
    loop = asyncio.get_running_loop()
    running, release = asyncio.Event(), threading.Event()

    def block_until_released():
        loop.call_soon_threadsafe(running.set)
        release.wait(5)
        return 1

    async def read():
        async with service.engine.connect() as connection:
            raw = await connection.get_raw_connection()
            await raw.driver_connection.create_function("block_until_released", 0, block_until_released)
            await connection.exec_driver_sql("SELECT block_until_released()")

    others = asyncio.all_tasks()
    reading = asyncio.create_task(read())
    closing: set[asyncio.Task] = set()
    try:
        await asyncio.wait_for(running.wait(), 5)
        # The cancelled read closes its cursor, then its connection. SQLAlchemy closes the connection
        # in a task of its own, and SQLite can't start on it until the SELECT is released.
        while not closing:
            reading.cancel()
            await asyncio.sleep(0)
            closing = asyncio.all_tasks() - others - {reading}
        await asyncio.sleep(0)  # A task that is cancelled before its first step never reaches the close.
        for task in {reading} if cancelled == "caller" else {reading, *closing}:
            task.cancel()
        await asyncio.sleep(0)
        release.set()

        _, waiting = await asyncio.wait({reading, *closing}, timeout=5)
        assert not waiting
    finally:
        release.set()
        for task in closing:
            task.cancel()
        await service.teardown()
        event.remove(Engine, "connect", service.on_connection)


async def test_driver_settings_still_accept_aiosqlite_options(tmp_path):
    """``iter_chunk_size`` belongs to aiosqlite. ``sqlite3.connect()`` refuses it."""
    settings = Settings.model_construct(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'langflow.db'}",
        config_dir=str(tmp_path),
        db_driver_connection_settings={"iter_chunk_size": 128, "timeout": 5},
    )
    service = DatabaseService(SimpleNamespace(settings=settings))
    try:
        async with service.engine.connect() as connection:
            assert (await connection.exec_driver_sql("SELECT 1")).scalar() == 1
    finally:
        await service.engine.dispose()
