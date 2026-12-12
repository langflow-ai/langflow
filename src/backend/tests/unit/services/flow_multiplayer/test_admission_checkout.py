from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException
from langflow.api.utils import migration_pause
from langflow.services.database.models.api_key import crud
from langflow.services.flow_multiplayer import admission_checkout, batch_pool, config
from langflow.services.flow_multiplayer.write_request import OpsRequest
from sqlalchemy.exc import SQLAlchemyError

_FLOW_ID = UUID(int=1)
_ACTOR_ID = UUID(int=2)
_PATH = f"/api/v2/flows/{_FLOW_ID}/ops"
_BODY = {"type": "http.request", "body": b"{}"}
_HEADERS = [(b"x-api-key", b"test-key"), (b"content-length", b"2")]
_SCOPE = {"type": "http", "method": "POST", "headers": _HEADERS}


@pytest.fixture(autouse=True)
def enable_checkout_probe(monkeypatch):
    monkeypatch.setenv("LANGFLOW_OPS_BENCH_REUSE_ADMISSION_CHECKOUT", "1")
    monkeypatch.setattr(config, "bench_enabled", lambda: True)
    monkeypatch.setattr(config, "batching_enabled", lambda: True)
    monkeypatch.setattr(config, "write_mode", lambda: "wal")


@pytest.fixture
def database_trace(monkeypatch):
    events = []
    connection = object()
    checked_out = False
    session_open = False

    @asynccontextmanager
    async def connect():
        nonlocal checked_out
        assert not checked_out
        checked_out = True
        events.append("checkout")
        try:
            yield connection
        finally:
            assert not session_open
            checked_out = False
            events.append("checkin")

    @asynccontextmanager
    async def session_maker(*, bind):
        nonlocal session_open
        assert checked_out
        assert bind is connection
        assert not session_open
        session_open = True
        committed = False
        events.append("session open")

        async def commit_transaction():
            nonlocal committed
            committed = True
            events.append("commit")

        class Session:
            def __contains__(self, _item):
                return False

            commit = staticmethod(commit_transaction)

        try:
            yield Session()
        finally:
            if not committed:
                events.append("rollback")
            session_open = False
            events.append("session close")

    db = SimpleNamespace(engine=SimpleNamespace(connect=connect), async_session_maker=session_maker)
    monkeypatch.setattr(admission_checkout, "get_db_service", lambda: db)
    return events


async def receive_body():
    return _BODY


@pytest.mark.asyncio
@pytest.mark.parametrize("denied", [False, True])
async def test_one_checkout_preserves_auth_commit_and_releases_before_dispatch(monkeypatch, database_trace, denied):
    auth = crud.ApiKeyAuthResult(user=None, api_key_source="db")
    request = OpsRequest(str(UUID(int=3)), None, b"[]", 0)

    async def maintenance_enabled(_session):
        database_trace.append("maintenance")
        return False

    async def authenticate(_session, _key, _settings):
        database_trace.append("authenticate")
        return auth

    async def authorize(_session):
        database_trace.append("authorize")
        if denied:
            raise HTTPException(status_code=404)

    async def dispatch(flow, actor, submitted):
        assert (flow, actor, submitted) == (_FLOW_ID, _ACTOR_ID, request)
        assert not admission_checkout.active()
        assert database_trace[-1] == "checkin"
        database_trace.append("dispatch")
        return {"status": "applied"}

    monkeypatch.setattr(migration_pause, "maintenance_enabled", maintenance_enabled)
    monkeypatch.setattr(crud, "_authenticate_api_key_with_session", authenticate)
    monkeypatch.setattr(crud, "get_settings_service", object)
    monkeypatch.setattr(batch_pool, "_pool", SimpleNamespace(apply=dispatch))

    async with admission_checkout.hold(_SCOPE, _PATH, receive_body) as receive:
        assert await receive() == _BODY
        assert await migration_pause._database_pause_status() is False
        assert await crud.authenticate_api_key("test-key") is auth
        if denied:
            with pytest.raises(HTTPException) as error:
                await batch_pool.apply_batched_ops(_FLOW_ID, _ACTOR_ID, request, authorize)
            assert error.value.status_code == 404
        else:
            assert await batch_pool.apply_batched_ops(_FLOW_ID, _ACTOR_ID, request, authorize) == {"status": "applied"}

    assert database_trace[:10] == [
        "checkout",
        "session open",
        "maintenance",
        "rollback",
        "session close",
        "session open",
        "authenticate",
        "commit",
        "session close",
        "session open",
    ]
    expected = ["authorize", "rollback" if denied else "commit", "session close", "checkin"]
    assert database_trace[10:] == (expected if denied else [*expected, "dispatch"])
    assert not admission_checkout.active()


@pytest.mark.asyncio
async def test_cancellation_releases_checkout(database_trace):
    started = asyncio.Event()
    blocker = asyncio.Event()

    async def request():
        async with admission_checkout.hold(_SCOPE, _PATH, receive_body), admission_checkout.session():
            started.set()
            await blocker.wait()

    task = asyncio.create_task(request())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert database_trace == ["checkout", "session open", "rollback", "session close", "checkin"]
    assert not admission_checkout.active()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("available", "caller", "status"), [(True, None, 503), (False, None, 503), (True, _ACTOR_ID, 200)]
)
async def test_maintenance_releases_checkout_and_preserves_admin_fallback(
    monkeypatch, database_trace, available, caller, status
):
    drain_guard = False
    response = []

    @contextmanager
    def writing(*_args, **_kwargs):
        nonlocal drain_guard
        drain_guard = True
        try:
            yield True
        finally:
            drain_guard = False

    async def paused(_session):
        assert drain_guard
        if not available:
            msg = "test database failure"
            raise SQLAlchemyError(msg)
        return True

    async def superuser(_scope, _receive, _send):
        assert not admission_checkout.active()
        assert database_trace[-1] == "checkin"
        database_trace.append("admin fallback")
        return caller

    async def app(_scope, receive, send):
        assert not admission_checkout.active()
        assert migration_pause.admitted_maintenance_caller() == _ACTOR_ID
        assert await receive() == _BODY
        await send({"type": "http.response.start", "status": 200})

    async def send(message):
        assert drain_guard
        response.append(message)

    monkeypatch.setattr(migration_pause, "writing", writing)
    monkeypatch.setattr(migration_pause, "maintenance_enabled", paused)
    monkeypatch.setattr(migration_pause, "_superuser", superuser)

    middleware = migration_pause.MigrationPauseMiddleware(app)
    await middleware({**_SCOPE, "path": _PATH}, receive_body, send)
    assert response[0]["status"] == status
    assert database_trace == ["checkout", "session open", "rollback", "session close", "checkin"] + (
        ["admin fallback"] if available else []
    )
    assert migration_pause.admitted_maintenance_caller() is None
    assert not drain_guard


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"headers": [*_HEADERS, (b"authorization", b"Bearer test-token")]},
        {"headers": [*_HEADERS, (b"cookie", b"session=test")]},
        {"headers": [(b"content-length", b"2")]},
        {"headers": [(b"x-api-key", b"test-key")]},
        {"headers": [(b"x-api-key", b"test-key"), (b"content-length", b"65537")]},
        {"query_string": b"parameter=value"},
    ],
)
async def test_unsupported_credentials_or_headers_leave_receive_untouched(overrides):
    async with admission_checkout.hold({**_SCOPE, **overrides}, _PATH, receive_body) as receive:
        assert receive is receive_body
        assert not admission_checkout.active()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "incoming",
    [
        [{"type": "http.request", "body": b"{", "more_body": True}, {"type": "http.disconnect"}],
        [{"type": "http.request", "body": b"x" * 65537}],
        [{"type": "http.request", "body": b"", "more_body": True}] * 64 + [_BODY],
    ],
)
async def test_incomplete_or_oversize_body_falls_back_and_replays_messages(incoming):
    remaining = deque(incoming)

    async def receive_next():
        return remaining.popleft()

    async with admission_checkout.hold(_SCOPE, _PATH, receive_next) as receive:
        assert not admission_checkout.active()
        assert [await receive() for _ in incoming] == incoming
        assert not remaining
