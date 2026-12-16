"""Append-and-read half of the trigger event ledger.

The ledger is at-least-once. Producers append freely and rely on
``uq_trigger_event_trigger_dedupe`` to collapse duplicates without poisoning
the caller's transaction. SQLite uses a conflict-aware INSERT so the write
starts a real transaction even when its driver uses legacy transaction control.

The claim/lease half lives in ``dispatcher.py`` so a producer (an ingress route,
a tick) never imports the dispatch machinery.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from lfx.log.logger import logger
from sqlalchemy import and_, func, not_, or_
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, delete, select, update

from langflow.services.database.models.trigger.model import (
    Trigger,
    TriggerCapture,
    TriggerEvent,
    TriggerRenewalObservation,
)
from langflow.services.database.models.trigger.schemas import (
    IN_FLIGHT_EVENT_STATES,
    TERMINAL_EVENT_STATES,
    TriggerCaptureState,
    TriggerEventFilter,
    TriggerEventState,
)
from langflow.services.triggers.constants import REPLAY_DEDUPE_PREFIX, SESSION_PREFIX, TEST_DEDUPE_PREFIX
from langflow.services.triggers.errors import ReplayWindowExpiredError, TriggerEventNotFoundError

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy import ColumnElement
    from sqlmodel.ext.asyncio.session import AsyncSession


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware(value: datetime | None) -> datetime | None:
    """Read a timestamp back as UTC-aware.

    SQLite hands back naive datetimes even for ``DateTime(timezone=True)``
    columns, so every comparison in this module goes through here.
    """
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def holds_concurrency_slot() -> ColumnElement[bool]:
    """In-flight events whose run counts against the trigger's ``concurrency_limit``.

    A run suspended on a human decision uses no compute and may wait indefinitely,
    so it must not hold back the trigger's later events.
    """
    from langflow.services.database.models.jobs.model import Job, JobStatus

    suspended = select(Job.job_id).where(Job.job_id == TriggerEvent.job_id, Job.status == JobStatus.SUSPENDED).exists()
    return and_(col(TriggerEvent.state).in_(sorted(IN_FLIGHT_EVENT_STATES)), not_(suspended))


async def append_event(
    session: AsyncSession,
    *,
    trigger_id: UUID,
    dedupe_key: str,
    payload: dict[str, Any] | None = None,
    available_at: datetime | None = None,
    replay_of_event_id: UUID | None = None,
    state: TriggerEventState = TriggerEventState.PENDING,
    error: str | None = None,
) -> tuple[TriggerEvent, bool]:
    """Append one ledger row. Returns ``(row, created)``.

    ``created`` is False when the database rejected the insert because the
    ``(trigger_id, dedupe_key)`` pair already exists — the deduplication path.
    The existing row is returned so a caller can report the original event id
    (a redelivered provider event should link to the run it already made).
    """
    event = TriggerEvent(
        trigger_id=trigger_id,
        dedupe_key=dedupe_key,
        state=state.value,
        error=error,
        attempt=0,
        available_at=available_at or _now(),
        payload=payload or {},
        replay_of_event_id=replay_of_event_id,
    )
    if session.get_bind().dialect.name == "sqlite":
        # In sqlite3 legacy mode SAVEPOINT does not begin an outer transaction;
        # releasing it would commit the event even if the caller later rolls
        # back. DML starts that transaction, and ON CONFLICT handles only our
        # dedupe constraint without needing a savepoint.
        statement = (
            sqlite_insert(TriggerEvent)
            .values(
                id=event.id,
                trigger_id=trigger_id,
                dedupe_key=dedupe_key,
                state=event.state,
                attempt=event.attempt,
                available_at=event.available_at,
                payload=event.payload,
                error=event.error,
                replay_of_event_id=replay_of_event_id,
            )
            .on_conflict_do_nothing(index_elements=["trigger_id", "dedupe_key"])
            .returning(TriggerEvent)
        )
        inserted = (await session.execute(statement)).scalar_one_or_none()
        if inserted is not None:
            return inserted, True
        existing = await get_event_by_dedupe_key(session, trigger_id=trigger_id, dedupe_key=dedupe_key)
        if existing is None:  # pragma: no cover - insert and lookup share the write transaction
            msg = "Deduplicated trigger event disappeared during insertion."
            raise RuntimeError(msg)
        return existing, False
    try:
        async with session.begin_nested():
            session.add(event)
            await session.flush()
    except IntegrityError:
        # The unique index did its job. Nothing was written; the SAVEPOINT
        # rollback leaves the caller's transaction usable.
        existing = await get_event_by_dedupe_key(session, trigger_id=trigger_id, dedupe_key=dedupe_key)
        if existing is None:  # pragma: no cover - only reachable if the row was deleted mid-race
            raise
        await logger.adebug("Trigger %s: duplicate event %s collapsed by the ledger", trigger_id, dedupe_key)
        return existing, False
    return event, True


async def append_events(
    session: AsyncSession,
    *,
    trigger_id: UUID,
    events: list[tuple[str, dict[str, Any]]],
    state: TriggerEventState = TriggerEventState.PENDING,
    error: str | None = None,
) -> int:
    """Insert a source batch atomically, deduplicating at the database boundary."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    dialect = session.get_bind().dialect.name
    if dialect not in {"sqlite", "postgresql"}:
        created = 0
        for key, payload in events:
            _, inserted = await append_event(
                session, trigger_id=trigger_id, dedupe_key=key, payload=payload, state=state, error=error
            )
            created += int(inserted)
        return created
    insert = sqlite_insert if dialect == "sqlite" else pg_insert
    created = 0
    now = _now()
    # Bound SQL parameter counts independently of source size.
    for offset in range(0, len(events), 100):
        rows = [
            {
                "id": uuid4(),
                "trigger_id": trigger_id,
                "dedupe_key": key,
                "payload": payload,
                "state": state.value,
                "error": error,
                "attempt": 0,
                "available_at": now,
            }
            for key, payload in events[offset : offset + 100]
        ]
        statement = (
            insert(TriggerEvent)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["trigger_id", "dedupe_key"])
            .returning(TriggerEvent.id)
        )
        created += len((await session.execute(statement)).scalars().all())
    return created


async def get_event_by_dedupe_key(session: AsyncSession, *, trigger_id: UUID, dedupe_key: str) -> TriggerEvent | None:
    statement = select(TriggerEvent).where(
        TriggerEvent.trigger_id == trigger_id,
        TriggerEvent.dedupe_key == dedupe_key,
    )
    return (await session.exec(statement)).first()


async def get_event(session: AsyncSession, *, trigger_id: UUID, event_id: UUID) -> TriggerEvent:
    """Fetch one ledger row scoped to its trigger (never by id alone)."""
    statement = select(TriggerEvent).where(TriggerEvent.id == event_id, TriggerEvent.trigger_id == trigger_id)
    row = (await session.exec(statement)).first()
    if row is None:
        raise TriggerEventNotFoundError(str(event_id))
    return row


def _matches(event_filter: TriggerEventFilter):
    """The ledger condition for ``event_filter``; the events drawer labels rows by the same rules."""
    if event_filter is TriggerEventFilter.FAILED:
        return col(TriggerEvent.state).in_((TriggerEventState.FAILED.value, TriggerEventState.DEAD.value))
    if event_filter is TriggerEventFilter.SKIPPED:
        return TriggerEvent.state == TriggerEventState.SKIPPED.value
    is_replay = or_(
        col(TriggerEvent.replay_of_event_id).is_not(None),
        col(TriggerEvent.dedupe_key).startswith(f"{REPLAY_DEDUPE_PREFIX}:"),
    )
    if event_filter is TriggerEventFilter.REPLAYS:
        return is_replay
    return and_(col(TriggerEvent.dedupe_key).startswith(f"{TEST_DEDUPE_PREFIX}:"), not_(is_replay))


async def list_events(
    session: AsyncSession,
    *,
    trigger_id: UUID,
    limit: int = 50,
    offset: int = 0,
    event_filter: TriggerEventFilter | None = None,
) -> list[TriggerEvent]:
    """A page of ``trigger_id``'s events, newest first, optionally only those ``event_filter`` matches."""
    statement = select(TriggerEvent).where(TriggerEvent.trigger_id == trigger_id)
    if event_filter is not None:
        statement = statement.where(_matches(event_filter))
    statement = (
        statement.order_by(col(TriggerEvent.created_at).desc(), col(TriggerEvent.id).desc()).offset(offset).limit(limit)
    )
    return list((await session.exec(statement)).all())


async def session_origins(
    session: AsyncSession,
    *,
    flow_id: UUID,
    session_ids: list[str],
) -> list[tuple[str, Trigger, datetime]]:
    """For each of ``session_ids`` a trigger on ``flow_id`` started: the trigger and its first event's time.

    A run's session id is the correlation key between the run and its event,
    so the ledger already knows what started each one. Other ids are skipped.
    """
    trigger_sessions = [sid for sid in session_ids if sid.startswith(f"{SESSION_PREFIX}:")]
    if not trigger_sessions:
        return []
    started_at = func.min(TriggerEvent.created_at)
    statement = (
        select(TriggerEvent.session_id, TriggerEvent.trigger_id, started_at)
        .join(Trigger, col(Trigger.id) == col(TriggerEvent.trigger_id))
        .where(Trigger.flow_id == flow_id, col(TriggerEvent.session_id).in_(trigger_sessions))
        .group_by(TriggerEvent.session_id, TriggerEvent.trigger_id)
    )
    starts = (await session.exec(statement)).all()
    triggers = {
        row.id: row
        for row in (
            await session.exec(select(Trigger).where(col(Trigger.id).in_({trigger_id for _, trigger_id, _ in starts})))
        ).all()
    }
    return [
        (session_id, triggers[trigger_id], first) for session_id, trigger_id, first in starts if trigger_id in triggers
    ]


async def replay_event(
    session: AsyncSession,
    *,
    trigger_id: UUID,
    event_id: UUID,
    replay_window_days: int,
) -> TriggerEvent:
    """Append a NEW pending row carrying the original payload.

    Replay never rewinds the original row: the ledger is an audit trail. The new
    row links back through ``replay_of_event_id`` and takes a fresh dedupe key,
    so it flows through the same claim/dispatch path as a first delivery. A
    distinct request gets its own key, including concurrent replays of one event.
    """
    original = await get_event(session, trigger_id=trigger_id, event_id=event_id)
    created_at = _as_aware(original.created_at)
    if created_at is not None and created_at < _now() - timedelta(days=replay_window_days):
        raise ReplayWindowExpiredError(replay_window_days)

    dedupe_key = f"{REPLAY_DEDUPE_PREFIX}:{event_id}:{uuid4()}"
    replay, _created = await append_event(
        session,
        trigger_id=trigger_id,
        dedupe_key=dedupe_key,
        payload=original.payload,
        replay_of_event_id=original.id,
        state=TriggerEventState.SKIPPED
        if original.state == TriggerEventState.SKIPPED.value
        else TriggerEventState.PENDING,
        error=original.error if original.state == TriggerEventState.SKIPPED.value else None,
    )
    return replay


async def purge_events(
    session: AsyncSession,
    *,
    retention_days: int,
    now: datetime | None = None,
) -> int:
    """Delete terminal ledger rows older than the retention window.

    Only terminal rows are purged: a pending or in-flight row is work that has
    not happened yet, however old it looks. Returns the number of rows removed.

    Ended captures go with the same cutoff, counted from when they ended. An
    open capture is kept. The two conditions are independent: a capture can
    outlive its sample, and a sample that is not yet terminal outlives its
    capture. A capture whose sample is purged keeps its other fields and loses
    its ``event_id`` here, because SQLite does not enforce the foreign key's
    ``ON DELETE SET NULL``.
    """
    cutoff = (now or _now()) - timedelta(days=retention_days)
    await session.exec(delete(TriggerRenewalObservation).where(TriggerRenewalObservation.observed_at < cutoff))
    await session.exec(
        delete(TriggerCapture).where(
            col(TriggerCapture.state) != TriggerCaptureState.LISTENING.value,
            col(TriggerCapture.ended_at) < cutoff,
        )
    )
    purged = and_(
        col(TriggerEvent.state).in_(sorted(TERMINAL_EVENT_STATES)),
        col(TriggerEvent.created_at) < cutoff,
    )
    await session.exec(
        update(TriggerCapture)
        .where(col(TriggerCapture.event_id).in_(select(TriggerEvent.id).where(purged)))
        .values(event_id=None)
        .execution_options(synchronize_session=False)
    )
    statement = delete(TriggerEvent).where(purged)
    result = await session.exec(statement)  # type: ignore[call-overload]
    return int(result.rowcount or 0)
