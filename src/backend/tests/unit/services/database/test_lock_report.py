import asyncio
import logging

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine


async def wait_for_locks(connection, milliseconds):
    # Set on the connection, because a DatabaseService that an earlier test left behind
    # sets its own wait on every new connection, whatever the engine asked for.
    await connection.execute(text(f"PRAGMA busy_timeout = {milliseconds}"))


async def test_a_lock_error_names_the_task_that_holds_the_write_lock(tmp_path, caplog):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'locked.db'}")
    holding, done = asyncio.Event(), asyncio.Event()

    async def hold_the_lock():
        async with engine.begin() as connection:
            await connection.execute(text("INSERT INTO item VALUES (:value)"), {"value": "never-logged"})
            holding.set()
            await done.wait()

    try:
        async with engine.begin() as connection:
            await connection.execute(text("CREATE TABLE item (value TEXT)"))
        holder = asyncio.create_task(hold_the_lock(), name="the-holder")
        await holding.wait()
        async with engine.connect() as connection:
            await wait_for_locks(connection, 0)
            with caplog.at_level(logging.ERROR), pytest.raises(OperationalError, match="database is locked"):
                await connection.execute(text("INSERT INTO item VALUES ('second')"))
        done.set()
        await holder

        report = next(record.getMessage() for record in caplog.records if "SQLite lock error" in record.getMessage())
        open_writes = report.split("Tasks:")[0]
        assert "by the-holder" in open_writes
        assert "INSERT INTO item VALUES" in open_writes
        assert "never-logged" not in report

        caplog.clear()
        async with engine.begin() as connection:
            await connection.execute(text("INSERT INTO item VALUES ('third')"))
        assert not caplog.records
    finally:
        done.set()
        await engine.dispose()


async def test_a_write_that_still_waits_is_not_reported_as_holding_the_lock(tmp_path, caplog):
    url = f"sqlite+aiosqlite:///{tmp_path / 'locked.db'}"
    engine, waiting_engine = create_async_engine(url), create_async_engine(url)
    sent = asyncio.Event()

    @event.listens_for(waiting_engine.sync_engine, "before_cursor_execute")
    def note_the_insert(_conn, _cursor, statement, *_args):
        if statement.startswith("INSERT"):
            sent.set()

    async def wait_for_the_lock():
        async with waiting_engine.begin() as connection:
            await wait_for_locks(connection, 30_000)
            await connection.execute(text("INSERT INTO item VALUES ('waiter')"))

    async def fail_to_write():
        async with engine.connect() as connection:
            await wait_for_locks(connection, 0)
            with pytest.raises(OperationalError, match="database is locked"):
                await connection.execute(text("INSERT INTO item VALUES ('refused')"))
            # A second refusal while this one's transaction is still open.
            async with engine.begin() as other:
                await wait_for_locks(other, 0)
                with pytest.raises(OperationalError, match="database is locked"):
                    await other.execute(text("INSERT INTO item VALUES ('refused too')"))

    try:
        async with engine.begin() as connection:
            await connection.execute(text("CREATE TABLE item (value TEXT)"))
        with caplog.at_level(logging.ERROR):
            async with engine.begin() as connection:
                await connection.execute(text("INSERT INTO item VALUES ('holder')"))
                waiter = asyncio.create_task(wait_for_the_lock(), name="the-waiter")
                await sent.wait()
                await asyncio.create_task(fail_to_write(), name="the-refused")
            await waiter

        reports = [record.getMessage() for record in caplog.records if "SQLite lock error" in record.getMessage()]
        assert len(reports) == 2
        for report in reports:
            lines = report.split("Tasks:")[0].splitlines()[1:]
            assert [line.split(" for ")[0].strip() for line in lines if "'holder'" in line] == ["open"]
            assert [line.split(" for ")[0].strip() for line in lines if "'waiter'" in line] == ["waiting or running"]
            assert not [line for line in lines if "'refused" in line]
    finally:
        await engine.dispose()
        await waiting_engine.dispose()
