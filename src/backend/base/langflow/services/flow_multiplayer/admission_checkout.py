"""Benchmark one Editor checkout across the v2 operation admission checks."""

from __future__ import annotations

import os
import re
import time
from collections import deque
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from functools import lru_cache
from typing import TYPE_CHECKING
from uuid import UUID

from lfx.services.deps import session_scope_readonly
from sqlalchemy import bindparam, literal, text
from sqlalchemy.orm import defer
from sqlmodel import select

from langflow.services.deps import get_db_service, get_settings_service, session_scope
from langflow.services.flow_multiplayer import bench, config

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection
    from sqlmodel.ext.asyncio.session import AsyncSession
    from starlette.types import Message, Receive, Scope

    from langflow.services.database.models.api_key.model import ApiKey
    from langflow.services.database.models.flow.model import Flow
    from langflow.services.database.models.user.model import User

_PATH = re.compile(r"/api/v2/flows/[0-9a-fA-F-]{32,36}/ops")
_MAX_BODY = 64 * 1024
_MAX_LENGTH_DIGITS = len(str(_MAX_BODY))
_MAX_MESSAGES = 64
_READ_ONLY = text("SET TRANSACTION READ ONLY")


class SeparateAuthenticationRequiredError(Exception):
    """An API key needs the authentication path that can commit its own writes."""


class _Prefetch:
    def __init__(self, flow_id: UUID, key_hash: str) -> None:
        self.flow_id = flow_id
        self.key_hash = key_hash
        self.rows: tuple[ApiKey | None, User | None, Flow | None] | None = None


class _Checkout:
    def __init__(self, *, single_transaction: bool) -> None:
        self.connection: AsyncConnection | None = None
        self.acquired_at: float | None = None
        self.exits = AsyncExitStack()
        self.single_transaction = single_transaction
        self.shared_session: AsyncSession | None = None
        self.shared_exits = AsyncExitStack()
        self.prefetch: _Prefetch | None = None
        self.released = False

    async def separate_transactions(self) -> None:
        self.single_transaction = False
        self.shared_session = None
        self.prefetch = None
        bench.put("admission_single_tx", value=False)
        with bench.timed("admission_scope_close_ms"):
            await self.shared_exits.aclose()

    async def release(self) -> None:
        if not self.released:
            self.released = True
            with bench.timed("admission_release_ms"):
                try:
                    with bench.timed("admission_scope_close_ms"):
                        await self.shared_exits.aclose()
                finally:
                    await self.exits.aclose()
            if self.acquired_at is not None:
                bench.put("admission_checkout_lease_ms", (time.perf_counter() - self.acquired_at) * 1000)


_current: ContextVar[_Checkout | None] = ContextVar("flow_admission_checkout", default=None)


def _eligible(scope: Scope, path: str) -> bool:
    if (
        not config.bench_enabled()
        or os.getenv("LANGFLOW_OPS_BENCH_REUSE_ADMISSION_CHECKOUT") != "1"
        or not config.batching_enabled()
        or config.write_mode() != "wal"
        or scope["type"] != "http"
        or scope["method"] != "POST"
        or scope.get("query_string")
        or not _PATH.fullmatch(path)
    ):
        return False
    headers = dict(scope["headers"])
    size = headers.get(b"content-length", b"")
    return (
        bool(headers.get(b"x-api-key"))
        and b"authorization" not in headers
        and b"cookie" not in headers
        and len(size) <= _MAX_LENGTH_DIGITS
        and size.isdigit()
        and int(size) <= _MAX_BODY
    )


def _use_single_transaction() -> bool:
    if os.getenv("LANGFLOW_OPS_BENCH_SINGLE_ADMISSION_TX") != "1":
        return False
    settings = get_settings_service()
    auth = settings.auth_settings
    return (
        settings.settings.disable_track_apikey_usage is True
        and auth.API_KEY_SOURCE == "db"  # pragma: allowlist secret
        and not auth.EXTERNAL_AUTH_ENABLED
        and not auth.EXTERNAL_AUTH_ACCESS_CEILING_ENABLED
        and not auth.AUTHZ_ENABLED
        and not auth.AUTHZ_AUDIT_ENABLED
        and not auth.AUTHZ_AUDIT_DURABLE
    )


def _prepare_prefetch(scope: Scope, path: str) -> _Prefetch | None:
    if os.getenv("LANGFLOW_OPS_BENCH_PREFETCH_ADMISSION") != "1":
        return None
    try:
        flow_id = UUID(path.split("/")[-2])
    except ValueError:
        return None
    from langflow.services.database.models.api_key.crud import hash_api_key

    return _Prefetch(flow_id, hash_api_key(dict(scope["headers"])[b"x-api-key"].decode("latin-1")))


@lru_cache(maxsize=1)
def _prefetch_statement():
    from langflow.services.database.models.api_key.model import ApiKey
    from langflow.services.database.models.flow.model import Flow
    from langflow.services.database.models.maintenance import MAINTENANCE_ID, MaintenanceState
    from langflow.services.database.models.user.model import User

    # Keep the maintenance flag available even when the supplied key finds no row.
    singleton = select(literal(1)).subquery()
    return (
        select(MaintenanceState.enabled, ApiKey, User, Flow)
        .select_from(singleton)
        .outerjoin(MaintenanceState, MaintenanceState.id == MAINTENANCE_ID)
        .outerjoin(ApiKey, (ApiKey.api_key_hash == bindparam("key_hash")) & ApiKey.is_active.is_(True))
        .outerjoin(User, User.id == ApiKey.user_id)
        .outerjoin(Flow, (Flow.id == bindparam("flow_id")) & (Flow.user_id == User.id))
        .options(defer(Flow.data, raiseload=True))
    )


def _request_prefetch(session: AsyncSession) -> _Prefetch | None:
    binding = _current.get()
    if (
        binding is not None
        and not binding.released
        and binding.shared_session is not None
        and session is binding.shared_session
    ):
        return binding.prefetch
    return None


async def prefetch_maintenance(session: AsyncSession) -> bool | None:
    prefetch = _request_prefetch(session)
    if prefetch is None:
        return None
    with bench.timed("admission_prefetch_ms"):
        result = await session.exec(
            _prefetch_statement(),
            params={"key_hash": prefetch.key_hash, "flow_id": prefetch.flow_id},
        )
        rows = result.all()
    if not rows:
        return None
    if len(rows) == 1:
        enabled, key, user, flow = rows[0]
        prefetch.rows = key, user, flow
    else:
        enabled = rows[0][0]
    bench.put("admission_prefetch_maintenance", value=True)
    return enabled is True


def prefetched_auth(session: AsyncSession, key_hash: str) -> tuple[ApiKey, User] | None:
    prefetch = _request_prefetch(session)
    if prefetch is None or prefetch.rows is None or prefetch.key_hash != key_hash:
        return None
    key, user, _ = prefetch.rows
    if (
        key is None
        or user is None
        or key.permissions is not None
        or not key.is_active
        or key.api_key_hash != key_hash
        or key.user_id != user.id
    ):
        return None
    bench.put("admission_prefetch_auth", value=True)
    return key, user


def prefetched_flow(session: AsyncSession, flow_id: UUID, owner_id: UUID) -> Flow | None:
    prefetch = _request_prefetch(session)
    if prefetch is None or prefetch.rows is None or prefetch.flow_id != flow_id:
        return None
    _, user, flow = prefetch.rows
    if user is None or flow is None or user.id != owner_id or flow.user_id != owner_id or flow.id != flow_id:
        return None
    bench.put("admission_prefetch_flow", value=True)
    return flow


@asynccontextmanager
async def hold(scope: Scope, path: str, receive: Receive):
    """Replay the small, complete request before any database connection is leased."""
    if not _eligible(scope, path):
        yield receive
        return

    messages: deque[Message] = deque()
    received = 0
    complete = False
    while received <= _MAX_BODY and len(messages) < _MAX_MESSAGES:
        message = await receive()
        messages.append(message)
        if message["type"] != "http.request":
            break
        received += len(message.get("body", b""))
        if not message.get("more_body", False):
            complete = received <= _MAX_BODY
            break

    async def replay() -> Message:
        if messages:
            return messages.popleft()
        return await receive()

    if not complete:
        yield replay
        return
    binding = _Checkout(single_transaction=_use_single_transaction())
    if binding.single_transaction:
        binding.prefetch = _prepare_prefetch(scope, path)
    token = _current.set(binding)
    try:
        yield replay
    finally:
        _current.reset(token)
        await binding.release()


@asynccontextmanager
async def session(*, readonly: bool = False):
    """Give each check its own session and transaction on the held connection."""
    binding = _current.get()
    if binding is None or binding.released:
        fallback = session_scope_readonly if readonly else session_scope
        async with fallback() as owned_session:
            yield owned_session
        return

    db = get_db_service()
    if binding.connection is None:
        with bench.timed("admission_acquire_ms"):
            binding.connection = await binding.exits.enter_async_context(db.engine.connect())
        binding.acquired_at = time.perf_counter()
        bench.put("admission_single_tx", binding.single_transaction)
    if binding.single_transaction:
        if binding.shared_session is None:
            binding.shared_session = await binding.shared_exits.enter_async_context(
                db.async_session_maker(bind=binding.connection)
            )
            await binding.shared_session.exec(_READ_ONLY)
        yield binding.shared_session
        return
    async with AsyncExitStack() as session_exit:
        bound_session = await session_exit.enter_async_context(db.async_session_maker(bind=binding.connection))
        try:
            yield bound_session
            if not readonly:
                with bench.timed("admission_commit_ms"):
                    await bound_session.commit()
        finally:
            with bench.timed("admission_scope_close_ms"):
                await session_exit.aclose()


def active() -> bool:
    binding = _current.get()
    return binding is not None and not binding.released


def single_transaction_active() -> bool:
    binding = _current.get()
    return binding is not None and not binding.released and binding.single_transaction


async def use_separate_transactions() -> None:
    binding = _current.get()
    if binding is not None and not binding.released and binding.single_transaction:
        await binding.separate_transactions()


async def release() -> None:
    binding = _current.get()
    if binding is not None:
        await binding.release()
