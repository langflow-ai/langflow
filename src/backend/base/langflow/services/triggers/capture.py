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

A trigger its owner left ``pending`` or ``paused`` can listen too, in
``sample_only`` mode:

* **Armed for the window only.** Starting arms the trigger through the same
  enable path ``/enable`` uses, and the window and the ``active`` state commit
  together. Every event the dispatcher accepts while the window is open is
  recorded as ``skipped`` with the code ``sample_only`` and never runs, so it
  reserves no run quota. The first one becomes the sample.
* **Disarmed when the window ends.** :func:`disarm_capture` retires the
  trigger's provider subscriptions through ``revoke_for_trigger``, the same path
  ``/disable`` uses, and returns the trigger to the state it had before. That
  includes a trigger the system took out of service while the window held it
  (``error``, ``needs_reconnect``), which keeps its error as the reason. A
  trigger its owner or an operator paused is left as it is. Any event still
  queued from the window is skipped, and the dispatcher skips one that was
  already claimed.
* **Never left armed for someone else to resume.** A trigger in an armed
  state (``active``, ``error``, ``needs_reconnect``) is one its owner turned
  on; a canvas save heals ``error`` back to ``active``, and an operator's bulk
  resume re-arms what their bulk pause took out. Disarm restores every armed
  state, and an operator's bulk pause ends the window and disarms it
  (:func:`release_sample_hold`) instead of pausing it as an administrator.
* **The owner can take over.** Turning the trigger on for real while it listens
  (:func:`promote_to_observe`, called from ``enable``) turns the window into an
  ``observe`` window, and later events run as usual.

Matching is decided by the dispatcher, not at intake. An event is captured only
after it passed hint expansion, the provider's own delivery filter, and
connection preflight. An observed event has also passed quota, which is the only
point where the server knows the event would run.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from lfx.log.logger import logger
from sqlmodel import and_, col, func, not_, or_, select, update

from langflow.services.database.models.trigger.model import Trigger, TriggerCapture, TriggerEvent
from langflow.services.database.models.trigger.schemas import (
    TriggerCaptureMode,
    TriggerCaptureRead,
    TriggerCaptureState,
    TriggerEventState,
    TriggerReason,
    TriggerState,
)
from langflow.services.deps import session_scope
from langflow.services.triggers.capabilities import can_listen_for_sample, trigger_reason
from langflow.services.triggers.constants import (
    CAPTURE_UNSUPPORTED_KINDS,
    REPLAY_DEDUPE_PREFIX,
    SAMPLE_ONLY_EVENT_ERROR,
    TEST_DEDUPE_PREFIX,
)
from langflow.services.triggers.errors import TriggerNotFoundError
from langflow.services.triggers.locking import lock_trigger, lock_trigger_for_admission
from langflow.services.triggers.source_delivery import SOURCE_HINT_FIELD

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Collection
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession

    #: Arms a trigger that is not on, as ``TriggerService.enable`` does, and
    #: returns the armed row.
    ArmTrigger = Callable[[AsyncSession, Trigger], Awaitable[Trigger]]

#: ``end_reason`` of a window the builder stopped, or that ran out of time.
#: A window that ended because its trigger stopped receiving events carries
#: that trigger's state reason instead, so a client shows the same text the
#: trigger's badge does.
END_REASON_CANCELED = "canceled"
END_REASON_TIMED_OUT = "timed_out"

_LISTENING = TriggerCaptureState.LISTENING.value
_OBSERVE = TriggerCaptureMode.OBSERVE.value
_SAMPLE_ONLY = TriggerCaptureMode.SAMPLE_ONLY.value

#: Pending, paused, and the canvas-change pause all listen in sample-only mode,
#: so their reasons are never a refusal. ``ready_to_resume`` still is on a
#: trigger waiting on a reconnect: only turning it on serves it again.
_REFUSALS: dict[TriggerReason, str] = {
    TriggerReason.READY_TO_RESUME: "Turn on the trigger to listen for an event.",
    TriggerReason.PAUSED_BY_ADMIN: (
        "An administrator paused this trigger. It can't listen for an event until it's resumed."
    ),
    TriggerReason.NODE_REMOVED: "This trigger's component isn't on the canvas, so it can't listen for an event.",
    TriggerReason.CONFIG_INVALID: "Fix the trigger's settings, then listen again.",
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


async def _require_listener(session: AsyncSession, row: Trigger) -> None:
    """Refuse a window that a trigger fed only by the listener process could never fill.

    With no listener running, the window would expire without a chance of an
    event, so the start is refused with the reason the trigger's badge shows.
    """
    from langflow.services.triggers.listeners.availability import listener_running, needs_listener

    if needs_listener(row) and not await listener_running(session):
        raise CaptureRefusedError(TriggerReason.LISTENER_UNAVAILABLE)


def _held_on_by_window(row: Trigger) -> bool:
    """Whether ``row`` is still in the state a sample-only window armed it into.

    That is ``active``, or ``pending`` with no error while a push source finishes
    subscribing. Anything else is a later owner, operator, or system decision
    that a window never overrides.
    """
    if row.state == TriggerState.ACTIVE.value:
        return True
    return row.state == TriggerState.PENDING.value and not row.last_error


#: Armed states the system moves a trigger to after it was armed, when it takes
#: it out of service: no owner or operator decision puts a trigger there.
_STOPPED_STATES = frozenset({TriggerState.ERROR.value, TriggerState.NEEDS_RECONNECT.value})


def _disarm_restores(row: Trigger) -> bool:
    """Whether disarming a window that armed ``row`` puts it back in the state it had before.

    True while the window still holds it on, and after the system stopped it
    there (``error`` or ``needs_reconnect``). Left alone, a stopped trigger
    its owner never turned on could run unattended later: a canvas save heals
    ``error`` back to ``active``, and an operator's bulk pause and resume arm
    every armed state. A pause by the owner or an operator, and a ``pending``
    row that carries a configuration error, are decisions a window never
    overrides.
    """
    return _held_on_by_window(row) or row.state in _STOPPED_STATES


def _can_still_capture(window: TriggerCapture, row: Trigger) -> bool:
    """Whether an open ``window`` on ``row`` can still be filled.

    An observe window watches a trigger that is on. A sample-only window also
    waits through a push source's subscription after its arming.
    """
    if window.mode == _SAMPLE_ONLY:
        return _held_on_by_window(row)
    return row.state == TriggerState.ACTIVE.value


def _end_reason_of(row: Trigger) -> str:
    """The ``end_reason`` of a window that ``row`` stopped serving: its state reason."""
    reason = trigger_reason(row)
    return reason.value if reason is not None else row.state


async def _enable(session: AsyncSession, row: Trigger) -> Trigger:
    """Arm ``row`` through ``TriggerService.enable``, the path ``/enable`` takes."""
    from langflow.services.deps import get_trigger_service

    return await get_trigger_service().enable(session, row=row)


async def start_capture(
    session: AsyncSession,
    *,
    trigger_id: UUID,
    user_id: UUID | None,
    timeout_s: int,
    recovery_reason: TriggerReason | None = None,
    arm: ArmTrigger | None = None,
) -> tuple[TriggerCapture, bool]:
    """Open a listening window on the trigger, or return the one already open.

    Returns ``(capture, created)``. The trigger's write lock serializes this
    with a concurrent start and with state changes, so the state checked here is
    the state the window opens against. An open window that has run out of time,
    or whose trigger stopped serving it, is ended and replaced.

    A trigger that is on opens an ``observe`` window. One its owner left
    ``pending`` or ``paused`` is armed with ``arm`` (by default
    ``TriggerService.enable``) and opens a ``sample_only`` window that records
    the state to return to. Arming and the window commit together in the
    caller's transaction. A push source is left ``pending`` by the enable path,
    and the caller finishes its subscription after the commit, as ``/enable``
    does. A trigger that a previous sample-only window still holds on keeps
    being held on by the new one, so it is not disarmed and armed again.

    ``recovery_reason`` only changes the code a refusal carries. Without it, a
    trigger that waits on a reconnect would be refused with ``needs_reconnect``
    even when its badge shows ``ready_to_resume`` or ``consent_required``.

    ``started_at`` comes from the database clock, the same clock that stamps a
    ledger row's ``created_at``, so the "created after the window opened" rule
    does not depend on clock skew between the API and the database.
    """
    peek = await session.get(Trigger, trigger_id)
    if peek is None:
        raise TriggerNotFoundError(str(trigger_id))
    if peek.kind in CAPTURE_UNSUPPORTED_KINDS:
        raise CaptureRefusedError(TriggerReason.LISTEN_UNSUPPORTED)
    # Arming may take the trigger's connection locks, and those come before the
    # trigger's own lock, never after it.
    admitted = peek.state != TriggerState.ACTIVE.value
    if admitted:
        row, _connections = await lock_trigger_for_admission(session, trigger_id)
    else:
        row = await lock_trigger(session, trigger_id)
    if row is None:
        raise TriggerNotFoundError(str(trigger_id))
    now = _now()
    current = await open_capture(session, row.id)
    if current is not None:
        expires_at = _as_aware(current.expires_at)
        if expires_at is not None and expires_at <= now:
            await _finish(
                session,
                current,
                state=TriggerCaptureState.TIMED_OUT,
                end_reason=END_REASON_TIMED_OUT,
                ended_at=expires_at,
            )
        elif _can_still_capture(current, row):
            return current, False
        else:
            await _finish(
                session, current, state=TriggerCaptureState.FAILED, end_reason=_end_reason_of(row), ended_at=now
            )
    # An ended sample-only window not yet disarmed still holds the trigger on.
    ended = await _ended_holding_windows(session, row.id)
    carried = ended[0].restore_state if ended and _held_on_by_window(row) else None
    restore_state: str | None = None
    if row.state == TriggerState.ACTIVE.value:
        # A trigger that is on only for an earlier sample stays armed for this
        # one, and returns to the same state when this window ends.
        mode = TriggerCaptureMode.SAMPLE_ONLY if carried is not None else TriggerCaptureMode.OBSERVE
        restore_state = carried
        await _require_listener(session, row)
    else:
        reason = trigger_reason(row, recovery_reason=recovery_reason)
        if not can_listen_for_sample(row, reason):
            raise CaptureRefusedError(reason or TriggerReason.ERROR)
        if not admitted:
            # The trigger left ``active`` between the read and the lock, and the
            # lock taken cannot arm it. A retry takes the arming lock.
            msg = "The trigger changed while listening started. Try again."
            raise ValueError(msg)
        restore_state = carried or row.state
        for window in ended:
            await _retire(session, window, until=now)
        ended = []
        row = await (arm or _enable)(session, row)
        await _require_listener(session, row)
        mode = TriggerCaptureMode.SAMPLE_ONLY
    capture = TriggerCapture(
        trigger_id=row.id,
        started_by_user_id=user_id,
        mode=mode.value,
        state=_LISTENING,
        expires_at=now + timedelta(seconds=timeout_s),
        restore_state=restore_state,
    )
    session.add(capture)
    await session.flush()
    await session.refresh(capture)
    # Hand over at the new window's own start, so no event falls between them.
    for window in ended:
        await _retire(session, window, until=_as_aware(capture.started_at) or now)
    return capture, True


async def cancel_capture(session: AsyncSession, *, trigger_id: UUID) -> TriggerCapture | None:
    """Stop listening. Returns the window this call canceled, or ``None`` when none was open.

    Idempotent. A window already past its expiry is recorded as timed out, not
    canceled, because that is what happened to it. A sample-only window still
    holds its trigger on after this; the caller disarms it with
    :func:`disarm_trigger` in the same transaction.

    Takes the trigger's write lock before it writes the window. Every writer
    of a window locks in that order (a start, the disarm, and ``enable``
    handing the window to the owner), so a cancel that races an enable on
    PostgreSQL waits for it instead of deadlocking with it.
    """
    if await lock_trigger(session, trigger_id) is None:
        return None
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


def is_test_or_replay(event: TriggerEvent) -> bool:
    """Whether ``event`` is a test or a replay. Both run as asked, whatever window is open."""
    key = event.dedupe_key or ""
    if key.startswith((f"{TEST_DEDUPE_PREFIX}:", f"{REPLAY_DEDUPE_PREFIX}:")):
        return True
    return event.replay_of_event_id is not None


def is_real_delivery(event: TriggerEvent) -> bool:
    """Whether ``event`` came from the provider, rather than a test, a replay, or a wakeup hint."""
    if is_test_or_replay(event):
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


async def fill_window(
    session: AsyncSession,
    window: TriggerCapture,
    *,
    trigger: Trigger,
    event: TriggerEvent,
    mode: TriggerCaptureMode = TriggerCaptureMode.OBSERVE,
) -> bool:
    """Make ``event`` the sample of ``window``, read from :func:`open_capture`. Returns whether it did.

    The dispatcher reads the window first and calls this only when one is
    open, so an event on a trigger nobody listens to costs one read. ``window``
    may have ended since it was read; the guarded write then changes nothing.

    ``mode`` is the kind of window the caller fills: the dispatcher fills an
    ``observe`` window with an event that ran, and a ``sample_only`` window
    with an event it kept without running.
    """
    # A window watches a trigger that is on. A trigger that left ``active``
    # mid-window ends it through the maintenance pass instead.
    if window.mode != mode.value or trigger.state != TriggerState.ACTIVE.value:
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


@dataclass(frozen=True)
class DispatchWindows:
    """The capture windows the dispatcher weighs for one event.

    ``listening`` is the trigger's open window, of either mode. ``sample`` is
    the sample-only window the event falls under: one that still holds the
    trigger on, or an ended one the event arrived during. An event under a
    sample-only window never runs.
    """

    listening: TriggerCapture | None = None
    sample: TriggerCapture | None = None

    def sampling(self, trigger: Trigger) -> bool:
        """Whether the event may still become the sample: its window listens and still holds the trigger on."""
        return self.sample is not None and self.sample.state == _LISTENING and _held_on_by_window(trigger)


#: No window open and none holding the trigger on: the common case.
NO_WINDOWS = DispatchWindows()


def _holds_trigger(window: TriggerCapture) -> bool:
    """Whether ``window`` is sample-only and still holds its trigger on, open or ended."""
    return window.mode == _SAMPLE_ONLY and window.restore_state is not None and window.disarmed_at is None


def holds_for_sample(row: Trigger, newest: TriggerCapture | None) -> bool:
    """Whether ``row`` is on only because its ``newest`` capture armed it for a sample.

    ``newest`` is the trigger's newest capture, as :func:`latest_captures` gives
    it. A sample-only window holds the trigger on from its start until the
    trigger is disarmed, which can be shortly after the window itself ends.
    """
    return newest is not None and row.state == TriggerState.ACTIVE.value and _holds_trigger(newest)


async def dispatch_windows(session: AsyncSession, *, trigger_id: UUID, created_at: datetime | None) -> DispatchWindows:
    """The windows that decide how the dispatcher treats an event created at ``created_at``.

    One indexed read. Disarmed windows are matched by the time the event was
    created, so an event still queued when its window ended is kept as a sample,
    not run once the trigger is back in its earlier state.
    """
    created = _as_aware(created_at) or _now()
    under_sample = and_(
        TriggerCapture.mode == _SAMPLE_ONLY,
        col(TriggerCapture.restore_state).is_not(None),
        or_(col(TriggerCapture.disarmed_at).is_(None), col(TriggerCapture.disarmed_at) > created),
    )
    windows = (
        await session.exec(
            select(TriggerCapture).where(
                TriggerCapture.trigger_id == trigger_id,
                or_(TriggerCapture.state == _LISTENING, under_sample),
            )
        )
    ).all()
    if not windows:
        return NO_WINDOWS
    listening = next((window for window in windows if window.state == _LISTENING), None)
    holding = [window for window in windows if _holds_trigger(window)]
    if listening is not None and _holds_trigger(listening):
        sample: TriggerCapture | None = listening
    elif holding:
        sample = max(holding, key=lambda window: _as_aware(window.started_at) or created)
    else:
        sample = next(
            (
                window
                for window in windows
                if window.mode == _SAMPLE_ONLY
                and window.restore_state is not None
                and (_as_aware(window.started_at) or created) <= created
            ),
            None,
        )
    return DispatchWindows(listening=listening, sample=sample)


async def _ended_holding_windows(session: AsyncSession, trigger_id: UUID) -> list[TriggerCapture]:
    """The trigger's ended sample-only windows that still hold it on, newest first."""
    statement = (
        select(TriggerCapture)
        .where(
            TriggerCapture.trigger_id == trigger_id,
            TriggerCapture.state != _LISTENING,
            TriggerCapture.mode == _SAMPLE_ONLY,
            col(TriggerCapture.restore_state).is_not(None),
            col(TriggerCapture.disarmed_at).is_(None),
        )
        .order_by(col(TriggerCapture.started_at).desc())
    )
    return list((await session.exec(statement)).all())


async def _retire(session: AsyncSession, window: TriggerCapture, *, until: datetime) -> None:
    """Stop ``window`` holding its trigger on at ``until``, and skip what is still queued from it.

    A real delivery created in the window that never reached the dispatcher is
    recorded as skipped, as the dispatcher would have, so a trigger back in
    ``pending`` (which the dispatcher does not claim from) keeps no stale queue.
    """
    started_after = select(TriggerCapture.started_at).where(col(TriggerCapture.id) == window.id).scalar_subquery()
    await session.exec(
        update(TriggerEvent)
        .where(
            col(TriggerEvent.trigger_id) == window.trigger_id,
            col(TriggerEvent.state) == TriggerEventState.PENDING.value,
            # Compared in the database so both sides share its clock and precision.
            col(TriggerEvent.created_at) >= started_after,
            col(TriggerEvent.created_at) < until,
            not_(col(TriggerEvent.dedupe_key).startswith(f"{TEST_DEDUPE_PREFIX}:")),
            not_(col(TriggerEvent.dedupe_key).startswith(f"{REPLAY_DEDUPE_PREFIX}:")),
            col(TriggerEvent.replay_of_event_id).is_(None),
        )
        .values(state=TriggerEventState.SKIPPED.value, error=SAMPLE_ONLY_EVENT_ERROR, updated_at=_now())
        .execution_options(synchronize_session=False)
    )
    await session.exec(
        update(TriggerCapture)
        .where(col(TriggerCapture.id) == window.id, col(TriggerCapture.disarmed_at).is_(None))
        .values(disarmed_at=until)
        .execution_options(synchronize_session=False)
    )
    await session.refresh(window)


async def _restore(
    session: AsyncSession, row: Trigger, window: TriggerCapture, *, now: datetime, keep_error: bool = False
) -> None:
    """Put ``row`` back in the state ``window`` armed it from.

    Retires its provider subscriptions through ``revoke_for_trigger``, the path
    ``/disable`` takes, so provider cleanup runs in the next cleanup pass.
    With ``keep_error``, the trigger keeps the error that stopped it, as a
    pending or paused trigger keeps a configuration error a save gives it.
    """
    from langflow.services.triggers.subscriptions import revoke_for_trigger

    await revoke_for_trigger(session, trigger_id=row.id)
    row.state = window.restore_state or TriggerState.PAUSED.value
    if not keep_error:
        row.last_error = None
    row.updated_at = now
    session.add(row)
    await session.flush()


async def _lock_window(session: AsyncSession, capture_id: UUID) -> tuple[Trigger | None, TriggerCapture | None]:
    """Take the window's trigger write lock, as ``/disable`` does, then read the window again under it."""
    peek = await session.get(TriggerCapture, capture_id)
    if peek is None:
        return None, None
    row = await lock_trigger(session, peek.trigger_id)
    return row, await session.get(TriggerCapture, capture_id, populate_existing=True)


async def disarm_capture(session: AsyncSession, *, capture_id: UUID) -> bool:
    """Return the trigger an ended sample-only window armed to the state it had before.

    A trigger the window still holds on is restored, and so is one the system
    stopped while the window held it (``error``, ``needs_reconnect``), which
    keeps its error as the reason. One its owner or an operator paused keeps
    its state. Either way the window is marked disarmed and what is still
    queued from it is skipped. Returns whether this call restored the
    trigger's state.

    The trigger's write lock serializes this with a concurrent enable, which
    would hand the window over to the owner instead.
    """
    row, window = await _lock_window(session, capture_id)
    if row is None or window is None or not _holds_trigger(window) or window.state == _LISTENING:
        return False
    now = _now()
    restored = _disarm_restores(row)
    if restored:
        await _restore(session, row, window, now=now, keep_error=row.state in _STOPPED_STATES)
    await _retire(session, window, until=now)
    return restored


async def disarm_trigger(session: AsyncSession, *, trigger_id: UUID) -> bool:
    """Disarm every ended sample-only window that still holds ``trigger_id`` on. Returns whether one restored it."""
    restored = False
    for window in await _ended_holding_windows(session, trigger_id):
        restored = await disarm_capture(session, capture_id=window.id) or restored
    return restored


async def release_sample_hold(session: AsyncSession, *, row: Trigger) -> bool:
    """Take out a trigger that is armed only for a sample, the way an operator's pause asks. Returns whether it did.

    An operator's bulk pause takes out what owners turned on, and their bulk
    resume re-arms exactly what that pause marked. A trigger a builder armed
    only to listen for a sample was never turned on by its owner, so instead
    of an administrator's pause, its window ends (``failed``, with the reason
    ``paused_by_admin``) and the trigger goes back to the state the owner left
    it in, unmarked. A later bulk resume then leaves it alone.

    The caller holds ``row``'s write lock, so this writes in the trigger, then
    window order. Returns ``False``, changing nothing, for a trigger its owner
    turned on.
    """
    current = await open_capture(session, row.id)
    holding_open = current is not None and _holds_trigger(current)
    if not _disarm_restores(row) or not (holding_open or await _ended_holding_windows(session, row.id)):
        return False
    if current is not None and holding_open:
        await _finish(
            session,
            current,
            state=TriggerCaptureState.FAILED,
            end_reason=TriggerReason.PAUSED_BY_ADMIN.value,
            ended_at=_now(),
        )
    return await disarm_trigger(session, trigger_id=row.id)


async def abandon_capture(session: AsyncSession, *, capture_id: UUID) -> None:
    """End a sample-only window whose trigger could not finish arming, and put the trigger back.

    A push source subscribes after the window commits. When that fails, the
    initializer records why on the trigger (``error``, ``needs_reconnect``, or
    ``pending`` with an error), but the owner never turned the trigger on, so
    it returns to the state it had before. The window ends ``failed`` with the
    reason the failed subscription gave.
    """
    row, window = await _lock_window(session, capture_id)
    if row is None or window is None or not _holds_trigger(window):
        return
    now = _now()
    await _finish(session, window, state=TriggerCaptureState.FAILED, end_reason=_end_reason_of(row), ended_at=now)
    await _restore(session, row, window, now=now)
    await _retire(session, window, until=now)


async def disarm_ended_captures(*, limit: int = 100) -> int:
    """Disarm every ended sample-only window that still holds its trigger on. Returns how many it restored.

    One transaction per window, so a failure on one trigger never holds another
    on. Runs in the dispatcher's source-maintenance pass, after
    :func:`end_stale_captures` and before the provider cleanup pass.
    """
    async with session_scope() as session:
        pending = (
            await session.exec(
                select(TriggerCapture.id)
                .where(
                    TriggerCapture.state != _LISTENING,
                    TriggerCapture.mode == _SAMPLE_ONLY,
                    col(TriggerCapture.restore_state).is_not(None),
                    col(TriggerCapture.disarmed_at).is_(None),
                )
                .order_by(col(TriggerCapture.ended_at))
                .limit(limit)
            )
        ).all()
    restored = 0
    for capture_id in pending:
        try:
            async with session_scope() as session:
                restored += await disarm_capture(session, capture_id=capture_id)
        except Exception as exc:  # noqa: BLE001 - one trigger must not hold the others on
            await logger.awarning("Could not disarm trigger capture %s: %s", capture_id, type(exc).__name__)
    if restored:
        await logger.adebug("Returned %s trigger(s) to their state from before listening for a sample", restored)
    return restored


async def promote_to_observe(session: AsyncSession, *, trigger_id: UUID) -> None:
    """Hand a trigger a sample-only window armed over to its owner, who is turning it on.

    Called by ``TriggerService.enable`` under the trigger's write lock. An open
    window becomes an ``observe`` window, so the builder keeps listening and
    later events run. An ended window that still holds the trigger on stops
    holding it: what is still queued from it is skipped, as the dispatcher
    would have, and it no longer decides anything for later events, which run.
    """
    await session.exec(
        update(TriggerCapture)
        .where(
            col(TriggerCapture.trigger_id) == trigger_id,
            col(TriggerCapture.state) == _LISTENING,
            col(TriggerCapture.mode) == _SAMPLE_ONLY,
        )
        .values(mode=_OBSERVE, restore_state=None)
        .execution_options(synchronize_session=False)
    )
    ended = await _ended_holding_windows(session, trigger_id)
    for window in ended:
        await _retire(session, window, until=_now())
    if ended:
        await session.exec(
            update(TriggerCapture)
            .where(col(TriggerCapture.id).in_([window.id for window in ended]))
            .values(restore_state=None)
            .execution_options(synchronize_session=False)
        )


async def end_stale_captures(*, limit: int = 100) -> int:
    """Record the windows that can no longer capture anything. Returns how many it ended.

    Two cases, each a guarded transition:

    * past ``expires_at``: ``timed_out``;
    * a window whose trigger stopped serving it: ``failed``, with the trigger's
      state reason as ``end_reason``. An ``observe`` window needs its trigger
      ``active``. A ``sample_only`` window also accepts ``pending`` with no
      error, which a push source passes through while it subscribes.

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
                    Trigger.state != TriggerState.ACTIVE.value,
                    or_(
                        TriggerCapture.mode != _SAMPLE_ONLY,
                        Trigger.state != TriggerState.PENDING.value,
                        func.coalesce(Trigger.last_error, "") != "",
                    ),
                    # An expired window the pass above had no room for times out on the next pass.
                    col(TriggerCapture.expires_at) > now,
                )
                .limit(limit)
            )
        ).all()
        for capture, trigger in stopped:
            if _can_still_capture(capture, trigger):
                continue
            ended += await _finish(
                session,
                capture,
                state=TriggerCaptureState.FAILED,
                end_reason=_end_reason_of(trigger),
                ended_at=now,
            )
    if ended:
        await logger.adebug("Ended %s trigger capture(s) that could no longer capture an event", ended)
    return ended
