import asyncio
import logging

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine


async def test_a_lock_error_names_the_task_that_holds_the_write_lock(tmp_path, caplog):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'locked.db'}", connect_args={"timeout": 0})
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
        with caplog.at_level(logging.ERROR), pytest.raises(OperationalError, match="database is locked"):
            async with engine.begin() as connection:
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
