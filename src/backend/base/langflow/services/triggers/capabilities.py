"""What a caller may do with a trigger right now, and why not.

The triggers settings page and the node badge render this answer as given
(``design/dedicated-integrations-triggers/frontend-surfaces.md``, constraint 1):
the frontend never re-derives permission from ``state``. Keeping the rules in
one pure function is what makes that safe: the routes, the list views, and the
tests all read the same table.

Three outcomes per action:

* **allowed** - the server would accept it from this caller now;
* **blocked** - it applies to this trigger but is refused, with a reason code
  the UI shows in the disabled control's tooltip;
* **absent** - it does not apply to this kind of trigger (no secret to rotate,
  no connection to reconnect, nothing to resume on a running trigger), so the
  UI does not render it.

A state reason outranks a caller reason: a reader looking at a dead trigger is
told it is dead, which stays true whatever access they are later granted.

A trigger paused because its node left the canvas cannot be resumed: with no
trigger on the canvas, every event it fired would fail. Reconciliation clears
that reason when the node is added back.

Listening for a real event (``listen``) is offered on a trigger that is on and
can receive events, and ``stop_listening`` replaces it while a capture is open.
A trigger its owner left pending or paused can listen too, in sample-only mode:
listening arms it for the window, and the reason ``listening_for_sample`` then
says the row is on only for that. Such a trigger offers ``resume`` (turn it on
for real) and hides ``pause``. Any other trigger that is not on is told why, by
its own state reason.

The answer is conservative, never more permissive than the routes: an action
listed as allowed is one the route accepts. The converse need not hold - a
test event on a paused trigger is accepted by the route but is retired without
running, so it is reported as blocked.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from langflow.services.database.models.trigger.schemas import TriggerAction, TriggerReason, TriggerState
from langflow.services.triggers.constants import (
    CAPTURE_UNSUPPORTED_KINDS,
    CONNECTION_NOT_AUTHORIZED_ERROR,
    KIND_INBOUND_WEBHOOK,
    PROVIDER_GOOGLE,
    PROVIDER_MICROSOFT,
    PROVIDER_SLACK,
)
from langflow.services.triggers.reconciliation import NODE_REMOVED_ERROR, SOURCE_SETTINGS_CHANGED_ERROR

if TYPE_CHECKING:
    from langflow.services.database.models.trigger.model import Trigger

#: Providers whose triggers authenticate with a user connection.
_CONNECTION_PROVIDERS = frozenset({PROVIDER_SLACK, PROVIDER_MICROSOFT, PROVIDER_GOOGLE})

#: States whose queued events the dispatcher retires instead of running, so a
#: test or replay there could never produce a run.
_RETIRING_STATES = frozenset({TriggerState.PAUSED.value, TriggerState.EXPIRED.value, TriggerState.DEAD.value})

#: Reasons that tell the reader to resume, which is wrong when the schedule cannot arm.
#: An admin pause is not one of them: the owner must still see who stopped the trigger.
_RESUME_REASONS = frozenset({TriggerReason.PENDING, TriggerReason.PAUSED})

#: A trigger that is not on can listen in sample-only mode only from a state its
#: owner chose: never enabled, or paused by the owner or by a canvas change that
#: asks them to resume. An admin pause, a removed node, invalid settings, and a
#: broken connection each need their own fix first.
_SAMPLE_ONLY_STATES = frozenset({TriggerState.PENDING.value, TriggerState.PAUSED.value})
_SAMPLE_ONLY_REASONS = frozenset(
    {
        TriggerReason.PENDING,
        TriggerReason.READY_TO_RESUME,
        TriggerReason.PAUSED,
        TriggerReason.SOURCE_SETTINGS_CHANGED,
    }
)


@dataclass(frozen=True)
class TriggerCaller:
    """What the caller may do on the trigger's flow, as the routes would decide it."""

    can_write: bool
    can_execute: bool
    #: The trigger owner is the connection owner; only they can reconnect it or
    #: grant it background-run consent.
    owns_connection: bool


#: A caller who can reach nothing on the trigger's flow.
NO_ACCESS = TriggerCaller(can_write=False, can_execute=False, owns_connection=False)


@dataclass(frozen=True)
class TriggerCapabilities:
    reason: TriggerReason | None
    allowed_actions: tuple[TriggerAction, ...]
    blocked_actions: dict[TriggerAction, TriggerReason] = field(default_factory=dict)


def _paused_reason(row: Trigger) -> TriggerReason:
    if row.admin_paused_at is not None:
        return TriggerReason.PAUSED_BY_ADMIN
    if row.last_error == NODE_REMOVED_ERROR:
        return TriggerReason.NODE_REMOVED
    if row.last_error == SOURCE_SETTINGS_CHANGED_ERROR:
        return TriggerReason.SOURCE_SETTINGS_CHANGED
    return TriggerReason.PAUSED


def can_listen_for_sample(row: Trigger, reason: TriggerReason | None) -> bool:
    """Whether ``row``, which is not on, may be armed for one sample-only window.

    ``reason`` is ``row``'s state reason, as :func:`trigger_reason` gives it.
    """
    return row.state in _SAMPLE_ONLY_STATES and reason in _SAMPLE_ONLY_REASONS


def trigger_reason(
    row: Trigger,
    *,
    recovery_reason: TriggerReason | None = None,
    listener_unavailable: bool = False,
    sample_armed: bool = False,
) -> TriggerReason | None:
    """The one stable code explaining ``row``'s state, or ``None`` when it is running cleanly.

    ``sample_armed`` is the caller's finding that ``row`` is on only because a
    sample-only capture armed it. It outranks every other reason for an
    ``active`` row: the trigger is not on for the owner, and nothing runs.
    """
    state = row.state
    if state == TriggerState.ACTIVE.value:
        if sample_armed:
            return TriggerReason.LISTENING_FOR_SAMPLE
        # Outranks ``degraded``: with no listener, nothing reaches the trigger at
        # all, and ``last_error`` still carries the earlier problem beside it.
        if listener_unavailable:
            return TriggerReason.LISTENER_UNAVAILABLE
        return TriggerReason.DEGRADED if row.last_error else None
    if state == TriggerState.PENDING.value:
        if row.last_error:
            return TriggerReason.CONFIG_INVALID
        if row.kind == "whatsapp.event" and not row.signing_secret_encrypted:
            return TriggerReason.READY_TO_RESUME
        return TriggerReason.PENDING
    if state == TriggerState.PAUSED.value:
        return _paused_reason(row)
    if state == TriggerState.NEEDS_RECONNECT.value:
        if recovery_reason is not None:
            return recovery_reason
        if row.last_error == CONNECTION_NOT_AUTHORIZED_ERROR:
            return TriggerReason.CONSENT_REQUIRED
        return TriggerReason.NEEDS_RECONNECT
    if state == TriggerState.EXPIRED.value:
        return TriggerReason.EXPIRED
    if state == TriggerState.DEAD.value:
        return TriggerReason.DEAD
    return TriggerReason.ERROR


def _uses_connection(row: Trigger) -> bool:
    from langflow.services.triggers.providers.registry import get_kind

    return row.connection_id is not None or row.provider in _CONNECTION_PROVIDERS or get_kind(row.kind) is not None


def _schedule_block(row: Trigger) -> TriggerReason | None:
    """Why the enable route would refuse ``row``'s schedule, or ``None`` when it would not.

    Asks the route's own check without the saved canvas: the canvas only
    changes the refusal's wording, not whether there is one, so a list
    response does not load every flow.
    """
    from langflow.services.triggers.schedule_config import InvalidScheduleError, RunAtPassedError
    from langflow.services.triggers.service import _check_schedule_can_arm

    if row.kind != "schedule" or row.state in {TriggerState.ACTIVE.value, TriggerState.DEAD.value}:
        return None
    try:
        _check_schedule_can_arm(row, None)
    except RunAtPassedError:
        return TriggerReason.RUN_AT_PASSED
    # A run_at near year 9999 can overflow on its way to UTC; the route cannot arm it either.
    except (InvalidScheduleError, OverflowError):
        return TriggerReason.CONFIG_INVALID
    return None


def _listen_block(
    row: Trigger,
    reason: TriggerReason | None,
    write: TriggerReason | None,
    *,
    listener_unavailable: bool,
    resume_block: TriggerReason | None,
) -> TriggerReason | None:
    """Why ``listen`` is refused, or ``None`` when the start route would accept it.

    A trigger that is on is observed as it delivers. One its owner left pending
    or paused is armed for the window through the enable path, so whatever
    blocks a resume blocks listening too. With no listener process, a trigger
    fed only by one would wait out the whole window.
    """
    if row.state != TriggerState.ACTIVE.value:
        if not can_listen_for_sample(row, reason):
            return reason or TriggerReason.ERROR
        if listener_unavailable:
            return TriggerReason.LISTENER_UNAVAILABLE
        return resume_block or write
    # Read from the finding, not the reason: ``listening_for_sample`` outranks
    # ``listener_unavailable`` on a trigger an ended window still holds on, and
    # the start route refuses that trigger without a listener all the same.
    if listener_unavailable:
        return TriggerReason.LISTENER_UNAVAILABLE
    return write


def _decide(
    row: Trigger,
    reason: TriggerReason | None,
    caller: TriggerCaller,
    schedule_block: TriggerReason | None,
    *,
    capture_open: bool = False,
    listener_unavailable: bool = False,
    resume_block: TriggerReason | None = None,
) -> dict[TriggerAction, TriggerReason | None]:
    """Each applicable action mapped to ``None`` (allowed) or the reason it is refused."""
    state = row.state
    dead = state == TriggerState.DEAD.value
    write = None if caller.can_write else TriggerReason.INSUFFICIENT_PERMISSION
    execute = None if caller.can_execute else TriggerReason.INSUFFICIENT_PERMISSION
    run_block = reason if state in _RETIRING_STATES else execute
    # On only for a sample: the owner can turn it on for real, and stops it by
    # stopping the window rather than by pausing a trigger they never turned on.
    sampling = reason is TriggerReason.LISTENING_FOR_SAMPLE

    decisions: dict[TriggerAction, TriggerReason | None] = {}
    if state not in {TriggerState.PAUSED.value, TriggerState.DEAD.value} and not sampling:
        decisions[TriggerAction.PAUSE] = write
    if state != TriggerState.ACTIVE.value or sampling:
        decisions[TriggerAction.RESUME] = TriggerReason.DEAD if dead else write
        if state == TriggerState.NEEDS_RECONNECT.value and reason is not TriggerReason.READY_TO_RESUME:
            decisions[TriggerAction.RESUME] = write or reason
        if reason is TriggerReason.NODE_REMOVED:
            decisions[TriggerAction.RESUME] = reason
        elif schedule_block is not None:
            decisions[TriggerAction.RESUME] = schedule_block
    decisions[TriggerAction.TEST] = run_block
    if row.kind not in CAPTURE_UNSUPPORTED_KINDS:
        # Cancel stays available whatever the state: it only ends the window.
        if capture_open:
            decisions[TriggerAction.STOP_LISTENING] = write
        else:
            decisions[TriggerAction.LISTEN] = _listen_block(
                row, reason, write, listener_unavailable=listener_unavailable, resume_block=resume_block
            )
    if _uses_connection(row):
        if state != TriggerState.NEEDS_RECONNECT.value or reason is TriggerReason.READY_TO_RESUME:
            decisions[TriggerAction.RECONNECT] = TriggerReason.RECONNECT_NOT_NEEDED
        else:
            decisions[TriggerAction.RECONNECT] = None if caller.owns_connection else TriggerReason.NOT_CONNECTION_OWNER
    decisions[TriggerAction.REPLAY] = run_block
    decisions[TriggerAction.DELETE] = write
    if row.kind == KIND_INBOUND_WEBHOOK:
        decisions[TriggerAction.ROTATE_SECRET] = write
    return decisions


def trigger_capabilities(
    row: Trigger,
    *,
    caller: TriggerCaller,
    recovery_reason: TriggerReason | None = None,
    resume_block: TriggerReason | None = None,
    listener_unavailable: bool = False,
    capture_open: bool = False,
    sample_armed: bool = False,
) -> TriggerCapabilities:
    """The server's answer for ``caller`` on ``row``, in ``TriggerAction`` display order.

    ``listener_unavailable`` is the caller's finding that ``row`` is fed only by
    the listener process and none is running. It changes the reason and refuses
    ``listen``: the trigger is armed, and starts receiving once a listener is up.
    On a trigger that is not on, it refuses a sample-only ``listen`` for the
    same reason.

    ``capture_open`` is whether a capture on ``row`` is still listening. It swaps
    ``listen`` for ``stop_listening``.

    ``sample_armed`` is whether ``row`` is on only because a sample-only capture
    armed it. See :func:`trigger_reason`.
    """
    reason = trigger_reason(
        row, recovery_reason=recovery_reason, listener_unavailable=listener_unavailable, sample_armed=sample_armed
    )
    schedule_block = _schedule_block(row)
    if schedule_block is not None and reason in _RESUME_REASONS:
        reason = schedule_block
    decisions = _decide(
        row,
        reason,
        caller,
        schedule_block,
        capture_open=capture_open,
        listener_unavailable=listener_unavailable,
        resume_block=resume_block,
    )
    if resume_block is not None and TriggerAction.RESUME in decisions and row.state != TriggerState.DEAD.value:
        decisions[TriggerAction.RESUME] = resume_block
    allowed: list[TriggerAction] = []
    blocked: dict[TriggerAction, TriggerReason] = {}
    for action in TriggerAction:
        if action not in decisions:
            continue
        refusal = decisions[action]
        if refusal is None:
            allowed.append(action)
        else:
            blocked[action] = refusal
    return TriggerCapabilities(reason=reason, allowed_actions=tuple(allowed), blocked_actions=blocked)
