"""The write pause that keeps an instance still while its data is copied to a new instance.

The copy runs while this server keeps serving, and a write that lands during it is
lost without a report. While the pause is on, the middleware refuses every request
that could change the instance, and the loops that write without a request skip
their work by asking is_paused().

The pause is a field of the migration record, CONFIG_DIR/migrations/migration.json:

    "pause": {"frozen_at": "<ISO time>", "frozen_by": "<username>"}

It lives outside the database because the database is what moves: a flag stored
there would travel to the new instance, which would then boot refusing writes.

A pause that still waits for the changes let in before it is written as "pausing",
with the same fields. It refuses new changes as a pause does, and is a pause for
nothing else: no check and no copy is measured against it.

A pause counts only once every change that was let in before it has ended. Each such
change holds a place, writing(), from before it asks about the pause until it is over,
and the pause waits in drained() until no place is held. Places are kept in this
worker and, for the other workers, held as a shared lock on CONFIG_DIR/migrations/pause.lock,
which the kernel lets go of when a process dies.

Each place says what holds it, so that a pause that gives up waiting can tell the admin
what is still under way: under_way().
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import os
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastapi import HTTPException, Request, WebSocket, WebSocketException
from lfx.log.logger import logger
from lfx.services.settings.feature_flags import FEATURE_FLAGS
from sqlalchemy.exc import SQLAlchemyError
from starlette.responses import JSONResponse

from langflow.services.deps import get_settings_service, session_scope_readonly
from langflow.services.maintenance.state import MAINTENANCE_REFUSAL, changes_here, maintenance_enabled

try:
    import fcntl
except ImportError:  # Windows
    # ponytail: without flock only this worker's changes are counted, so a pause there can begin
    # while another worker still writes. Use msvcrt.locking if Langflow runs several workers on Windows.
    fcntl = None

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator
    from contextlib import AbstractAsyncContextManager

    from sqlalchemy.ext.asyncio import AsyncSession

_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# What the admin still needs: a session, and the migration steps, which include ending the pause.
_ALLOWED_PATHS = frozenset({"/api/v1/login", "/api/v1/refresh", "/api/v1/logout", "/api/v1/auto_login"})
_ALLOWED_PREFIX = "/api/v1/migration/"
# These routes check administrator access before taking their write slot through
# changes_the_instance. Middleware refusal would hide their authentication errors.
_REPAIR_PATHS = frozenset({"/api/v1/upgrade-repairs/preview", "/api/v1/upgrade-repairs/apply"})
_UPGRADE_REPORT_PATHS = frozenset({"/api/v1/upgrade-reports", "/api/v1/upgrade-reports/checks"})
# What a change is told while the pause is on.
REFUSAL = "This instance is being migrated."
REPAIR_REFUSAL = "The instance migration pause does not permit repairs"

# Which record file was last read, and what it said.
_seen: tuple[str, int, int, int] | None = None
_paused = False
# The changes this worker let in that have not ended: each place, with what holds it and since when.
_held: dict[int, dict[str, Any]] = {}
_places = itertools.count()
# Seconds between two looks at whether every change has ended.
_DRAIN_POLL = 0.05
# Set only after the middleware verifies the actual caller's credential.
_maintenance_caller: ContextVar[UUID | None] = ContextVar("maintenance_caller", default=None)
# Seconds that this process can reuse or join a read of the shared maintenance flag.
# A separate read for each write request would take a second connection from the pool.
# After maintenance turns on in another process, wait for this window to pass and for
# already admitted writes to finish before applying repairs or taking the final backup.
MAINTENANCE_READ_TTL = 3.0
# The last verified read: the event loop it was made on, the flag changes this process had made,
# when the read began, and what it said.
_maintenance_read: tuple[asyncio.AbstractEventLoop, int, float, bool] | None = None
# The same fields for the read under way, with its task in place of the result.
_maintenance_reading: tuple[asyncio.AbstractEventLoop, int, float, asyncio.Task[bool | None]] | None = None


def is_paused() -> bool:
    """Whether the pause is on.

    Every worker process asks on each request, so the answer costs one stat: the
    record is read again only when the file was replaced or changed. A missing record
    means not paused. A record that cannot be read or parsed means paused, because a
    damaged record must not lift a pause that was on.
    """
    global _seen, _paused  # noqa: PLW0603
    if not FEATURE_FLAGS.instance_migration:
        return False
    path = Path(get_settings_service().settings.config_dir) / "migrations" / "migration.json"
    try:
        # ponytail: a blocking stat on the event loop, microseconds on a local disk. Move it to a
        # thread if CONFIG_DIR ever sits on a slow network mount.
        stat = path.stat()
        # The record is replaced by rename, so the inode changes even when the time and size do not.
        seen = (str(path), stat.st_ino, stat.st_mtime_ns, stat.st_size)
        if seen != _seen:
            record = json.loads(path.read_bytes())
            # A pause that still waits for the changes before it refuses new ones, as a pause does.
            _seen, _paused = seen, any((record.get(key) or {}).get("frozen_at") for key in ("pause", "pausing"))
    except FileNotFoundError:
        _seen = None
        return False
    except (OSError, ValueError, AttributeError):
        _seen = None
        return True
    return _paused


async def is_database_paused() -> bool:
    """Whether the shared flag, as last read within MAINTENANCE_READ_TTL, pauses changes."""
    return await _database_pause_status() is not False


async def _database_pause_status(
    session_maker: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,
    *,
    warn: bool = True,
) -> bool | None:
    """Keep an unavailable flag distinct from a verified maintenance decision.

    A verified read against the default database is used again for MAINTENANCE_READ_TTL
    seconds, measured from when the read began, until this process changes the flag. A read
    that fails is not kept: the next request reads again.

    A caller that owns its own engine passes its session maker so the decision is
    taken against the database it would write to, bypassing the process-wide cache:
    an embedded writer can point at a different database than the one the service
    manager holds.
    """
    if session_maker is not None:
        try:
            async with session_maker() as session:
                return await maintenance_enabled(session)
        except SQLAlchemyError:
            # A failed read cannot authorize a write while the shared flag is unknown.
            if warn:
                await logger.awarning("Maintenance status is unavailable. New changes are paused.")
            return None
    global _maintenance_reading  # noqa: PLW0603
    loop = asyncio.get_running_loop()
    changes = changes_here()
    now = time.monotonic()
    read = _maintenance_read
    if read is not None and read[0] is loop and read[1] == changes and now - read[2] < MAINTENANCE_READ_TTL:
        return read[3]
    reading = _maintenance_reading
    if (
        reading is None
        or reading[0] is not loop
        or reading[1] != changes
        or now - reading[2] >= MAINTENANCE_READ_TTL
        or reading[3].done()
    ):
        reading = (loop, changes, now, loop.create_task(_read_maintenance_flag(loop, changes, now, warn=warn)))
        _maintenance_reading = reading
    # A request that is cancelled must not cancel the read that other requests wait for.
    return await asyncio.shield(reading[3])


async def _read_maintenance_flag(
    loop: asyncio.AbstractEventLoop,
    changes: int,
    began: float,
    *,
    warn: bool = True,
) -> bool | None:
    global _maintenance_read  # noqa: PLW0603
    try:
        async with session_scope_readonly() as session:
            enabled = await maintenance_enabled(session)
    except SQLAlchemyError:
        # A failed read cannot authorize a write while the shared flag is unknown.
        if warn:
            await logger.awarning("Maintenance status is unavailable. New changes are paused.")
        return None
    # An expired read can finish after its replacement has already filled the cache.
    if changes == changes_here() and time.monotonic() - began < MAINTENANCE_READ_TTL:
        _maintenance_read = (loop, changes, began, enabled)
    return enabled


async def maintenance_pauses_writes(
    session_maker: Callable[[], AbstractAsyncContextManager[AsyncSession]],
) -> bool:
    """Whether the maintenance flag refuses writes, read through ``session_maker``.

    Only a verified flag pauses. An unreadable one does not, because the caller
    writes through the same engine: the write reports its own failure instead of
    being preceded by a pause nobody recorded. Reading it as a pause starves the
    caller silently, which is how a telemetry writer stops pruning for good.
    """
    return await _database_pause_status(session_maker, warn=False) is True


async def writes_paused() -> bool:
    """Whether either pause source refuses new background work."""
    return await write_refusal() is not None


def admitted_maintenance_caller() -> UUID | None:
    """Carry a verified request caller into work admitted by that request."""
    return _maintenance_caller.get()


async def write_refusal(
    caller_id: UUID | None = None,
    *,
    check_file: bool = True,
    session_maker: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,
) -> str | None:
    """Apply both sources without deriving repair access from a resource owner."""
    if check_file and is_paused():
        return REFUSAL
    if session_maker is not None:
        # A caller that writes through its own engine is answered from that engine.
        # An unreadable flag there must not read as maintenance: nothing recorded a
        # pause, and the caller's own write would have reported the real failure.
        return MAINTENANCE_REFUSAL if await maintenance_pauses_writes(session_maker) else None
    paused = await _database_pause_status()
    if paused is False:
        return None
    if paused is None:
        return MAINTENANCE_REFUSAL
    if caller_id is not None:
        from langflow.services.auth.utils import get_current_active_superuser
        from langflow.services.database.models.user.model import User

        try:
            async with session_scope_readonly() as session:
                user = await session.get(User, caller_id)
                if user is not None and await get_current_active_superuser(user) is not None:
                    return None
        except (HTTPException, SQLAlchemyError):
            pass
    return MAINTENANCE_REFUSAL


@contextlib.asynccontextmanager
async def write_admission(
    kind: str = "loop",
    *,
    method: str | None = None,
    path: str | None = None,
    name: str | None = None,
    caller_id: UUID | None = None,
    session_maker: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,
) -> AsyncIterator[str | None]:
    """Keep the file pause's drain slot and name the source that denied admission."""
    with writing(kind, method=method, path=path, name=name) as let_in:
        refusal = await write_refusal(caller_id, check_file=False, session_maker=session_maker) if let_in else REFUSAL
        token = _maintenance_caller.set(caller_id if refusal is None else None)
        try:
            yield refusal
        finally:
            _maintenance_caller.reset(token)


@contextlib.asynccontextmanager
async def async_writing(
    kind: str = "loop",
    *,
    method: str | None = None,
    path: str | None = None,
    name: str | None = None,
    session_maker: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,
) -> AsyncIterator[bool]:
    """Keep the file pause's drain slot and also honor database maintenance."""
    async with write_admission(kind, method=method, path=path, name=name, session_maker=session_maker) as refusal:
        yield refusal is None


async def _superuser(scope, receive=None, send=None) -> UUID | None:
    """Resolve the caller through the configured authentication service before allowing repairs."""
    from langflow.services.auth.exceptions import AuthenticationError
    from langflow.services.auth.utils import (
        get_current_active_superuser,
        get_current_user,
        get_current_user_for_websocket,
        oauth2_login,
    )

    try:
        async with session_scope_readonly() as session:
            if scope["type"] == "websocket":
                if receive is None or send is None:
                    return None
                user = await get_current_user_for_websocket(WebSocket(scope, receive, send), session)
            else:
                request = Request(scope)
                user = await get_current_user(
                    request,
                    await oauth2_login(request),
                    request.query_params.get("x-api-key"),
                    request.headers.get("x-api-key"),
                    session,
                )
            admin = await get_current_active_superuser(user)
            return admin.id if admin is not None else None
    except (AuthenticationError, HTTPException, WebSocketException, SQLAlchemyError):
        return None


# A request holds a place, and so does each pass of a loop that writes with no request around it: the
# trigger listeners, the flow sync from disk, the trigger dispatcher, the audit cleanup and the telemetry
# writer. A run that goes on with no request around it holds one as well. A task that a request leaves
# running, or that the background executor starts, holds it through writing_on(). A call that a protocol
# runs in a task of its own, as MCP over SSE does, holds it through writing() where the call begins. An
# A2A run holds it through writing_until_told(), because the SDK saves what the run ended with afterwards.
@contextlib.contextmanager
def writing(
    kind: str = "loop", *, method: str | None = None, path: str | None = None, name: str | None = None
) -> Iterator[bool]:
    """Hold a place among the changes a pause waits for, and say whether this one may go ahead.

    The place is taken before the pause is asked about. A pause that is written just after
    finds the place held and waits for the change. One that was written just before is seen
    here, and the change does not go ahead. Asking first would leave a gap between the two.

    The arguments say what holds the place: a "request" by its method and path, a "websocket"
    by its path, a "loop" or a "task" by its name. They are what under_way() tells.

    With the feature off there is no pause to wait, so no place is taken and no lock.
    """
    if not FEATURE_FLAGS.instance_migration:
        yield True
        return
    held = next(_places)
    _held[held] = {"kind": kind, "method": method, "path": path, "name": name, "since": time.time()}
    place = None
    try:
        let_in = True
        if fcntl:
            try:
                place = _lock(fcntl.LOCK_SH)
            except BlockingIOError:
                # A pause holds the lock for itself, the instant it checks that nothing is going.
                let_in = False
            except OSError:
                # No lock to share in a CONFIG_DIR this process cannot use. A pause cannot take it
                # either and is refused, so no change has to be stopped for it.
                pass
        yield let_in and not is_paused()
    finally:
        if place is not None:
            os.close(place)
        del _held[held]


def writing_on(task: asyncio.Task, *, name: str) -> None:
    """Keep a place for work that goes on after the request that started it has answered.

    A request holds its place only until it answers. Work that it leaves running in a task of
    its own would then be under way with nothing to show for it: no place, and no job until it
    writes one. So the place is taken here, while the request still holds its own, and is let
    go when the task ends, however it ends.

    The task of a background run holds one in the same way. Its job says that the run is over
    before the task is: a run that was told to stop still writes how it ended.

    Whether a pause is on is not asked. The work belongs to a change that was already let in.
    """
    if not FEATURE_FLAGS.instance_migration:
        return
    place = contextlib.ExitStack()
    place.enter_context(writing("task", name=name))
    task.add_done_callback(lambda _ended: place.close())


def writing_until_told(name: str) -> Callable[[], None] | None:
    """Hold a place for work whose end only its owner can tell, and return what lets the place go.

    None with the feature off: there is no pause to wait, so no place is taken.
    """
    if not FEATURE_FLAGS.instance_migration:
        return None
    place = contextlib.ExitStack()
    place.enter_context(writing("task", name=name))
    return place.close


async def drained(seconds: float) -> bool:
    """Wait until no change is still going, in any worker. False when the time is up and one still is."""
    deadline = time.monotonic() + seconds
    # Other processes hold the lock, so there is no event to wait on.
    while not _still():
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(_DRAIN_POLL)
    return True


def under_way() -> dict[str, Any]:
    """What a pause is still waiting for, to tell the admin when it gives up.

    "changes" are the places this worker holds, the oldest first, each with what holds it and
    since when. "elsewhere" says that another worker holds one. It shows only once this worker
    holds none: the lock says that a place is held and never whose.
    """
    changes = [
        {**change, "since": datetime.fromtimestamp(change["since"], timezone.utc).isoformat()}
        for change in sorted(_held.values(), key=lambda change: change["since"])
    ]
    # ponytail: a change in another worker is not named. Give each place a file of its own that says
    # what holds it, in place of the one shared lock, if admins of several workers need the names.
    return {"changes": changes, "elsewhere": not changes and not _still()}


def _still() -> bool:
    if _held:
        return False
    if fcntl is None:
        return True
    try:
        # Taken only when no worker holds a place, and let go at once.
        os.close(_lock(fcntl.LOCK_EX))
    except BlockingIOError:
        return False
    return True


def _lock(mode: int) -> int:
    """Take the lock that workers share, without waiting. BlockingIOError when another holder is in the way."""
    path = Path(get_settings_service().settings.config_dir) / "migrations" / "pause.lock"
    # ponytail: flock needs a CONFIG_DIR that every worker shares, and over NFS it is one lock per
    # process, which is why this worker's own changes are counted as well.
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except FileNotFoundError:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
    except OSError:
        os.close(descriptor)
        raise
    return descriptor


class MigrationPauseMiddleware:
    """Refuses, while the pause is on, every request that could change the instance.

    Pure ASGI so that it also sees websocket connections: voice mode writes messages
    over one.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in {"http", "websocket"} or _passes_while_paused(scope):
            await self.app(scope, receive, send)
            return
        # Held for the whole of the request, its upload and its response included.
        kind = "request" if scope["type"] == "http" else "websocket"
        with writing(kind, method=scope.get("method"), path=_path(scope)) as let_in:
            if let_in:
                paused = await _database_pause_status()
                caller_id = await _superuser(scope, receive, send) if paused is True else None
                if paused is False or caller_id is not None:
                    token = _maintenance_caller.set(caller_id)
                    try:
                        await self.app(scope, receive, send)
                    finally:
                        _maintenance_caller.reset(token)
                    return
                response = JSONResponse({"detail": MAINTENANCE_REFUSAL}, status_code=503)
                await response(scope, receive, send)
                return
        # On a websocket scope the same response refuses the handshake.
        response = JSONResponse({"detail": REFUSAL}, status_code=503)
        await response(scope, receive, send)


async def changes_the_instance(request: Request) -> AsyncIterator[None]:
    """Guard writes on GET routes and routes that must authenticate before checking the pause.

    The middleware lets every GET through as a read. A route that writes on one, such as the
    callback an OAuth provider sends the browser back to, says so with this dependency. Its
    request then holds a place like any other change and is refused while the pause is on.
    Repair routes place this dependency after administrator authentication for the same guard.
    """
    with writing("request", method=request.method, path=_path(request.scope)) as let_in:
        if not let_in:
            detail = REPAIR_REFUSAL if _path(request.scope) in _REPAIR_PATHS else REFUSAL
            raise HTTPException(status_code=503, detail=detail)
        caller_id = None
        paused = await _database_pause_status()
        if paused is not False:
            caller_id = await _superuser(request.scope) if paused is True else None
            if caller_id is None:
                raise HTTPException(status_code=503, detail=MAINTENANCE_REFUSAL)
        token = _maintenance_caller.set(caller_id)
        try:
            yield
        finally:
            _maintenance_caller.reset(token)


def _passes_while_paused(scope) -> bool:
    # A read changes nothing. A route that writes on a GET depends on changes_the_instance().
    if scope.get("method") in _READ_METHODS:
        return True
    path = _path(scope)
    # The check holds no place for its run, which can take many minutes. It asks about the pause itself.
    if scope.get("method") == "POST" and (path in _REPAIR_PATHS or path in _UPGRADE_REPORT_PATHS):
        return True
    return path in _ALLOWED_PATHS or f"{path}/".startswith(_ALLOWED_PREFIX)


def _path(scope) -> str:
    """The path the router matches, which leaves out a configured root path. Never the query: it can hold a key."""
    path, root_path = scope["path"], scope.get("root_path", "")
    if root_path and path.startswith(f"{root_path}/"):
        path = path[len(root_path) :]
    return path
