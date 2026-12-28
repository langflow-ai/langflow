"""The aiosqlite connection that Langflow's SQLite engines use."""

from __future__ import annotations

import sqlite3
from threading import Thread
from typing import TYPE_CHECKING, Any

import aiosqlite

if TYPE_CHECKING:
    import asyncio


class StopOnceConnection(aiosqlite.Connection):
    """An aiosqlite connection that can be stopped twice.

    ``stop()`` ends the connection's worker thread and returns a future that the thread resolves.
    A second ``stop()`` returns a future that nothing resolves, because the thread is gone. That
    happens when a cancellation interrupts a close: SQLAlchemy stops the connection, then aiosqlite's
    own ``close()`` stops it again and waits. The waiting task never ends, so each one leaks, and
    one that is cancelled while the event loop shuts down keeps the process from exiting.
    """

    def stop(self) -> asyncio.Future | None:
        # ``close()`` waits only for a future it is given.
        return super().stop() if self._running else None


def connect_sqlite(database: str, *, iter_chunk_size: int = 64, **kwargs: Any) -> StopOnceConnection:
    """Open a connection for SQLAlchemy, as its ``async_creator_fn``.

    ``iter_chunk_size`` is aiosqlite's own option, with its default. The rest go to ``sqlite3``.
    """
    connection = StopOnceConnection(lambda: sqlite3.connect(database, **kwargs), iter_chunk_size=iter_chunk_size)
    # SQLAlchemy does this only for the connections it creates itself. Before aiosqlite 0.22 the
    # connection was the thread.
    thread = connection if isinstance(connection, Thread) else connection._thread  # noqa: SLF001
    thread.daemon = True
    return connection
