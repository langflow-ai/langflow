"""The leased dispatcher: claim ledger rows, run one job each, account for them.

Guarantees, and where each one lives:

* **exactly one run per event across replicas** — every claim is a single
  conditional UPDATE guarded on ``state='pending'`` plus the row's own identity,
  so only one dispatcher sees ``rowcount == 1``. On Postgres the candidate scan
  additionally uses ``FOR UPDATE SKIP LOCKED`` so replicas do not queue behind
  each other; on SQLite the file-level write lock serializes the same statements
  across the several worker processes a single container runs.
* **no event dropped when a dispatcher dies** — a claimed row carries a lease.
  Once the lease expires, :func:`sweep_expired_claims` returns it to ``pending``
  with ``attempt`` incremented, or dead-letters it at the attempt limit.
* **no event doubled when a dispatcher dies after submitting** — a stable job
  primary key prevents duplicate inserts, and recovery attaches a committed job
  before consuming another attempt. The background service owns job liveness.
* **per-trigger concurrency** — claims are refused while a trigger already has
  ``concurrency_limit`` rows in flight.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_URL, uuid5

from lfx.integrations.errors import (
    AuthExpiredError,
    ConnectionNotAuthorizedError,
    ConnectionUnresolvedError,
    IntegrationPolicyBlockedError,
    ProviderUnavailableError,
)
from lfx.log.logger import logger
from sqlmodel import and_, col, func, or_, select, update

from langflow.api.utils.migration_pause import async_writing, writes_paused
from langflow.services.database.models.trigger.model import Trigger, TriggerEvent, TriggerSubscription
from langflow.services.database.models.trigger.schemas import (
    IN_FLIGHT_EVENT_STATES,
    TriggerCaptureMode,
    TriggerEventState,
    TriggerState,
)
from langflow.services.deps import get_settings_service, session_scope
from langflow.services.triggers import leases
from langflow.services.triggers.binding import resolve_binding
from langflow.services.triggers.connection_recovery import record_connection_failure
from langflow.services.triggers.constants import (
    CONNECTION_NOT_AUTHORIZED_ERROR,
    DISPATCHER_LEASE_NAME,
    FAMILY_TRIGGER_LISTENER,
    PINNED_TRIGGER_CANVAS,
    SAMPLE_ONLY_EVENT_ERROR,
    TRIGGER_EVENT_FIELD,
)
from langflow.services.triggers.correlation import derive_session_id
from langflow.services.triggers.error_codes import CodedTriggerError, TriggerErrorCode
from langflow.services.triggers.errors import BindingUnsupportedError
from langflow.services.triggers.ledger import purge_events
from langflow.services.triggers.principal import connection_preflight, family_for, provider_availability_denial
from langflow.services.triggers.providers.registry import collecting_kinds, push_mechanisms, source_kinds
from langflow.services.triggers.source_delivery import SOURCE_HINT_FIELD

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.services.database.models.trigger.model import TriggerCapture
    from langflow.services.triggers.capture import DispatchWindows

#: Trigger states whose events are executed. A paused, expired, or dead trigger
#: is one the owner (or the system) took out of service, so its queued events are
#: retired rather than run later at a surprising moment.
_DISPATCHABLE_TRIGGER_STATES = frozenset(
    {
        TriggerState.ACTIVE.value,
        TriggerState.PENDING.value,
        TriggerState.ERROR.value,
        TriggerState.NEEDS_RECONNECT.value,
    }
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _backoff_seconds(attempt: int) -> float:
    """Exponential backoff, capped. ``attempt`` is the count already spent."""
    settings = get_settings_service().settings
    delay = settings.trigger_retry_backoff_base_s * (2 ** max(attempt - 1, 0))
    return min(delay, settings.trigger_retry_backoff_cap_s)


# --------------------------------------------------------------------------- #
# Claiming
# --------------------------------------------------------------------------- #


async def _due_trigger_ids(session: AsyncSession, *, limit: int, source_hints: bool | None = None) -> list[UUID]:
    """Triggers with at least one due pending event, longest-waiting first.

    The scan is per *trigger*, not per event, because the per-trigger
    concurrency cap is applied afterwards. A flat oldest-first event scan lets
    one busy trigger at its cap fill the whole candidate window: every candidate
    belongs to it, at most ``concurrency_limit`` of them are claimable, and a
    second trigger's single event never enters the window at all until the
    backlog drains. Choosing the triggers first and then taking each one's
    headroom is what makes the cap a cap rather than a queue head.
    """
    in_flight = (
        select(TriggerEvent.trigger_id, func.count().label("count"))
        .where(col(TriggerEvent.state).in_(sorted(IN_FLIGHT_EVENT_STATES)))
        .group_by(col(TriggerEvent.trigger_id))
        .subquery()
    )
    statement = (
        select(TriggerEvent.trigger_id)
        .join(Trigger, Trigger.id == TriggerEvent.trigger_id)
        .outerjoin(in_flight, in_flight.c.trigger_id == Trigger.id)
        .where(
            TriggerEvent.state == TriggerEventState.PENDING.value,
            col(TriggerEvent.available_at) <= _now(),
            func.coalesce(in_flight.c.count, 0) < Trigger.concurrency_limit,
        )
        .group_by(col(TriggerEvent.trigger_id))
        .order_by(func.min(col(TriggerEvent.available_at)))
        .limit(limit)
    )
    # Pending source activations may receive hints, but cannot execute until
    # baseline collection and watch creation have both committed.
    statement = statement.where(
        ~col(Trigger.kind).in_(source_kinds())
        | ~col(Trigger.state).in_(
            [TriggerState.PENDING.value, TriggerState.ERROR.value, TriggerState.NEEDS_RECONNECT.value]
        )
    )
    if source_hints is not None:
        statement = statement.where(
            func.coalesce(TriggerEvent.payload[SOURCE_HINT_FIELD].as_boolean(), False) == source_hints
        )
    return list((await session.exec(statement)).all())


async def _candidate_ids(
    session: AsyncSession, *, trigger_id: UUID, limit: int, source_hints: bool | None = None
) -> list[UUID]:
    """One trigger's due pending rows, oldest first, at most ``limit`` of them.

    On Postgres the scan takes row locks with ``SKIP LOCKED`` so concurrent
    dispatchers walk disjoint candidate sets instead of colliding on the same
    head-of-queue rows. SQLite has no such clause; correctness there comes from
    the guarded UPDATE below, which is what actually decides the winner on both
    engines.
    """
    statement = (
        select(TriggerEvent.id)
        .where(
            TriggerEvent.trigger_id == trigger_id,
            TriggerEvent.state == TriggerEventState.PENDING.value,
            col(TriggerEvent.available_at) <= _now(),
        )
        .order_by(col(TriggerEvent.available_at), col(TriggerEvent.created_at))
        .limit(limit)
    )
    if source_hints is not None:
        statement = statement.where(
            func.coalesce(TriggerEvent.payload[SOURCE_HINT_FIELD].as_boolean(), False) == source_hints
        )
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        statement = statement.with_for_update(skip_locked=True)
    return list((await session.exec(statement)).all())


async def _lock_trigger(session: AsyncSession, trigger_id: UUID) -> Trigger | None:
    """Serialize the capacity check with claims made by other replicas."""
    statement = select(Trigger).where(Trigger.id == trigger_id)
    if session.get_bind().dialect.name == "postgresql":
        statement = statement.with_for_update(skip_locked=True)
    else:
        # SQLite has no row locks. Begin a write transaction before counting
        # slots, otherwise a second claimant can use a stale capacity count.
        await session.exec(update(Trigger).where(Trigger.id == trigger_id).values(updated_at=Trigger.updated_at))
    return (await session.exec(statement.execution_options(populate_existing=True))).first()


async def _claim_one(session: AsyncSession, *, event_id: UUID, owner: str, lease_ttl_s: float) -> bool:
    """Conditional UPDATE that decides the single winner for one row."""
    statement = (
        update(TriggerEvent)
        .where(TriggerEvent.id == event_id, TriggerEvent.state == TriggerEventState.PENDING.value)
        .values(
            state=TriggerEventState.CLAIMED.value,
            lease_owner=owner,
            lease_expires_at=_now() + timedelta(seconds=lease_ttl_s),
        )
    )
    result = await session.exec(statement)  # type: ignore[call-overload]
    await session.flush()
    return bool(result.rowcount == 1)


async def claim_batch(
    session: AsyncSession, *, owner: str, limit: int, lease_ttl_s: float, source_hints: bool | None = None
) -> list[TriggerEvent]:
    """Claim up to ``limit`` due events for ``owner``, respecting concurrency caps.

    Triggers are visited round-robin (longest-waiting first) and each one may
    contribute only its remaining headroom, so a trigger at its cap costs the
    batch nothing and never crowds another trigger out of the window.
    """
    trigger_ids = await _due_trigger_ids(session, limit=limit, source_hints=source_hints)
    if not trigger_ids:
        return []
    claimed: list[TriggerEvent] = []
    for trigger_id in trigger_ids:
        remaining = limit - len(claimed)
        if remaining <= 0:
            break
        trigger = await _lock_trigger(session, trigger_id)
        if trigger is None:  # pragma: no cover - FK cascade makes this unreachable
            continue
        if trigger.kind in source_kinds() and trigger.state in {
            TriggerState.PENDING.value,
            TriggerState.ERROR.value,
            TriggerState.NEEDS_RECONNECT.value,
        }:
            continue
        in_flight = (
            await session.exec(
                select(func.count())
                .select_from(TriggerEvent)
                .where(
                    TriggerEvent.trigger_id == trigger_id,
                    col(TriggerEvent.state).in_(sorted(IN_FLIGHT_EVENT_STATES)),
                )
            )
        ).one()
        headroom = min(trigger.concurrency_limit - in_flight, remaining)
        if headroom <= 0:
            continue
        for event_id in await _candidate_ids(session, trigger_id=trigger_id, limit=headroom, source_hints=source_hints):
            event = await session.get(TriggerEvent, event_id)
            if event is None or event.state != TriggerEventState.PENDING.value:
                continue
            if not await _claim_one(session, event_id=event_id, owner=owner, lease_ttl_s=lease_ttl_s):
                continue
            await session.refresh(event)
            claimed.append(event)
    return claimed


# --------------------------------------------------------------------------- #
# Accounting
# --------------------------------------------------------------------------- #


async def _terminalize(
    session: AsyncSession,
    *,
    event: TriggerEvent,
    state: TriggerEventState,
    error: str | None = None,
) -> None:
    event.state = state.value
    event.error = error
    event.lease_owner = None
    event.lease_expires_at = None
    event.updated_at = _now()
    session.add(event)
    await session.flush()


async def _schedule_retry(
    session: AsyncSession, *, event: TriggerEvent, max_attempts: int, error: str, retry_after: float | None = None
) -> None:
    """Return a failed attempt to the queue, or dead-letter it at the limit."""
    attempt = event.attempt + 1
    if attempt >= max_attempts:
        event.attempt = attempt
        await _terminalize(session, event=event, state=TriggerEventState.DEAD, error=error)
        await logger.awarning("Trigger event %s dead-lettered after %s attempts", event.id, attempt)
        return
    event.attempt = attempt
    event.state = TriggerEventState.PENDING.value
    event.error = error
    event.lease_owner = None
    event.lease_expires_at = None
    event.available_at = _now() + timedelta(seconds=max(_backoff_seconds(attempt), retry_after or 0))
    event.updated_at = _now()
    session.add(event)
    await session.flush()


async def sweep_expired_claims(session: AsyncSession, *, limit: int = 100) -> int:
    """Reclaim rows whose holder died mid-claim. Returns the number reclaimed.

    Only ``claimed`` rows are swept. A ``dispatched`` row has a job, and the
    background execution service's own orphan sweep owns that job's liveness;
    re-dispatching it here is exactly the doubling this ledger exists to prevent.
    """
    statement = (
        select(TriggerEvent)
        .where(
            TriggerEvent.state == TriggerEventState.CLAIMED.value,
            col(TriggerEvent.lease_expires_at) < _now(),
        )
        .limit(limit)
    )
    reclaimed = 0
    for event in (await session.exec(statement)).all():
        trigger = await session.get(Trigger, event.trigger_id)
        max_attempts = trigger.max_attempts if trigger is not None else 1
        # Guarded on the exact lease we read, so two sweepers cannot both bump
        # the attempt counter for one row.
        guard = (
            update(TriggerEvent)
            .where(
                TriggerEvent.id == event.id,
                TriggerEvent.state == TriggerEventState.CLAIMED.value,
                TriggerEvent.lease_expires_at == event.lease_expires_at,
            )
            .values(state=TriggerEventState.PENDING.value, lease_owner=None, lease_expires_at=None)
        )
        result = await session.exec(guard)  # type: ignore[call-overload]
        await session.flush()
        if result.rowcount != 1:
            continue
        await session.refresh(event)
        if trigger is not None and await _recover_submitted_job(session, trigger=trigger, event=event):
            reclaimed += 1
            continue
        await _schedule_retry(session, event=event, max_attempts=max_attempts, error="lease_expired")
        reclaimed += 1
    return reclaimed


async def reconcile_dispatched(session: AsyncSession, *, limit: int = 200) -> int:
    """Close out ledger rows whose job has reached a terminal state.

    Without this a ``dispatched`` row would never become purgeable and an
    operator could not tell a finished trigger run from a stuck one.
    """
    from langflow.services.database.models.jobs.model import Job, JobStatus

    terminal_success = {JobStatus.COMPLETED}
    terminal_failure = {JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.TIMED_OUT}
    statement = (
        select(TriggerEvent, Job)
        .join(Job, Job.job_id == TriggerEvent.job_id)
        .where(TriggerEvent.state == TriggerEventState.DISPATCHED.value, col(TriggerEvent.job_id).is_not(None))
        .where(col(Job.status).in_(terminal_success | terminal_failure))
        .limit(limit)
    )
    closed = 0
    for event, job in (await session.exec(statement)).all():
        if job.status in terminal_success:
            await _terminalize(session, event=event, state=TriggerEventState.COMPLETED)
        else:
            await _terminalize(session, event=event, state=TriggerEventState.FAILED, error=f"job_{job.status.value}")
            await _reconnect_after_rejected_whatsapp_token(session, trigger_id=event.trigger_id)
        closed += 1
    return closed


async def _reconnect_after_rejected_whatsapp_token(session: AsyncSession, *, trigger_id: UUID) -> None:
    """Ask the owner to reconnect when a failed run left the trigger's connection unusable.

    A run records a token Meta rejected on the saved connection. WhatsApp ingress
    then refuses deliveries for that connection, so no later event would reach
    the delivery check that reports an unusable connection on the trigger.
    """
    from langflow.services.database.models.connection.model import Connection
    from langflow.services.triggers.listeners.supervisor import mark_needs_reconnect
    from langflow.services.triggers.locking import lock_trigger
    from langflow.services.triggers.ownership import UNUSABLE_CONNECTION_STATUSES

    trigger = await session.get(Trigger, trigger_id)
    if trigger is None or trigger.provider != "whatsapp":
        return
    # Read the state under the trigger's write lock, so a Pause that lands first is kept.
    trigger = await lock_trigger(session, trigger_id)
    if trigger is None or trigger.state != TriggerState.ACTIVE.value or trigger.connection_id is None:
        return
    connection = await session.get(Connection, trigger.connection_id)
    if connection is None or connection.status not in UNUSABLE_CONNECTION_STATUSES:
        return
    await mark_needs_reconnect(session, trigger_ids=[trigger.id], reason=TriggerErrorCode.CONNECTION_UNUSABLE.value)


# --------------------------------------------------------------------------- #
# Dispatch
# --------------------------------------------------------------------------- #


def _ensure_frame_source() -> None:
    """Install the background runner's build source if no route has yet.

    ``BackgroundExecutionService`` ships with ``frame_source_factory=None`` and
    only the v2 workflow routes install one, lazily, on their first POST. A
    dispatcher started from the API lifespan in a freshly booted process would
    otherwise reach ``None`` inside ``_enqueue`` and every trigger run would die
    on the first tick after a restart.

    Reaching from a service into ``langflow.api.v2.workflow`` is a layering
    inversion, and a deliberate one: the alternative is a second frame source
    that would have to reproduce the build loop, the memory-base hook and the
    telemetry drain the v2 factory already owns, and would drift from it. The
    import is local so the module graph stays acyclic, and the assignment is
    skipped whenever a route has already installed the same callable.
    """
    from langflow.api.v2.workflow import _default_frame_source_factory
    from langflow.services.deps import get_background_execution_service

    service = get_background_execution_service()
    if service._frame_source_factory is None:  # noqa: SLF001
        service._frame_source_factory = _default_frame_source_factory  # noqa: SLF001


def build_event_envelope(trigger: Trigger, event: TriggerEvent) -> dict[str, Any]:
    """What a trigger component sees as its ``Event`` output."""
    return {
        "trigger_id": str(trigger.id),
        "event_id": str(event.id),
        "kind": trigger.kind,
        "provider": trigger.provider,
        "dedupe_key": event.dedupe_key,
        "attempt": event.attempt,
        "payload": event.payload or {},
    }


def build_submit_request(
    *,
    trigger: Trigger,
    event: TriggerEvent,
    binding_data: dict[str, Any] | None,
    family: str = FAMILY_TRIGGER_LISTENER,
) -> dict[str, Any]:
    """The background-run request for one ledger row.

    The execution family is a trusted internal field, stripped before public
    request validation and retained in durable storage so worker replay and
    resume keep the unattended connection policy. Public workflow requests
    cannot supply it.

    The firing event rides ``tweaks``, keyed by the trigger's canvas node id.
    The authenticated override envelope preserves it across worker restarts.

    An API-created trigger with no ``node_id`` names no node to feed, so it
    sends no tweak and a trigger component in that flow reads an empty event.

    Submit retries keep one idempotency key. A committed job owns execution,
    including terminal failures; an explicit replay creates a different event.

    ``data`` carries a pinned version's canvas. It is the same override the v2
    route accepts from a flow writer; here it is server-generated from a version
    of the trigger's own flow. Only pinned triggers send it. An unpinned run builds from the saved flow,
    so copying the canvas onto every event would bloat each job row for nothing.
    """
    tweaks: dict[str, Any] = {}
    if trigger.node_id:
        tweaks[trigger.node_id] = {TRIGGER_EVENT_FIELD: json.dumps(build_event_envelope(trigger, event))}
    request: dict[str, Any] = {
        "flow_id": str(trigger.flow_id),
        "mode": "background",
        "input_value": "",
        "session_id": derive_session_id(trigger, event),
        "tweaks": tweaks,
        "idempotency_key": f"trg:{event.id}",
        "execution_family": family,
    }
    if binding_data is not None:
        request["data"] = binding_data
    return request


async def _record_dispatched(
    session: AsyncSession,
    *,
    trigger: Trigger,
    event: TriggerEvent,
    job_id: UUID,
    session_id: str,
    windows: DispatchWindows | None = None,
) -> None:
    """Account for a submitted run, and make it the sample of an open ``observe`` window.

    ``windows`` is what :func:`dispatch_event` already read for ``event``. A
    caller without it, such as crash recovery, has it read here.
    """
    event.job_id = job_id
    event.session_id = session_id
    event.state = TriggerEventState.DISPATCHED.value
    event.error = None
    event.lease_owner = None
    event.lease_expires_at = None
    event.updated_at = _now()
    trigger.last_fired_at = _now()
    if trigger.last_error in {IntegrationPolicyBlockedError.code, ProviderUnavailableError.code}:
        trigger.last_error = None
    session.add_all([event, trigger])
    await session.flush()
    if windows is None:
        windows = await _capture_windows(session, trigger=trigger, event=event)
    await _fill_open_capture(session, trigger=trigger, event=event, window=windows.listening)


async def _capture_windows(session: AsyncSession, *, trigger: Trigger, event: TriggerEvent) -> DispatchWindows:
    """The capture windows that decide what happens to ``event``: one indexed read, none for a test or replay.

    Like the fence and the dispatch accounting after the submit, the read runs
    without a savepoint, and with no window open it is the only statement
    capture adds to a dispatch. That is the common case, so it skips the
    savepoint's two extra round trips. If the read fails on PostgreSQL, the
    transaction fails as it would for any of those statements, and the event is
    claimed again after its lease runs out.
    """
    from langflow.services.triggers.capture import NO_WINDOWS, dispatch_windows, is_test_or_replay

    if is_test_or_replay(event):
        return NO_WINDOWS
    return await dispatch_windows(session, trigger_id=trigger.id, created_at=event.created_at)


async def _fill_open_capture(
    session: AsyncSession,
    *,
    trigger: Trigger,
    event: TriggerEvent,
    window: TriggerCapture | None,
    mode: TriggerCaptureMode = TriggerCaptureMode.OBSERVE,
) -> None:
    """Record ``event`` as the sample of a builder's open listening ``window``, if it is the first.

    Every dispatched event passes here, including one recovered after a crash,
    so the sample and the run it started commit in one transaction. An event
    kept without running on a sample-only window passes here too. The capture
    is a convenience for the builder: a failed claim is logged and must never
    undo the accounting around it, so the claim's write runs in a savepoint,
    and only when a window is open.
    """
    from langflow.services.triggers.capture import fill_window, is_real_delivery

    if window is None or not is_real_delivery(event):
        return
    try:
        async with session.begin_nested():
            await fill_window(session, window, trigger=trigger, event=event, mode=mode)
    except Exception as exc:  # noqa: BLE001 - the event is already accounted for and must stay so
        await logger.awarning(
            "Trigger %s could not record event %s as a sample: %s", trigger.id, event.id, type(exc).__name__
        )


async def _keep_as_sample(
    session: AsyncSession, *, trigger: Trigger, event: TriggerEvent, window: TriggerCapture | None
) -> None:
    """Record ``event`` as skipped, never run, because a builder listened for a sample on a trigger that was not on.

    With ``window`` still listening, the first such event becomes its sample.
    Nothing is submitted and no run quota is reserved.
    """
    await _fence_event(session, event)
    await _terminalize(session, event=event, state=TriggerEventState.SKIPPED, error=SAMPLE_ONLY_EVENT_ERROR)
    await _fill_open_capture(session, trigger=trigger, event=event, window=window, mode=TriggerCaptureMode.SAMPLE_ONLY)


async def _recover_submitted_job(session: AsyncSession, *, trigger: Trigger, event: TriggerEvent) -> bool:
    """Attach a job committed before submit or ledger accounting was interrupted."""
    from langflow.services.database.models.jobs.model import Job, JobType

    job = (
        await session.exec(
            select(Job)
            .where(
                Job.flow_id == trigger.flow_id,
                Job.type == JobType.WORKFLOW,
                or_(
                    # The server-assigned job id survives a change to the deployment binding.
                    and_(Job.job_id == _event_job_id(event), Job.dedupe_key == f"trg:{event.id}"),
                    # Older dispatchers used random job ids and owner-scoped attempt keys.
                    and_(Job.user_id == trigger.user_id, Job.dedupe_key == f"trg:{event.id}:{event.attempt}"),
                ),
            )
            .order_by(col(Job.created_timestamp))
            .limit(1)
        )
    ).first()
    if job is None:
        return False
    request = (job.job_metadata or {}).get("request", {})
    await _record_dispatched(
        session,
        trigger=trigger,
        event=event,
        job_id=job.job_id,
        session_id=request.get("session_id") or derive_session_id(trigger, event),
    )
    return True


def _event_job_id(event: TriggerEvent) -> UUID:
    return uuid5(NAMESPACE_URL, f"langflow:trigger-event:{event.id}")


async def _fence_event(session: AsyncSession, event: TriggerEvent) -> None:
    """Acquire the accounting write lock only after external work finishes."""
    from langflow.services.triggers.lease_guard import LeaseLostError

    with session.no_autoflush:
        result = await session.exec(
            update(TriggerEvent)
            .where(
                TriggerEvent.id == event.id,
                TriggerEvent.state == TriggerEventState.CLAIMED.value,
                TriggerEvent.lease_owner == event.lease_owner,
                TriggerEvent.lease_expires_at > _now(),
            )
            .values(updated_at=TriggerEvent.updated_at)
            .execution_options(synchronize_session=False)
        )
    if result.rowcount != 1:
        msg = "Event ownership changed during dispatch."
        raise LeaseLostError(msg)


async def dispatch_event(session: AsyncSession, event: TriggerEvent, *, family: str | None = None) -> None:
    """Turn one claimed ledger row into one background job, or account for why not.

    ``family`` defaults to the trigger's own (:func:`principal.family_for`): a
    Slack Events API or inbound-webhook run is ``trigger_push``, the rest
    ``trigger_listener``.
    """
    from langflow.services.database.models.user.model import User, UserRead
    from langflow.services.deps import get_background_execution_service, get_trigger_service

    trigger = await session.get(Trigger, event.trigger_id)
    if trigger is None:  # pragma: no cover - FK cascade makes this unreachable
        await _terminalize(session, event=event, state=TriggerEventState.FAILED, error="trigger_missing")
        return
    family = family or family_for(trigger)

    if await _recover_submitted_job(session, trigger=trigger, event=event):
        return

    windows = await _capture_windows(session, trigger=trigger, event=event)
    if windows.sample is not None and not windows.sampling(trigger):
        # It arrived while a builder listened on a trigger that was not on, and
        # that window has ended or no longer holds the trigger: keep, never run.
        await _keep_as_sample(session, trigger=trigger, event=event, window=None)
        return

    if trigger.kind in source_kinds() and trigger.state in {
        TriggerState.PENDING.value,
        TriggerState.ERROR.value,
        TriggerState.NEEDS_RECONNECT.value,
    }:
        await _fence_event(session, event)
        event.state = TriggerEventState.PENDING.value
        event.lease_owner = None
        event.lease_expires_at = None
        event.available_at = _now() + timedelta(seconds=30)
        session.add(event)
        return

    if trigger.state not in _DISPATCHABLE_TRIGGER_STATES:
        await _terminalize(session, event=event, state=TriggerEventState.FAILED, error=f"trigger_{trigger.state}")
        return

    owner = await session.get(User, trigger.user_id)
    if owner is None or not owner.is_active:
        await _terminalize(session, event=event, state=TriggerEventState.FAILED, error="owner_inactive")
        return

    if provider_availability_denial(trigger) is not None:
        await _defer_unavailable_provider(session, trigger=trigger, event=event)
        return

    from langflow.services.triggers.policy import (
        TriggerPolicyContext,
        TriggerPolicyError,
        TriggerPolicyPurpose,
        require_trigger_allowed,
        require_trigger_policy,
        stage_policy_denial,
    )

    context = TriggerPolicyContext(
        user_id=trigger.user_id,
        flow_id=trigger.flow_id,
        event_id=event.id,
        kind=trigger.kind,
        purpose=TriggerPolicyPurpose.DISPATCH,
    )

    async def policy_denied(exc: TriggerPolicyError) -> None:
        await _fence_event(session, event)
        trigger.state = TriggerState.PAUSED.value
        trigger.last_error = str(exc)
        session.add(trigger)
        await _terminalize(session, event=event, state=TriggerEventState.FAILED, error="policy_blocked")
        stage_policy_denial(session, row=trigger, purpose=TriggerPolicyPurpose.DISPATCH)

    try:
        await require_trigger_policy(context)
    except TriggerPolicyError as exc:
        await policy_denied(exc)
        return

    if (event.payload or {}).get(SOURCE_HINT_FIELD):
        # A thin Graph/Google notification is a durable wakeup. Expanding it
        # through the owner's connection produces canonical ledger rows; it
        # must never submit a flow with the notification headers as its event.
        from langflow.services.triggers.source_runtime import reconcile_source, source_failure_detail

        try:
            delivery = (event.payload or {}).get("delivery") or {}
            await reconcile_source(
                trigger.id, repair_subscription=delivery.get("lifecycleEvent") == "subscriptionRemoved"
            )
        except Exception as exc:  # noqa: BLE001 - the hint remains retryable
            await _fence_event(session, event)
            trigger.last_error = f"Source reconciliation failed: {source_failure_detail(exc)}"
            trigger.next_fire_at = _now() + timedelta(minutes=1)
            session.add(trigger)
            retry_after = getattr(exc, "retry_after", None)
            await _schedule_retry(
                session,
                event=event,
                max_attempts=trigger.max_attempts,
                error=f"expand_failed:{type(exc).__name__}",
                retry_after=retry_after,
            )
            return
        await _fence_event(session, event)
        await _terminalize(session, event=event, state=TriggerEventState.COMPLETED)
        if trigger.last_error == ProviderUnavailableError.code:
            trigger.last_error = None
            session.add(trigger)
        return

    try:
        binding = await resolve_binding(session, trigger)
    except BindingUnsupportedError as exc:
        # Terminal on purpose: retrying cannot make an undispatchable binding
        # dispatchable, and a retry storm would bury the real message.
        await _terminalize(session, event=event, state=TriggerEventState.FAILED, error=str(exc))
        trigger.last_error = str(exc)
        session.add(trigger)
        await session.flush()
        return

    denial = await connection_preflight(session, trigger, family=family)
    if denial is None:
        from langflow.services.triggers.providers.registry import get_provider

        extension = get_provider(trigger.provider or "")
        if extension is not None and extension.prepare_delivery is not None:
            from langflow.services.triggers.listeners.supervisor import is_local_configuration_failure
            from langflow.services.triggers.source_clients import source_lease

            try:
                lease = await source_lease(session, trigger, family=family)
                accepted = await extension.prepare_delivery(trigger, lease, (event.payload or {}).get("delivery") or {})
                if type(accepted) is not bool:
                    raise TypeError
            except (AuthExpiredError, ConnectionNotAuthorizedError, IntegrationPolicyBlockedError) as exc:
                denial = exc
            except Exception as exc:  # noqa: BLE001 - provider checks must preserve retryable deliveries
                if isinstance(exc, ConnectionUnresolvedError) and not is_local_configuration_failure(exc):
                    denial = exc
                elif isinstance(exc, CodedTriggerError) and exc.code == TriggerErrorCode.CONNECTION_UNUSABLE.value:
                    denial = AuthExpiredError(provider=trigger.provider)
                else:
                    await _fence_event(session, event)
                    await _schedule_retry(
                        session,
                        event=event,
                        max_attempts=trigger.max_attempts,
                        error=f"delivery_check_failed:{type(exc).__name__}",
                        retry_after=getattr(exc, "retry_after", None),
                    )
                    return
            else:
                if not accepted:
                    await _fence_event(session, event)
                    await _terminalize(session, event=event, state=TriggerEventState.COMPLETED)
                    return
    if denial is not None:
        await _fence_event(session, event)
        if isinstance(denial, ProviderUnavailableError):
            await _defer_unavailable_provider(session, trigger=trigger, event=event)
            return
        if isinstance(denial, IntegrationPolicyBlockedError):
            # Policy approval cannot be repaired by reconnecting credentials.
            # Refuse this event but leave the trigger armed so later deliveries
            # resume after the operator unblocks its capability.
            await _terminalize(session, event=event, state=TriggerEventState.FAILED, error=denial.code)
            trigger.last_error = denial.code
            session.add(trigger)
            await session.flush()
            return
        # Fail closed, and say so on the trigger: an unattended run must never
        # fall back to a weaker identity when its connection refuses one.
        error = (
            TriggerErrorCode.CONNECTION_UNUSABLE.value
            if isinstance(denial, AuthExpiredError)
            else CONNECTION_NOT_AUTHORIZED_ERROR
        )
        await _terminalize(session, event=event, state=TriggerEventState.FAILED, error=error)
        trigger.state = TriggerState.NEEDS_RECONNECT.value
        trigger.last_error = error
        trigger.updated_at = datetime.now(timezone.utc)
        record_connection_failure(
            trigger,
            failed_at=trigger.updated_at,
            consent_required=(
                isinstance(denial, ConnectionNotAuthorizedError) and denial.reason == "non-interactive-opt-in-required"
            ),
        )
        session.add(trigger)
        await session.flush()
        await logger.awarning("Trigger %s cannot run unattended. Connection failure %s", trigger.id, error)
        return

    if windows.sample is not None:
        # The trigger is on only for a sample. The event passed the same filters
        # a run would, so it is the event the builder waited for, but it never
        # runs and never reserves a run quota.
        await _keep_as_sample(session, trigger=trigger, event=event, window=windows.sample)
        return

    try:
        # A failed database lookup must leave the outer transaction able to schedule a retry.
        async with session.begin_nested():
            run_user_id = await get_trigger_service().resolve_run_user_id(
                session, flow_id=trigger.flow_id, trigger_owner_id=trigger.user_id
            )
            run_user = await session.get(User, run_user_id) if run_user_id is not None else None
    except Exception as exc:  # noqa: BLE001 - a failed binding lookup can be retried
        await _fence_event(session, event)
        await _schedule_retry(
            session,
            event=event,
            max_attempts=trigger.max_attempts,
            error=f"run_user_lookup_failed:{type(exc).__name__}",
        )
        return
    if run_user is None or not run_user.is_active:
        await _fence_event(session, event)
        await _terminalize(session, event=event, state=TriggerEventState.FAILED, error="run_user_unavailable")
        return

    # Only a canonical delivery that survived provider filtering may reserve a
    # run quota. Reconciliation hints and no-run deliveries never invoke it.
    try:
        await require_trigger_allowed(context)
    except TriggerPolicyError as exc:
        await policy_denied(exc)
        return

    request = build_submit_request(trigger=trigger, event=event, binding_data=binding.data, family=family)
    if run_user.id != trigger.user_id:
        request["expose_graph_state"] = False
        if binding.is_pinned:
            # The job owner may execute this snapshot, including after a restart.
            # Keep its hidden values inside the authenticated overrides envelope.
            request[PINNED_TRIGGER_CANVAS] = request.pop("data")
    session_id = request["session_id"]
    try:
        _ensure_frame_source()
        job_id = await get_background_execution_service().submit(
            flow_id=trigger.flow_id,
            request=request,
            user=UserRead.model_construct(id=run_user.id),
            # A primary-key constraint prevents two expired-lease holders from
            # inserting separate jobs even when their dedupe lookups race.
            job_id=_event_job_id(event),
        )
    except Exception as exc:  # noqa: BLE001 — every submit failure is retryable work, not a crash
        await _fence_event(session, event)
        if await _recover_submitted_job(session, trigger=trigger, event=event):
            return
        await logger.awarning("Trigger %s failed to submit event %s: %s", trigger.id, event.id, type(exc).__name__)
        await _schedule_retry(
            session, event=event, max_attempts=trigger.max_attempts, error=f"submit_failed:{type(exc).__name__}"
        )
        return

    await _fence_event(session, event)
    await _record_dispatched(
        session, trigger=trigger, event=event, job_id=job_id, session_id=session_id, windows=windows
    )


async def _defer_unavailable_provider(session: AsyncSession, *, trigger: Trigger, event: TriggerEvent) -> None:
    """Keep queued work while an operator reloads the provider, without consuming attempts."""
    await _fence_event(session, event)
    event.state = TriggerEventState.PENDING.value
    event.error = ProviderUnavailableError.code
    event.lease_owner = None
    event.lease_expires_at = None
    event.available_at = _now() + timedelta(seconds=30)
    event.updated_at = _now()
    trigger.last_error = ProviderUnavailableError.code
    session.add_all([event, trigger])
    await session.flush()


async def run_once(*, owner: str, source_hints: bool | None = None) -> int:
    """One dispatcher pass: sweep, reconcile, claim, dispatch. Returns rows dispatched."""
    settings = get_settings_service().settings
    async with session_scope() as session:
        await sweep_expired_claims(session)
        await reconcile_dispatched(session)
        claimed = await claim_batch(
            session,
            owner=owner,
            limit=settings.trigger_max_events_per_poll,
            lease_ttl_s=settings.trigger_lease_ttl_s,
            source_hints=source_hints,
        )
    dispatched = 0
    for event in claimed:
        # One transaction per event: a single poisonous row must not roll back
        # the whole batch's accounting.
        async with session_scope() as session:
            fresh = await session.get(TriggerEvent, event.id)
            if fresh is None or fresh.state != TriggerEventState.CLAIMED.value or fresh.lease_owner != owner:
                continue
            await dispatch_event(session, fresh)
            if fresh.state == TriggerEventState.DISPATCHED.value:
                dispatched += 1
    return dispatched


async def reconcile_push_sources(*, limit: int = 5) -> int:
    """Scan due push sources even when the provider sent no notification."""
    from langflow.services.database.models.trigger.schemas import TriggerSubscriptionState
    from langflow.services.triggers.source_runtime import (
        mark_interrupted_activations,
        reconcile_source,
        source_failure_detail,
    )

    await mark_interrupted_activations(limit=limit)
    now = _now()
    async with session_scope() as session:
        due = (
            await session.exec(
                select(Trigger.id)
                .outerjoin(TriggerSubscription, TriggerSubscription.trigger_id == Trigger.id)
                .where(
                    Trigger.state == TriggerState.ACTIVE.value,
                    col(Trigger.kind).in_(collecting_kinds()),
                    (col(TriggerSubscription.state) == TriggerSubscriptionState.ACTIVE.value)
                    | Trigger.config["mechanism_id"].as_string().in_(push_mechanisms()),
                    (col(Trigger.next_fire_at).is_(None)) | (Trigger.next_fire_at <= now),
                )
                .group_by(Trigger.id, Trigger.next_fire_at)
                .order_by(col(Trigger.next_fire_at))
                .limit(limit)
            )
        ).all()
    completed = 0
    for trigger_id in due:
        try:
            await reconcile_source(trigger_id, repair_subscription=True)
            async with session_scope() as session:
                trigger = await session.get(Trigger, trigger_id)
                if trigger is None or trigger.state != TriggerState.ACTIVE.value:
                    continue
                completed += 1
        except Exception as exc:  # noqa: BLE001 - one source must not stall the others
            async with session_scope() as session:
                trigger = await session.get(Trigger, trigger_id)
                if trigger is not None:
                    trigger.next_fire_at = _now() + timedelta(minutes=1)
                    trigger.last_error = f"Source reconciliation failed: {source_failure_detail(exc)}"
                    session.add(trigger)
            await logger.awarning("Push source %s reconciliation failed: %s", trigger_id, type(exc).__name__)
    return completed


class TriggerDispatcher:
    """The lifespan-owned loop that holds the dispatcher lease and drains the ledger.

    Every API replica may start one. The lease decides which of them is doing the
    work at any moment, and a replica that loses it keeps polling so a failover
    costs one TTL, not an operator page.
    """

    def __init__(self, *, owner: str | None = None) -> None:
        self.owner = owner or leases.new_owner_token("dispatcher")
        self._task: asyncio.Task | None = None
        self._source_task: asyncio.Task | None = None
        self._source_owner = f"{self.owner}:sources"
        self._stopping = asyncio.Event()
        self._last_purge_at: datetime | None = None
        self._last_renewal_at: datetime | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if self.running:
            return
        self._stopping = asyncio.Event()
        self._task = asyncio.create_task(self._loop())
        self._source_task = asyncio.create_task(self._source_loop())

    async def stop(self) -> None:
        self._stopping.set()
        tasks = [task for task in (self._task, self._source_task) if task is not None]
        self._task = self._source_task = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Hand the lease back so another replica takes over immediately rather
        # than waiting out the TTL on a clean shutdown.
        with contextlib.suppress(Exception):
            async with session_scope() as session:
                await leases.release(session, name=DISPATCHER_LEASE_NAME, owner=self.owner)
                await leases.release(session, name="trigger-source-maintenance", owner=self._source_owner)

    async def _loop(self) -> None:
        settings = get_settings_service().settings
        while not self._stopping.is_set():
            try:
                # A pass holds a place, so a pause waits for one that is under way.
                async with async_writing(name="trigger_dispatcher") as let_in:
                    dispatched = await self.tick() if let_in else 0
                if dispatched >= settings.trigger_max_events_per_poll:
                    # Continue draining full batches without adding a fixed
                    # sleep to every batch in a burst. Yield to other tasks.
                    await asyncio.sleep(0)
                    continue
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — the loop must outlive one bad pass
                await logger.aerror("Trigger dispatcher pass failed: %s", type(exc).__name__)
            with contextlib.suppress(TimeoutError, asyncio.TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), timeout=settings.trigger_dispatcher_poll_interval_s)

    async def tick(self) -> int:
        """Produce due ticks, then drain the ledger. Returns rows dispatched.

        The schedule tick producer holds its OWN lease, so a replica may be
        producing ticks while another drains them — two independent singletons,
        not one bottleneck.
        """
        from langflow.services.triggers.scheduler import run_scheduler_pass

        # A paused instance produces and dispatches nothing. Triggers are not paused one by one, which
        # would fail their queued events: a due schedule catches up afterwards by its catchup_policy.
        if await writes_paused():
            return 0
        await run_scheduler_pass(owner=self.owner)
        settings = get_settings_service().settings
        async with session_scope() as session:
            held = await leases.acquire(
                session,
                name=DISPATCHER_LEASE_NAME,
                owner=self.owner,
                ttl_s=settings.trigger_lease_ttl_s,
            )
        if not held:
            return 0

        async def drain():
            dispatched = await run_once(owner=self.owner, source_hints=False)
            await self._maybe_purge()
            return dispatched

        return await self._guarded_pass(drain(), name=DISPATCHER_LEASE_NAME, owner=self.owner)

    async def _guarded_pass(self, work, *, name: str, owner: str) -> int:
        from langflow.services.triggers.lease_guard import LeaseLostError, run_guarded

        async def heartbeat(session, *, now, ttl_s):
            await session.exec(
                update(TriggerEvent)
                .where(
                    TriggerEvent.state == TriggerEventState.CLAIMED.value,
                    TriggerEvent.lease_owner == owner,
                    TriggerEvent.lease_expires_at > now,
                )
                .values(lease_expires_at=now + timedelta(seconds=ttl_s))
            )

        try:
            return await run_guarded(
                work,
                name=name,
                owner=owner,
                ttl_s=get_settings_service().settings.trigger_lease_ttl_s,
                heartbeat=heartbeat,
            )
        except LeaseLostError:
            await logger.awarning("Trigger worker %s stopped after losing its lease", name)
            return 0

    async def source_tick(self) -> int:
        """Run source hints and maintenance independently of ordinary job submission."""
        from langflow.services.triggers.source_cleanup import run_cleanup_pass
        from langflow.services.triggers.subscriptions import run_renewal_pass

        if await writes_paused():
            return 0
        name = "trigger-source-maintenance"
        async with session_scope() as session:
            if not await leases.acquire(
                session, name=name, owner=self._source_owner, ttl_s=get_settings_service().settings.trigger_lease_ttl_s
            ):
                return 0

        async def maintain():
            # First and cheap, so a slow source scan never delays a capture's end.
            await self._end_stale_captures()
            await self._maybe_renew_subscriptions(run_renewal_pass)
            await run_once(owner=self._source_owner, source_hints=True)
            scanned = await reconcile_push_sources()
            await run_cleanup_pass()
            return scanned

        return await self._guarded_pass(maintain(), name=name, owner=self._source_owner)

    async def _source_loop(self) -> None:
        while not self._stopping.is_set():
            try:
                async with async_writing(name="trigger_sources") as let_in:
                    if let_in:
                        await self.source_tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - retry independently of dispatch
                await logger.aerror("Trigger source maintenance failed: %s", type(exc).__name__)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    self._stopping.wait(), timeout=get_settings_service().settings.trigger_dispatcher_poll_interval_s
                )

    async def _end_stale_captures(self) -> None:
        """End the listening windows that can no longer capture, then disarm what ended sample windows held on.

        Disarming enqueues provider cleanup, which the cleanup pass at the end
        of the same maintenance tick carries out.
        """
        from langflow.services.triggers.capture import disarm_ended_captures, end_stale_captures

        try:
            await end_stale_captures()
        except Exception as exc:  # noqa: BLE001 - a capture must not stall source maintenance
            await logger.aerror("Ending stale trigger captures failed: %s", type(exc).__name__)
        try:
            await disarm_ended_captures()
        except Exception as exc:  # noqa: BLE001 - a capture must not stall source maintenance
            await logger.aerror("Disarming ended trigger captures failed: %s", type(exc).__name__)

    async def _maybe_renew_subscriptions(self, run_renewal_pass: Callable[..., Awaitable[int]]) -> None:
        """Keep provider subscriptions alive, on their own slower cadence.

        Renewal is leased separately from dispatch (a third independent
        singleton, like the schedule tick) and runs far less often than the
        dispatcher polls: every wave-1 provider measures subscription lifetimes
        in days, so scanning for due rows every few minutes is already an order
        of magnitude more attentive than it needs to be.
        """
        settings = get_settings_service().settings
        now = _now()
        if (
            self._last_renewal_at is not None
            and (now - self._last_renewal_at).total_seconds() < settings.trigger_subscription_renew_interval_s
        ):
            return
        self._last_renewal_at = now
        try:
            renewed = await run_renewal_pass(owner=self._source_owner)
        except Exception as exc:  # noqa: BLE001 - renewal must not end the dispatch loop
            await logger.aerror("Trigger subscription renewal failed: %s", type(exc).__name__)
            return
        if renewed:
            await logger.adebug("Renewed %s provider subscription(s)", renewed)

    async def _maybe_purge(self) -> None:
        settings = get_settings_service().settings
        now = _now()
        if (
            self._last_purge_at is not None
            and (now - self._last_purge_at).total_seconds() < settings.trigger_purge_interval_s
        ):
            return
        self._last_purge_at = now
        async with session_scope() as session:
            removed = await purge_events(session, retention_days=settings.trigger_event_retention_days)
        if removed:
            await logger.adebug("Purged %s terminal trigger events", removed)


def start_dispatcher_if_enabled() -> TriggerDispatcher | None:
    """Start the lifespan-owned dispatcher, or return None when it is disabled.

    The API lifespan calls this once per worker. It is a function rather than
    four lines inline so the wiring itself — the setting is read, a dispatcher
    is created, it is started, and the caller gets something it can stop on
    shutdown — is testable; the lifespan body is not.

    Failures are swallowed on purpose: a trigger loop that cannot start must
    never stop the API from booting. The caller sees ``None`` and has nothing to
    stop.
    """
    if not get_settings_service().settings.trigger_dispatcher_enabled:
        return None
    try:
        dispatcher = TriggerDispatcher()
        dispatcher.start()
    except Exception as exc:  # noqa: BLE001 — boot must not depend on the trigger loop
        logger.warning("Trigger dispatcher did not start: %s", type(exc).__name__)
        return None
    return dispatcher
