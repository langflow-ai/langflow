"""API-key writes must survive a stale SQLite WAL snapshot.

Under WAL a connection that has already read cannot be promoted to a writer:
SQLite answers ``SQLITE_BUSY_SNAPSHOT`` immediately and deliberately skips the
busy handler, so ``busy_timeout`` cannot rescue the write. Only ending the
transaction and retrying against a fresh snapshot can, which is what
:func:`run_with_lock_retry` does. These tests pin the routes to that contract
without going through a live client: the ``client`` fixture needs a full
application lifespan, and the property under test is purely about how the route
reacts to a lock error.
"""

from __future__ import annotations

import sqlite3
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from langflow.api.v1 import api_key as api_key_route
from langflow.services.database.lock_retry import (
    is_database_lock_error,
    is_retryable_write_error,
    run_with_lock_retry,
)
from sqlalchemy.exc import MissingGreenlet, OperationalError, PendingRollbackError


def _lock_error() -> OperationalError:
    message = "database is locked"
    return OperationalError("INSERT INTO apikey", {}, sqlite3.OperationalError(message))


def _other_error() -> OperationalError:
    message = "no such column: apikey.bogus"
    return OperationalError("INSERT INTO apikey", {}, sqlite3.OperationalError(message))


def test_lock_error_is_recognised() -> None:
    assert is_database_lock_error(_lock_error()) is True


def test_other_error_is_not_retried() -> None:
    assert is_database_lock_error(_other_error()) is False


@pytest.mark.anyio
async def test_retry_reaches_a_fresh_snapshot() -> None:
    calls: list[int] = []

    async def _attempt(attempt: int) -> str:
        calls.append(attempt)
        if attempt < 2:
            raise _lock_error()
        return "ok"

    session = AsyncMock()

    assert await run_with_lock_retry(_attempt, session=session, description="create_api_key") == "ok"
    assert calls == [0, 1, 2]
    # Every retry must drop the stale snapshot before running the operation again.
    assert session.rollback.await_count == 2


@pytest.mark.anyio
async def test_retry_does_not_swallow_other_errors() -> None:
    calls: list[int] = []

    async def _attempt(attempt: int) -> str:
        calls.append(attempt)
        raise _other_error()

    session = AsyncMock()

    with pytest.raises(OperationalError):
        await run_with_lock_retry(_attempt, session=session, description="create_api_key")
    assert calls == [0]
    assert session.rollback.await_count == 0


def _pending_rollback_error() -> PendingRollbackError:
    message = "This Session's transaction has been rolled back due to a previous exception during flush."
    return PendingRollbackError(message)


def test_a_poisoned_transaction_is_retryable() -> None:
    """A failed statement earlier in the request surfaces as a poisoned session.

    SQLAlchemy refuses every later statement on a session that failed until it is
    rolled back, so the lock the request actually hit arrives as
    ``PendingRollbackError``. Only a fresh transaction fixes that, so it has to
    reach the retry loop instead of being reported as a caller error.
    """
    error = _pending_rollback_error()

    assert is_database_lock_error(error) is False
    assert is_retryable_write_error(error) is True


@pytest.mark.anyio
async def test_retry_recovers_from_a_poisoned_transaction() -> None:
    calls: list[int] = []

    async def _attempt(attempt: int) -> str:
        calls.append(attempt)
        if attempt == 0:
            raise _pending_rollback_error()
        return "ok"

    session = AsyncMock()

    assert await run_with_lock_retry(_attempt, session=session, description="create_api_key") == "ok"
    assert calls == [0, 1]
    assert session.rollback.await_count == 1


def test_a_lazy_load_outside_the_greenlet_is_not_retried() -> None:
    """A retry must not repeat a lazy load that cannot succeed.

    ``MissingGreenlet`` means an expired attribute was read outside the greenlet
    that owns the connection. Re-running the attempt would expire the instance
    again and fail identically, so it has to surface instead of burning the retry
    budget. The routes avoid it by reading the user columns before the loop.
    """
    message = (
        "greenlet_spawn has not been called; can't call await_only() here. Was IO attempted in an unexpected place?"
    )
    error = MissingGreenlet(message)

    assert is_retryable_write_error(error) is False


def _create_request() -> api_key_route.ApiKeyCreate:
    return api_key_route.ApiKeyCreate(api_key="sk-test")


def _route_db() -> AsyncMock:
    db = AsyncMock()
    db.rollback = AsyncMock()
    return db


def _user() -> MagicMock:
    user = MagicMock()
    user.id = uuid4()
    return user


@pytest.mark.anyio
async def test_create_route_hides_an_exhausted_lock_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """The caller gets a fixed 503, never SQLAlchemy's statement or parameters."""
    db = _route_db()

    async def _boom(*_args: object, **_kwargs: object) -> None:
        raise _lock_error()

    monkeypatch.setattr(api_key_route, "create_api_key", _boom)

    with pytest.raises(HTTPException) as caught:
        await api_key_route.create_api_key_route(_create_request(), _user(), db)

    assert caught.value.status_code == 503
    assert caught.value.detail == api_key_route._API_KEY_STORE_BUSY
    assert "INSERT" not in str(caught.value.detail)
    # One rollback between the two attempts, one more when the route gives up.
    assert db.rollback.await_count == 2


@pytest.mark.anyio
async def test_delete_route_hides_an_exhausted_lock_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lock errors from the delete path must not reach the caller verbatim either."""
    db = _route_db()

    async def _boom(*_args: object, **_kwargs: object) -> None:
        raise _lock_error()

    monkeypatch.setattr(api_key_route, "delete_api_key", _boom)

    with pytest.raises(HTTPException) as caught:
        await api_key_route.delete_api_key_route(uuid4(), db, _user())

    assert caught.value.status_code == 503
    assert caught.value.detail == api_key_route._API_KEY_STORE_BUSY
    assert "INSERT" not in str(caught.value.detail)
    assert db.rollback.await_count == 1
