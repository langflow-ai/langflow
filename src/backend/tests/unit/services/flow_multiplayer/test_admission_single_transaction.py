from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException
from langflow.api.utils import migration_pause
from langflow.api.v2 import flows
from langflow.services.database.models.api_key import crud
from langflow.services.flow_multiplayer import admission_checkout, batch_pool, config
from langflow.services.flow_multiplayer.write_request import OpsRequest

_FLOW = UUID(int=1)
_ACTOR = UUID(int=2)
_REQUEST = OpsRequest(str(UUID(int=3)), None, b"[]", 0)
_PATH = f"/api/v2/flows/{_FLOW}/ops"
_SCOPE = {"type": "http", "method": "POST", "headers": [(b"x-api-key", b"test"), (b"content-length", b"2")]}


async def _receive():
    return {"type": "http.request", "body": b"{}"}


@pytest.fixture
def experiment(monkeypatch):
    monkeypatch.setenv("LANGFLOW_OPS_BENCH_REUSE_ADMISSION_CHECKOUT", "1")
    monkeypatch.setenv("LANGFLOW_OPS_BENCH_SINGLE_ADMISSION_TX", "1")
    monkeypatch.setattr(config, "bench_enabled", lambda: True)
    monkeypatch.setattr(config, "batching_enabled", lambda: True)
    monkeypatch.setattr(config, "write_mode", lambda: "wal")

    settings = SimpleNamespace(
        settings=SimpleNamespace(disable_track_apikey_usage=True),
        auth_settings=SimpleNamespace(
            API_KEY_SOURCE="db",  # pragma: allowlist secret
            EXTERNAL_AUTH_ENABLED=False,
            EXTERNAL_AUTH_ACCESS_CEILING_ENABLED=False,
            AUTHZ_ENABLED=False,
            AUTHZ_AUDIT_ENABLED=False,
            AUTHZ_AUDIT_DURABLE=False,
        ),
    )
    monkeypatch.setattr(admission_checkout, "get_settings_service", lambda: settings)
    monkeypatch.setattr(crud, "get_settings_service", lambda: settings)

    events = []
    conn = object()

    class Session:
        def __contains__(self, _item):
            return False

        async def exec(self, statement, *, params=None):
            sql = str(statement)
            if sql == "SET TRANSACTION READ ONLY":
                events.append("readonly")
                return None
            if params:
                assert params == {"flow_id": _FLOW, "key_hash": crud.hash_api_key("test")}
                assert "flow.user_id =" in sql
                assert "flow.data" not in sql.split("FROM", 1)[0]
                events.append("prefetch")
                return SimpleNamespace(all=lambda: settings.prefetch_rows)
            assert "FROM flow" in sql
            events.append("flow lookup")
            return SimpleNamespace(first=lambda: None)

        async def commit(self):
            events.append("commit")

    @asynccontextmanager
    async def connect():
        events.append("checkout")
        try:
            yield conn
        finally:
            events.append("checkin")

    @asynccontextmanager
    async def session_maker(*, bind):
        assert bind is conn
        events.append("open")
        try:
            yield Session()
        finally:
            events.append("close")

    db = SimpleNamespace(engine=SimpleNamespace(connect=connect), async_session_maker=session_maker)
    monkeypatch.setattr(admission_checkout, "get_db_service", lambda: db)
    return events, settings


@pytest.mark.asyncio
async def test_readonly_admission_shares_one_transaction_and_releases_before_dispatch(monkeypatch, experiment):
    events, _settings = experiment
    auth = crud.ApiKeyAuthResult(user=None, api_key_source="db")
    sessions = []

    async def check_pause(session):
        events.append("maintenance")
        sessions.append(session)
        return False

    async def authenticate(session, _key, _settings):
        events.append("authentication")
        sessions.append(session)
        return auth

    async def permission(session):
        events.append("permission")
        sessions.append(session)

    async def dispatch(*_args):
        assert not admission_checkout.active()
        events.append("dispatch")
        return {"status": "applied"}

    monkeypatch.setattr(migration_pause, "maintenance_enabled", check_pause)
    monkeypatch.setattr(crud, "_authenticate_api_key_with_session", authenticate)
    monkeypatch.setattr(batch_pool, "_pool", SimpleNamespace(apply=dispatch))
    async with admission_checkout.hold(_SCOPE, _PATH, _receive):
        assert await migration_pause._database_pause_status() is False
        assert await crud.authenticate_api_key("test-key") is auth
        assert await batch_pool.apply_batched_ops(_FLOW, _ACTOR, _REQUEST, permission) == {"status": "applied"}

    assert len(sessions) == 3
    assert sessions[0] is sessions[1] is sessions[2]
    assert events == [
        "checkout",
        "open",
        "readonly",
        "maintenance",
        "authentication",
        "permission",
        "close",
        "checkin",
        "dispatch",
    ]


@pytest.mark.asyncio
async def test_authentication_requiring_writes_uses_its_own_commit(monkeypatch, experiment):
    events, _settings = experiment
    auth = crud.ApiKeyAuthResult(user=None, api_key_source="db")

    async def authenticate(_session, _key, _settings):
        if admission_checkout.single_transaction_active():
            events.append("needs separate transaction")
            raise admission_checkout.SeparateAuthenticationRequiredError
        events.append("authenticate and write")
        return auth

    async def deny(_session):
        raise HTTPException(status_code=404)

    monkeypatch.setattr(crud, "_authenticate_api_key_with_session", authenticate)
    monkeypatch.setattr(batch_pool, "_pool", object())
    async with admission_checkout.hold(_SCOPE, _PATH, _receive):
        assert await crud.authenticate_api_key("test-key") is auth
        with pytest.raises(HTTPException) as error:
            await batch_pool.apply_batched_ops(_FLOW, _ACTOR, _REQUEST, deny)
        assert error.value.status_code == 404

    assert events == [
        "checkout",
        "open",
        "readonly",
        "needs separate transaction",
        "close",
        "open",
        "authenticate and write",
        "commit",
        "close",
        "open",
        "close",
        "checkin",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("group", "setting", "value"),
    [
        ("settings", "disable_track_apikey_usage", False),
        ("auth_settings", "EXTERNAL_AUTH_ENABLED", True),
        ("auth_settings", "AUTHZ_ENABLED", True),
        ("auth_settings", "AUTHZ_AUDIT_ENABLED", True),
        ("auth_settings", "API_KEY_SOURCE", "env"),
    ],
)
async def test_settings_requiring_independent_transactions_disable_the_fast_path(experiment, group, setting, value):
    events, settings = experiment
    setattr(getattr(settings, group), setting, value)
    async with admission_checkout.hold(_SCOPE, _PATH, _receive), admission_checkout.session():
        assert not admission_checkout.single_transaction_active()
    assert events == ["checkout", "open", "commit", "close", "checkin"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["owner", "expired", "missing_flow", "denied"])
async def test_joined_admission_feeds_existing_guards(monkeypatch, experiment, case):
    events, settings = experiment
    monkeypatch.setenv("LANGFLOW_OPS_BENCH_PREFETCH_ADMISSION", "1")
    key = SimpleNamespace(
        id=UUID(int=4),
        user_id=_ACTOR,
        api_key_hash=crud.hash_api_key("test"),
        is_active=True,
        expires_at=datetime(2000, 1, 1, tzinfo=timezone.utc) if case == "expired" else None,
        permissions=None,
    )
    user = SimpleNamespace(id=_ACTOR, is_active=True)
    flow = SimpleNamespace(id=_FLOW, user_id=_ACTOR, workspace_id=None, folder_id=None)
    settings.prefetch_rows = [(False, key, user, None if case == "missing_flow" else flow)]

    async def owner_only():
        return False

    async def permission_guard(caller, act, **kwargs):
        assert caller is user
        assert kwargs["flow_id"] == _FLOW
        if act == flows.FlowAction.READ:
            assert case == "denied"
            events.append("read guard")
            return
        assert act == flows.FlowAction.WRITE
        events.append("permission guard")
        if case == "denied":
            raise HTTPException(status_code=403)

    monkeypatch.setattr(flows, "cross_user_fetch_enabled", owner_only)
    monkeypatch.setattr(flows, "ensure_flow_permission", permission_guard)
    async with admission_checkout.hold(_SCOPE, _PATH, _receive):
        assert await migration_pause._database_pause_status() is False
        result = await crud.authenticate_api_key("test")
        if case == "expired":
            assert result is None
        else:
            assert result is not None
            assert result.user is user
            async with admission_checkout.session() as session:
                if case in {"missing_flow", "denied"}:
                    with pytest.raises(HTTPException) as error:
                        await flows.load_flow_header(session, _FLOW, user, flows.FlowAction.WRITE)
                    assert error.value.status_code == (404 if case == "missing_flow" else 403)
                else:
                    assert await flows.load_flow_header(session, _FLOW, user, flows.FlowAction.WRITE) is flow

    expected = ["checkout", "open", "readonly", "prefetch"]
    if case == "owner":
        expected.append("permission guard")
    elif case == "missing_flow":
        expected.append("flow lookup")
    elif case == "denied":
        expected.extend(("permission guard", "read guard"))
    assert events == [*expected, "close", "checkin"]
