"""Say who holds SQLite's write lock when a test runs into "database is locked".

The error reaches the connection that waited, never the one that kept it waiting, and the
holder is usually gone by the time the test fails. This logs the open write transactions
and the running tasks at the moment of the error, so they show in the failed test's output.
"""

import asyncio
import logging
import time
from dataclasses import dataclass

from langflow.services.database.lock_retry import is_database_lock_error
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.pool import Pool

logger = logging.getLogger(__name__)

_WRITES = ("INSERT", "UPDATE", "DELETE", "REPLACE", "BEGIN IMMEDIATE", "BEGIN EXCLUSIVE", "CREATE", "ALTER", "DROP")


@dataclass
class OpenWrite:
    database: str | None
    task: str
    # Without its parameters, which can hold credentials.
    statement: str
    since: float
    # SQLite answered, so the connection holds the lock. Until then it may only be waiting for it.
    answered: bool = False


_open_writes: dict[int, OpenWrite] = {}


def _running_tasks() -> list[asyncio.Task]:
    try:
        return list(asyncio.all_tasks())
    except RuntimeError:  # No event loop runs in this thread.
        return []


def _describe(task: asyncio.Task) -> str:
    where = [f"{frame.f_code.co_filename}:{frame.f_lineno}" for frame in task.get_stack(limit=1)]
    return f"{task.get_name()} {getattr(task.get_coro(), '__qualname__', '?')} {' '.join(where)}".rstrip()


def _current_task() -> str:
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    return _describe(task) if task else "no task"


def _key(conn) -> int | None:
    # The public ``connection`` property reconnects or raises once a connection is invalidated.
    fairy = conn._dbapi_connection
    return id(fairy.dbapi_connection) if fairy is not None else None


def _note_write(conn, _cursor, statement, _parameters, _context, _executemany) -> None:
    if conn.dialect.name != "sqlite" or not statement.lstrip().upper().startswith(_WRITES):
        return
    key = _key(conn)
    if key is not None and key not in _open_writes:
        first_line = " ".join(statement.split())[:120]
        _open_writes[key] = OpenWrite(conn.engine.url.database, _current_task(), first_line, time.monotonic())


def _note_answer(conn, *_args) -> None:
    key = _key(conn)
    if key in _open_writes:
        _open_writes[key].answered = True


def _forget_transaction(conn) -> None:
    key = _key(conn)
    if key is not None:
        _open_writes.pop(key, None)


def _forget_connection(dbapi_connection, *_args) -> None:
    _open_writes.pop(id(dbapi_connection), None)


def _report(context) -> None:
    if context.connection is None or not is_database_lock_error(context.original_exception):
        return
    waiting = _key(context.connection)
    if waiting in _open_writes and not _open_writes[waiting].answered:  # Refused, so it holds nothing.
        _open_writes.pop(waiting, None)
    database = context.engine.url.database
    now = time.monotonic()
    writes = [
        f"{'open' if write.answered else 'waiting or running'} for {now - write.since:.1f}s "
        f"by {write.task}: {write.statement}"
        for key, write in list(_open_writes.items())
        if key != waiting and write.database == database
    ]
    logger.error(
        "SQLite lock error in %s. Other writes:\n  %s\nTasks:\n  %s",
        _current_task(),
        "\n  ".join(writes) or "none through SQLAlchemy",
        "\n  ".join(_describe(task) for task in _running_tasks()) or "none",
    )


def install() -> None:
    """Watch every engine in this process. Safe to call more than once."""
    if event.contains(Engine, "handle_error", _report):
        return
    event.listen(Engine, "before_cursor_execute", _note_write)
    event.listen(Engine, "after_cursor_execute", _note_answer)
    event.listen(Engine, "commit", _forget_transaction)
    event.listen(Engine, "rollback", _forget_transaction)
    event.listen(Pool, "reset", _forget_connection)
    event.listen(Pool, "close", _forget_connection)
    event.listen(Engine, "handle_error", _report)
