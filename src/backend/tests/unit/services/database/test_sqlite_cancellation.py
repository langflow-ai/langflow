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
    settings = Settings.model_construct(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'langflow.db'}",
        config_dir=str(tmp_path),
        sqlite_pragmas={"journal_mode": "WAL", "busy_timeout": 1000},
    )
    service = DatabaseService(SimpleNamespace(settings=settings))
    loop = asyncio.get_running_loop()
    running, release = asyncio.Event(), threading.Event()
    used, closed = [], []
    event.listen(service.engine.sync_engine, "close", lambda dbapi_connection, _record: closed.append(dbapi_connection))

    def block_until_released():
        loop.call_soon_threadsafe(running.set)
        release.wait(5)
        return 1

    async def write_then_read():
        async with service.engine.begin() as connection:
            raw = await connection.get_raw_connection()
            used.append(raw.dbapi_connection)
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
            # A cancel scope cancels every await until the task leaves it, including the rollback
            # that waits behind the blocked SELECT, so the task group exits before the release.
            release.set()

        assert used[0] in closed
        async with service.engine.begin() as connection:
            assert (await connection.exec_driver_sql("SELECT value FROM counter")).scalar() == 0
            await connection.exec_driver_sql("UPDATE counter SET value = 2")
    finally:
        release.set()
        await service.teardown()
        event.remove(Engine, "connect", service.on_connection)
