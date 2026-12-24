"""Listen for one real event on a trigger while its flow is being built.

A capture is a listening window on one trigger. The first real event the
dispatcher submits inside the window becomes the trigger's selected sample, so
a builder can inspect the fields a provider actually sends rather than the
synthetic body of a test event.

What this module guarantees, and where:

* **Capture never changes delivery.** An ``observe`` capture only records which
  dispatched event came first. That event runs the flow exactly as it would
  have without the capture: nothing is consumed, held back, or duplicated.
* **At most one open window per trigger.** The partial unique index
  ``uq_trigger_capture_open`` enforces it, and :func:`start_capture` returns the
  open window instead of starting a second one.
* **One sample per window.** Every transition out of ``listening`` is a
  conditional UPDATE guarded on ``state = 'listening'``, so the dispatcher, a
  cancel, and the maintenance pass cannot each end the same window.
* **Only real events.** Test, replay, and source-hint rows never fill a window,
  and neither does a row created before the window opened.

Matching is decided by the dispatcher, not at intake. An event is captured only
after it passed hint expansion, the provider's own delivery filter, connection
preflight, and quota, which is the only point where the server knows the event
would run.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from lfx.log.logger import logger
from sqlmodel import and_, col, func, select, update

from langflow.services.database.models.trigger.model import Trigger, TriggerCapture, TriggerEvent
from langflow.services.database.models.trigger.schemas import (
    TriggerCaptureMode,
    TriggerCaptureRead,
    TriggerCaptureState,
    TriggerReason,
    TriggerState,
)
from langflow.services.deps import session_scope
from langflow.services.triggers.capabilities import trigger_reason
from langflow.services.triggers.constants import CAPTURE_UNSUPPORTED_KINDS, REPLAY_DEDUPE_PREFIX, TEST_DEDUPE_PREFIX
from langflow.services.triggers.errors import TriggerNotFoundError
from langflow.services.triggers.locking import lock_trigger
from langflow.services.triggers.source_delivery import SOURCE_HINT_FIELD

if TYPE_CHECKING:
    from collections.abc import Collection
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession

#: ``end_reason`` of a window the builder stopped, or that ran out of time.
#: A window that ended because its trigger stopped receiving events carries
#: that trigger's state reason instead, so a client shows the same text the
#: trigger's badge does.
END_REASON_CANCELED = "canceled"
END_REASON_TIMED_OUT = "timed_out"

_LISTENING = TriggerCaptureState.LISTENING.value

_TURN_ON = "Turn on the trigger to listen for an event."
_REFUSALS: dict[TriggerReason, str] = {
    TriggerReason.PENDING: _TURN_ON,
    TriggerReason.PAUSED: _TURN_ON,
    TriggerReason.READY_TO_RESUME: _TURN_ON,
    TriggerReason.SOURCE_SETTINGS_CHANGED: _TURN_ON,
    TriggerReason.PAUSED_BY_ADMIN: (
        "An administrator paused this trigger. It can't listen for an event until it's resumed."
    ),
    TriggerReason.NODE_REMOVED: "This trigger's component isn't on the canvas, so it can't listen for an event.",
    TriggerReason.CONFIG_INVALID: "Fix the trigger's settings, then turn it on to listen for an event.",
    TriggerReason.NEEDS_RECONNECT: "Reconnect the trigger's connection, then turn it on to listen for an event.",
    TriggerReason.CONSENT_REQUIRED: (
        "Allow background runs for the trigger's connection, then turn it on to listen for an event."
    ),
    TriggerReason.ERROR: "The trigger stopped with an error. Fix it, then turn it on to listen for an event.",
    TriggerReason.EXPIRED: "This trigger has expired and can't receive events.",
    TriggerReason.DEAD: "This trigger has stopped permanently and can't receive events.",
    TriggerReason.LISTENER_UNAVAILABLE: (
        "No listener process is running, so this trigger can't receive events. Start one, then listen again."
    ),
    TriggerReason.LISTEN_UNSUPPORTED: (
        "This kind of trigger doesn't receive events from a provider. Send a test event instead."
    ),
}
_DEFAULT_REFUSAL = "This trigger can't listen for an event right now."


class CaptureRefusedError(ValueError):
    """The trigger cannot listen for an event now.

    ``code`` is a ``TriggerReason`` value, so ``refusal_detail`` answers with a
    code a client can show in the reader's language, beside the English message.
    """

    def __init__(self, reason: TriggerReason) -> None:
        super().__init__(_REFUSALS.get(reason, _DEFAULT_REFUSAL))
        self.reason = reason
        self.code = reason.value


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware(value: datetime | None) -> datetime | None:
    """Read a timestamp back as UTC-aware; SQLite returns naive values."""
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def present_capture(capture: TriggerCapture, *, now: datetime | None = None) -> TriggerCaptureRead:
    """The capture as a client should see it at ``now``.

    An open window past its expiry reads as ``timed_out`` before the maintenance
    pass records it, so a client never counts down below zero and never waits
    on a dispatcher that is not running.
    """
    expires_at = _as_aware(capture.expires_at)
    read = TriggerCaptureRead.model_validate(capture).model_copy(
        update={
            "started_at": _as_aware(capture.started_at),
            "expires_at": expires_at,
            "ended_at": _as_aware(capture.ended_at),
        }
    )
    if capture.state == _LISTENING and expires_at is not None and (now or _now()) >= expires_at:
        return read.model_copy(
            update={
                "state": TriggerCaptureState.TIMED_OUT,
                "ended_at": expires_at,
                "end_reason": END_REASON_TIMED_OUT,
            }
        )
    return read


async def open_capture(session: AsyncSession, trigger_id: UUID) -> TriggerCapture | None:
    """The trigger's listening window, if one is open. Served by ``uq_trigger_capture_open``."""
    statement = select(TriggerCapture).where(
        TriggerCapture.trigger_id == trigger_id,
        TriggerCapture.state == _LISTENING,
    )
    return (await session.exec(statement)).first()


def _newer(candidate: TriggerCapture, current: TriggerCapture) -> bool:
    """Break a tie on ``started_at``, which SQLite stores to the second.

    The open window wins, then the one that ended last, then the larger id, so
    the pick never depends on the order the database returns tied rows in.
    :func:`latest_samples` ranks the same way.
    """
    if (candidate.state == _LISTENING) != (current.state == _LISTENING):
        return candidate.state == _LISTENING
    floor = datetime.min.replace(tzinfo=timezone.utc)
    candidate_end = _as_aware(candidate.ended_at) or floor
    current_end = _as_aware(current.ended_at) or floor
    if candidate_end != current_end:
        return candidate_end > current_end
    return candidate.id > current.id


async def latest_captures(session: AsyncSession, trigger_ids: Collection[UUID]) -> dict[UUID, TriggerCapture]:
    """The newest capture on each of ``trigger_ids``, open or ended, in one query."""
    if not trigger_ids:
        return {}
    newest = (
        select(TriggerCapture.trigger_id, func.max(TriggerCapture.started_at).label("started_at"))
        .where(col(TriggerCapture.trigger_id).in_(trigger_ids))
        .group_by(col(TriggerCapture.trigger_id))
        .subquery()
    )
    statement = select(TriggerCapture).join(
        newest,
        and_(
            newest.c.trigger_id == TriggerCapture.trigger_id,
            newest.c.started_at == TriggerCapture.started_at,
        ),
    )
    captures: dict[UUID, TriggerCapture] = {}
    for capture in (await session.exec(statement)).all():
        current = captures.get(capture.trigger_id)
        if current is None or _newer(capture, current):
            captures[capture.trigger_id] = capture
    return captures


async def latest_samples(session: AsyncSession, trigger_ids: Collection[UUID]) -> dict[UUID, UUID]:
    """The sample event of each trigger: the newest captured event whose ledger row still exists.

    Joined to the ledger rather than trusting ``event_id``, because SQLite does
    not enforce the ``ON DELETE SET NULL`` a purge relies on.
    """
    if not trigger_ids:
        return {}
    captured = and_(
        col(TriggerCapture.trigger_id).in_(trigger_ids),
        TriggerCapture.state == TriggerCaptureState.CAPTURED.value,
    )
    ledger_row = and_(
        col(TriggerEvent.id) == col(TriggerCapture.event_id),
        col(TriggerEvent.trigger_id) == col(TriggerCapture.trigger_id),
    )
    newest = (
        select(TriggerCapture.trigger_id, func.max(TriggerCapture.started_at).label("started_at"))
        .join(TriggerEvent, ledger_row)
        .where(captured)
        .group_by(col(TriggerCapture.trigger_id))
        .subquery()
    )
    statement = (
        select(TriggerCapture.trigger_id, TriggerCapture.event_id)
        .join(TriggerEvent, ledger_row)
        .join(
            newest,
            and_(
                newest.c.trigger_id == TriggerCapture.trigger_id,
                newest.c.started_at == TriggerCapture.started_at,
            ),
        )
        .where(captured)
        # Windows tied on a whole second come back in the order :func:`_newer`
        # ranks them, so the last one kept below is the one ``latest_captures`` picks.
        .order_by(col(TriggerCapture.ended_at), col(TriggerCapture.id))
    )
    return {
        trigger_id: event_id for trigger_id, event_id in (await session.exec(statement)).all() if event_id is not None
    }


async def _finish(
    session: AsyncSession,
    capture: TriggerCapture,
    *,
    state: TriggerCaptureState,
    end_reason: str | None,
    ended_at: datetime | None,
    event_id: UUID | None = None,
) -> bool:
    """End ``capture`` if it is still listening. Returns whether this call ended it.

    Guarded on ``state = 'listening'``, so of two writers racing to end one
    window exactly one sees ``rowcount == 1``.
    """
    values: dict[str, object] = {"state": state.value, "end_reason": end_reason, "ended_at": ended_at}
    if event_id is not None:
        values["event_id"] = event_id
    result = await session.exec(
        update(TriggerCapture)
        .where(col(TriggerCapture.id) == capture.id, col(TriggerCapture.state) == _LISTENING)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        return False
    await session.refresh(capture)
    return True


async def _require_can_listen(
    session: AsyncSession, row: Trigger, *, recovery_reason: TriggerReason | None = None
) -> None:
    """Refuse a start the trigger could never serve, with the reason its badge already shows.

    Only a trigger that is on can listen, because an ``observe`` capture adds
    nothing to delivery. A trigger fed only by the listener process also needs a
    listener running, or the window would expire without a chance of an event.

    ``recovery_reason`` is the caller's reading of the trigger's connection, as
    ``trigger_capabilities`` takes it. Without it, a trigger that waits on a
    reconnect would be refused with ``needs_reconnect`` even when its badge
    shows ``ready_to_resume`` or ``consent_required``.
    """
    if row.kind in CAPTURE_UNSUPPORTED_KINDS:
        raise CaptureRefusedError(TriggerReason.LISTEN_UNSUPPORTED)
    if row.state != TriggerState.ACTIVE.value:
        raise CaptureRefusedError(trigger_reason(row, recovery_reason=recovery_reason) or TriggerReason.ERROR)
    from langflow.services.triggers.listeners.availability import listener_running, needs_listener

    if needs_listener(row) and not await listener_running(session):
        raise CaptureRefusedError(TriggerReason.LISTENER_UNAVAILABLE)


async def start_capture(
    session: AsyncSession,
    *,
    trigger_id: UUID,
    user_id: UUID | None,
    timeout_s: int,
    recovery_reason: TriggerReason | None = None,
) -> tuple[TriggerCapture, bool]:
    """Open a listening window on the trigger, or return the one already open.

    Returns ``(capture, created)``. The trigger's write lock serializes this
    with a concurrent start and with state changes, so the state checked here is
    the state the window opens against. An open window that has run out of time
    is recorded as timed out and replaced. ``recovery_reason`` only changes the
    code a refusal carries; see :func:`_require_can_listen`.

    ``started_at`` comes from the database clock, the same clock that stamps a
    ledger row's ``created_at``, so the "created after the window opened" rule
    does not depend on clock skew between the API and the database.
    """
    row = await lock_trigger(session, trigger_id)
    if row is None:
        raise TriggerNotFoundError(str(trigger_id))
    await _require_can_listen(session, row, recovery_reason=recovery_reason)
    now = _now()
    current = await open_capture(session, row.id)
    if current is not None:
        expires_at = _as_aware(current.expires_at)
        if expires_at is not None and expires_at > now:
            return current, False
        await _finish(
            session, current, state=TriggerCaptureState.TIMED_OUT, end_reason=END_REASON_TIMED_OUT, ended_at=expires_at
        )
    capture = TriggerCapture(
        trigger_id=row.id,
        started_by_user_id=user_id,
        mode=TriggerCaptureMode.OBSERVE.value,
        state=_LISTENING,
        expires_at=now + timedelta(seconds=timeout_s),
    )
    session.add(capture)
    await session.flush()
    await session.refresh(capture)
    return capture, True


async def cancel_capture(session: AsyncSession, *, trigger_id: UUID) -> TriggerCapture | None:
    """Stop listening. Returns the window this call canceled, or ``None`` when none was open.

    Idempotent. A window already past its expiry is recorded as timed out, not
    canceled, because that is what happened to it.
    """
    current = await open_capture(session, trigger_id)
    if current is None:
        return None
    now = _now()
    expires_at = _as_aware(current.expires_at)
    if expires_at is not None and expires_at <= now:
        await _finish(
            session, current, state=TriggerCaptureState.TIMED_OUT, end_reason=END_REASON_TIMED_OUT, ended_at=expires_at
        )
        return None
    canceled = await _finish(
        session, current, state=TriggerCaptureState.CANCELED, end_reason=END_REASON_CANCELED, ended_at=now
    )
    return current if canceled else None


def is_real_delivery(event: TriggerEvent) -> bool:
    """Whether ``event`` came from the provider, rather than a test, a replay, or a wakeup hint."""
    key = event.dedupe_key or ""
    if key.startswith((f"{TEST_DEDUPE_PREFIX}:", f"{REPLAY_DEDUPE_PREFIX}:")):
        return False
    if event.replay_of_event_id is not None:
        return False
    return not (event.payload or {}).get(SOURCE_HINT_FIELD)


async def claim_dispatched_event(session: AsyncSession, *, trigger: Trigger, event: TriggerEvent) -> bool:
    """Make ``event`` the sample of the trigger's open window, if it is the first real one.

    Must run in the transaction that records ``event`` as dispatched, so the
    sample and the run it started commit together. Returns whether this event
    filled the window.
    """
    if not is_real_delivery(event):
        return False
    current = await open_capture(session, trigger.id)
    if current is None:
        return False
    return await fill_window(session, current, trigger=trigger, event=event)


async def fill_window(session: AsyncSession, window: TriggerCapture, *, trigger: Trigger, event: TriggerEvent) -> bool:
    """Make ``event`` the sample of ``window``, read from :func:`open_capture`. Returns whether it did.

    The dispatcher reads the window first and calls this only when one is
    open, so an event on a trigger nobody listens to costs one read. ``window``
    may have ended since it was read; the guarded write then changes nothing.
    """
    # An observe window watches a trigger that is on. A trigger that left
    # ``active`` mid-window ends it through the maintenance pass instead.
    if window.mode != TriggerCaptureMode.OBSERVE.value or trigger.state != TriggerState.ACTIVE.value:
        return False
    now = _now()
    started_at = _as_aware(window.started_at)
    expires_at = _as_aware(window.expires_at)
    created_at = _as_aware(event.created_at)
    if started_at is None or created_at is None or created_at < started_at:
        return False
    # Reads already report a window past its expiry as timed out; never revive it.
    if expires_at is None or now >= expires_at:
        return False
    # ``trigger`` is the dispatcher's read from before it submitted the run, and
    # a pause can commit while the submit runs. Go by the state stored now.
    if await _stored_state(session, trigger.id) != TriggerState.ACTIVE.value:
        return False
    return await _finish(
        session, window, state=TriggerCaptureState.CAPTURED, end_reason=None, ended_at=now, event_id=event.id
    )


async def _stored_state(session: AsyncSession, trigger_id: UUID) -> str | None:
    """The trigger's state as the database holds it, bypassing any copy the session already loaded."""
    return (await session.exec(select(Trigger.state).where(col(Trigger.id) == trigger_id))).first()


async def end_stale_captures(*, limit: int = 100) -> int:
    """Record the windows that can no longer capture anything. Returns how many it ended.

    Two cases, each a guarded transition:

    * past ``expires_at``: ``timed_out``;
    * an ``observe`` window whose trigger left ``active`` (paused by its owner
      or an operator, moved to ``error`` or ``needs_reconnect``): ``failed``,
      with the trigger's state reason as ``end_reason``.

    Runs in the dispatcher's source-maintenance pass. Reads report an expired
    window as timed out even when no instance runs that pass.
    """
    now = _now()
    ended = 0
    async with session_scope() as session:
        expired = (
            await session.exec(
                select(TriggerCapture)
                .where(TriggerCapture.state == _LISTENING, col(TriggerCapture.expires_at) <= now)
                .limit(limit)
            )
        ).all()
        for capture in expired:
            ended += await _finish(
                session,
                capture,
                state=TriggerCaptureState.TIMED_OUT,
                end_reason=END_REASON_TIMED_OUT,
                ended_at=_as_aware(capture.expires_at),
            )
        stopped = (
            await session.exec(
                select(TriggerCapture, Trigger)
                .join(Trigger, col(Trigger.id) == col(TriggerCapture.trigger_id))
                .where(
                    TriggerCapture.state == _LISTENING,
                    TriggerCapture.mode == TriggerCaptureMode.OBSERVE.value,
                    Trigger.state != TriggerState.ACTIVE.value,
                    # An expired window the pass above had no room for times out on the next pass.
                    col(TriggerCapture.expires_at) > now,
                )
                .limit(limit)
            )
        ).all()
        for capture, trigger in stopped:
            reason = trigger_reason(trigger)
            ended += await _finish(
                session,
                capture,
                state=TriggerCaptureState.FAILED,
                end_reason=reason.value if reason is not None else trigger.state,
                ended_at=now,
            )
    if ended:
        await logger.adebug("Ended %s trigger capture(s) that could no longer capture an event", ended)
    return ended
