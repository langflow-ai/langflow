"""Listening for a sample on a trigger that is not on.

A builder can listen on a trigger its owner left ``pending`` or ``paused``.
Listening arms the trigger for the window through the enable path, every event
that arrives in the window is kept as a skipped ledger row that never runs, and
the trigger goes back to its earlier state when the window ends.

Every test runs against the real database and the real dispatcher pass, with
the background execution service replaced by a recorder.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.trigger.model import Trigger, TriggerCapture, TriggerEvent
from langflow.services.database.models.trigger.schemas import (
    TriggerCaptureMode,
    TriggerCaptureState,
    TriggerEventState,
    TriggerReason,
    TriggerState,
)
from langflow.services.deps import get_trigger_service, session_scope
from langflow.services.triggers import capture, dispatcher, ledger, policy
from langflow.services.triggers.constants import SAMPLE_ONLY_EVENT_ERROR, TEST_DEDUPE_PREFIX
from sqlmodel import select, update

pytestmark = pytest.mark.no_blockbuster

NODE_ID = "WebhookTrigger-sample"
WEBHOOK = {"kind": "inbound_webhook", "node_id": NODE_ID, "concurrency_limit": 5}


@pytest.fixture
async def canvas(owned_flow):
    """Put the trigger's node on the saved canvas, as enabling a paused trigger requires."""
    async with session_scope() as session:
        flow = await session.get(Flow, owned_flow)
        flow.data = {"nodes": [{"id": NODE_ID, "data": {"type": "WebhookTrigger"}}], "edges": []}
        session.add(flow)
    return owned_flow


@pytest.fixture
def purposes(monkeypatch):
    """Every purpose the quota and governance hook is asked about, in order."""
    asked: list[str] = []
    real = policy.require_trigger_allowed

    async def spy(context, *args, **kwargs):
        asked.append(context.purpose.value)
        return await real(context, *args, **kwargs)

    monkeypatch.setattr(policy, "require_trigger_allowed", spy)
    return asked


async def _start(trigger_id, *, timeout_s: int = 600) -> tuple[TriggerCapture, bool]:
    async with session_scope() as session:
        return await capture.start_capture(session, trigger_id=trigger_id, user_id=None, timeout_s=timeout_s)


async def _append(trigger_id, dedupe_key: str) -> object:
    async with session_scope() as session:
        event, _ = await ledger.append_event(
            session, trigger_id=trigger_id, dedupe_key=dedupe_key, payload={"n": dedupe_key}
        )
        return event.id


async def _trigger(trigger_id) -> Trigger:
    async with session_scope() as session:
        row = await session.get(Trigger, trigger_id)
        assert row is not None
        return row


async def _capture(capture_id) -> TriggerCapture:
    async with session_scope() as session:
        row = await session.get(TriggerCapture, capture_id)
        assert row is not None
        return row


async def _event(event_id) -> TriggerEvent:
    async with session_scope() as session:
        row = await session.get(TriggerEvent, event_id)
        assert row is not None
        return row


async def _cancel(trigger_id) -> None:
    """End the window as the route does before it disarms, leaving the trigger held."""
    async with session_scope() as session:
        assert await capture.cancel_capture(session, trigger_id=trigger_id) is not None


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------- #
# Arming
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("state", [TriggerState.PAUSED.value, TriggerState.PENDING.value])
@pytest.mark.usefixtures("canvas")
async def test_listening_on_a_trigger_that_is_not_on_arms_it_for_the_window(make_trigger, purposes, state) -> None:
    trigger_id = await make_trigger(**WEBHOOK, state=state)

    started, created = await _start(trigger_id)

    assert created is True
    assert started.mode == TriggerCaptureMode.SAMPLE_ONLY.value
    assert started.restore_state == state
    assert started.disarmed_at is None
    row = await _trigger(trigger_id)
    assert row.state == TriggerState.ACTIVE.value
    assert capture.holds_for_sample(row, started) is True
    # Armed through the enable path, so the enable policy was asked, and nothing else.
    assert purposes == ["enable"]


@pytest.mark.usefixtures("canvas")
async def test_listening_on_a_trigger_that_is_on_still_only_observes(make_trigger) -> None:
    trigger_id = await make_trigger(**WEBHOOK)

    started, _ = await _start(trigger_id)

    assert started.mode == TriggerCaptureMode.OBSERVE.value
    assert started.restore_state is None
    assert capture.holds_for_sample(await _trigger(trigger_id), started) is False


@pytest.mark.usefixtures("canvas")
async def test_a_refused_arm_leaves_the_trigger_and_opens_no_window(make_trigger, monkeypatch) -> None:
    """A trigger only a listener can feed, with none running, could only time out."""
    from langflow.services.triggers.listeners import availability

    async def not_running(_session) -> bool:
        return False

    monkeypatch.setattr(availability, "needs_listener", lambda _row: True)
    monkeypatch.setattr(availability, "listener_running", not_running)
    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PAUSED.value)

    with pytest.raises(capture.CaptureRefusedError) as refused:
        await _start(trigger_id)

    assert refused.value.code == TriggerReason.LISTENER_UNAVAILABLE.value
    assert (await _trigger(trigger_id)).state == TriggerState.PAUSED.value
    async with session_scope() as session:
        assert (
            await session.exec(select(TriggerCapture).where(TriggerCapture.trigger_id == trigger_id))
        ).first() is None


async def test_a_trigger_whose_node_is_gone_cannot_be_armed(make_trigger) -> None:
    """The enable path's own check: arming it would run a flow with no trigger in it."""
    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PAUSED.value)

    with pytest.raises(ValueError, match="node was removed"):
        await _start(trigger_id)

    assert (await _trigger(trigger_id)).state == TriggerState.PAUSED.value


# --------------------------------------------------------------------------- #
# Dispatch
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("canvas")
async def test_every_event_in_the_window_is_kept_and_never_runs(
    make_trigger, purposes, fake_background_service
) -> None:
    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PAUSED.value)
    started, _ = await _start(trigger_id)
    first = await _append(trigger_id, "delivery-1")
    assert await dispatcher.run_once(owner="sample") == 0
    second = await _append(trigger_id, "delivery-2")
    assert await dispatcher.run_once(owner="sample") == 0

    for event_id in (first, second):
        event = await _event(event_id)
        assert event.state == TriggerEventState.SKIPPED.value
        assert event.error == SAMPLE_ONLY_EVENT_ERROR
        assert event.job_id is None
    window = await _capture(started.id)
    assert window.state == TriggerCaptureState.CAPTURED.value
    assert window.event_id == first
    assert fake_background_service.submits == []
    # No run was reserved: the dispatch purpose was never asked.
    assert "dispatch" not in purposes
    assert (await _trigger(trigger_id)).last_fired_at is None


@pytest.mark.usefixtures("canvas")
async def test_tests_still_run_while_the_trigger_is_on_only_for_a_sample(make_trigger, fake_background_service) -> None:
    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PAUSED.value)
    started, _ = await _start(trigger_id)
    test_event = await _append(trigger_id, f"{TEST_DEDUPE_PREFIX}:one")

    assert await dispatcher.run_once(owner="sample") == 1

    assert (await _event(test_event)).state == TriggerEventState.DISPATCHED.value
    assert len(fake_background_service.submits) == 1
    assert (await _capture(started.id)).state == TriggerCaptureState.LISTENING.value


@pytest.mark.usefixtures("canvas")
async def test_an_event_after_the_window_ended_is_kept_while_the_trigger_is_still_held(
    make_trigger, fake_background_service
) -> None:
    """Between the window's end and the disarm, the trigger is still on only for the sample."""
    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PAUSED.value)
    started, _ = await _start(trigger_id)
    await _cancel(trigger_id)
    late = await _append(trigger_id, "late")

    assert await dispatcher.run_once(owner="sample") == 0

    event = await _event(late)
    assert event.state == TriggerEventState.SKIPPED.value
    assert event.error == SAMPLE_ONLY_EVENT_ERROR
    assert (await _capture(started.id)).event_id is None
    assert fake_background_service.submits == []


@pytest.mark.parametrize("state", [TriggerState.PAUSED.value, TriggerState.PENDING.value])
@pytest.mark.usefixtures("canvas")
async def test_an_event_claimed_from_a_disarmed_window_is_still_kept(
    make_trigger, fake_background_service, state
) -> None:
    """A row the dispatcher held across the disarm is matched to its window by when it arrived.

    Back in ``paused``, only the gate at the top of the dispatch keeps it: the
    trigger's own state would retire it as ``trigger_paused``.
    """
    trigger_id = await make_trigger(**WEBHOOK, state=state)
    await _start(trigger_id)
    queued = await _append(trigger_id, "queued")
    # Claimed before the disarm, so the sweep leaves it to the dispatcher.
    async with session_scope() as session:
        await session.exec(
            update(TriggerEvent)
            .where(TriggerEvent.id == queued)
            .values(
                state=TriggerEventState.CLAIMED.value,
                lease_owner="sample",
                lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
            )
        )
    await _cancel(trigger_id)
    assert await capture.disarm_ended_captures() == 1

    assert (await _trigger(trigger_id)).state == state
    async with session_scope() as session:
        event = await session.get(TriggerEvent, queued)
        await dispatcher.dispatch_event(session, event)

    event = await _event(queued)
    assert event.state == TriggerEventState.SKIPPED.value
    assert event.error == SAMPLE_ONLY_EVENT_ERROR
    assert fake_background_service.submits == []


# --------------------------------------------------------------------------- #
# Disarming
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("state", [TriggerState.PAUSED.value, TriggerState.PENDING.value])
@pytest.mark.usefixtures("canvas")
async def test_disarming_returns_the_trigger_and_skips_what_is_still_queued(make_trigger, state) -> None:
    trigger_id = await make_trigger(**WEBHOOK, state=state)
    started, _ = await _start(trigger_id)
    queued = await _append(trigger_id, "never-dispatched")
    await _cancel(trigger_id)

    assert await capture.disarm_ended_captures() == 1
    assert await capture.disarm_ended_captures() == 0

    row = await _trigger(trigger_id)
    assert row.state == state
    assert row.last_error is None
    window = await _capture(started.id)
    assert window.disarmed_at is not None
    assert window.restore_state == state
    event = await _event(queued)
    assert event.state == TriggerEventState.SKIPPED.value
    assert event.error == SAMPLE_ONLY_EVENT_ERROR


@pytest.mark.usefixtures("canvas")
async def test_a_window_that_times_out_disarms_its_trigger(make_trigger) -> None:
    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PAUSED.value)
    started, _ = await _start(trigger_id)
    async with session_scope() as session:
        await session.exec(
            update(TriggerCapture)
            .where(TriggerCapture.id == started.id)
            .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        )

    assert await capture.end_stale_captures() == 1
    assert await capture.disarm_ended_captures() == 1

    assert (await _capture(started.id)).state == TriggerCaptureState.TIMED_OUT.value
    assert (await _trigger(trigger_id)).state == TriggerState.PAUSED.value


@pytest.mark.usefixtures("canvas")
async def test_the_maintenance_pass_ends_and_disarms_in_one_tick(make_trigger) -> None:
    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PAUSED.value)
    started, _ = await _start(trigger_id)
    await _cancel(trigger_id)

    await dispatcher.TriggerDispatcher()._end_stale_captures()

    assert (await _trigger(trigger_id)).state == TriggerState.PAUSED.value
    assert (await _capture(started.id)).disarmed_at is not None


@pytest.mark.usefixtures("canvas")
async def test_a_trigger_its_owner_paused_while_listening_stays_paused(make_trigger) -> None:
    """The window never overrides a later decision: it returns the trigger only while it still holds it."""
    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PENDING.value)
    started, _ = await _start(trigger_id)
    async with session_scope() as session:
        await get_trigger_service().disable(session, row=await session.get(Trigger, trigger_id))

    assert await capture.end_stale_captures() == 1
    assert await capture.disarm_ended_captures() == 0

    window = await _capture(started.id)
    assert window.state == TriggerCaptureState.FAILED.value
    assert window.end_reason == TriggerReason.PAUSED.value
    assert window.disarmed_at is not None
    assert (await _trigger(trigger_id)).state == TriggerState.PAUSED.value


@pytest.mark.usefixtures("canvas")
async def test_a_trigger_an_administrator_paused_while_listening_stays_paused_by_them(make_trigger) -> None:
    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PAUSED.value)
    await _start(trigger_id)
    async with session_scope() as session:
        await get_trigger_service().admin_pause(session, row=await session.get(Trigger, trigger_id))

    await capture.end_stale_captures()
    assert await capture.disarm_ended_captures() == 0

    row = await _trigger(trigger_id)
    assert row.state == TriggerState.PAUSED.value
    assert row.admin_paused_at is not None


@pytest.mark.parametrize("ended", [False, True])
@pytest.mark.parametrize("state", [TriggerState.PAUSED.value, TriggerState.PENDING.value])
@pytest.mark.usefixtures("canvas")
async def test_an_operator_pause_ends_the_window_so_their_resume_cannot_arm_it(
    make_trigger, trigger_owner, state, ended
) -> None:
    """An incident pause and resume must not turn on a trigger its owner never turned on."""
    from langflow.services.authorization.audit import AUDIT_EVENT_MUTATION
    from langflow.services.database.models.auth import AuthzAuditLog
    from langflow.services.database.models.trigger.schemas import TriggerBulkRequest
    from langflow.services.triggers import operator
    from langflow.services.triggers.constants import AUDIT_ADMIN_PAUSE

    trigger_id = await make_trigger(**WEBHOOK, state=state)
    started, _ = await _start(trigger_id)
    if ended:
        # Ended, but the maintenance pass has not disarmed it yet.
        await _cancel(trigger_id)
    request = TriggerBulkRequest(trigger_ids=[trigger_id])

    async with session_scope() as session:
        paused = await operator.bulk_pause(session, get_trigger_service(), request=request, actor_id=trigger_owner)
    assert paused.changed == [trigger_id]

    row = await _trigger(trigger_id)
    assert row.state == state
    assert row.admin_paused_at is None
    window = await _capture(started.id)
    assert window.disarmed_at is not None
    if not ended:
        assert window.state == TriggerCaptureState.FAILED.value
        assert window.end_reason == TriggerReason.PAUSED_BY_ADMIN.value
    async with session_scope() as session:
        audit = (
            await session.exec(
                select(AuthzAuditLog).where(
                    AuthzAuditLog.resource_id == trigger_id, AuthzAuditLog.action == AUDIT_ADMIN_PAUSE
                )
            )
        ).one()
    assert audit.details["event"] == AUDIT_EVENT_MUTATION
    assert audit.details["outcome"] == "sample_listening_ended"

    async with session_scope() as session:
        resumed = await operator.bulk_resume(session, get_trigger_service(), request=request, actor_id=trigger_owner)
    assert resumed.unchanged == [trigger_id]
    assert (await _trigger(trigger_id)).state == state


@pytest.mark.usefixtures("canvas")
async def test_an_operator_pause_still_pauses_a_trigger_its_owner_turned_on_while_listening(
    make_trigger, trigger_owner
) -> None:
    """Turning the trigger on hands it to the owner, so the operator's pause is an ordinary one."""
    from langflow.services.database.models.trigger.schemas import TriggerBulkRequest
    from langflow.services.triggers import operator

    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PAUSED.value)
    await _start(trigger_id)
    async with session_scope() as session:
        await get_trigger_service().enable(session, row=await session.get(Trigger, trigger_id))
    request = TriggerBulkRequest(trigger_ids=[trigger_id])

    async with session_scope() as session:
        await operator.bulk_pause(session, get_trigger_service(), request=request, actor_id=trigger_owner)

    row = await _trigger(trigger_id)
    assert row.state == TriggerState.PAUSED.value
    assert row.admin_paused_at is not None


@pytest.mark.usefixtures("canvas")
async def test_canceling_takes_the_trigger_lock_before_it_writes_the_window(make_trigger, monkeypatch) -> None:
    """The order every other window writer follows, so a cancel racing an enable cannot deadlock on PostgreSQL."""
    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PAUSED.value)
    await _start(trigger_id)
    order: list[str] = []
    real_lock, real_finish = capture.lock_trigger, capture._finish

    async def lock(session, locked_id):
        order.append("trigger")
        return await real_lock(session, locked_id)

    async def finish(session, window, **kwargs):
        order.append("window")
        return await real_finish(session, window, **kwargs)

    monkeypatch.setattr(capture, "lock_trigger", lock)
    monkeypatch.setattr(capture, "_finish", finish)

    await _cancel(trigger_id)

    assert order[:2] == ["trigger", "window"]


@pytest.mark.parametrize(
    ("stopped", "reason"),
    [
        (TriggerState.ERROR.value, TriggerReason.ERROR.value),
        (TriggerState.NEEDS_RECONNECT.value, TriggerReason.NEEDS_RECONNECT.value),
    ],
)
@pytest.mark.parametrize("state", [TriggerState.PAUSED.value, TriggerState.PENDING.value])
@pytest.mark.usefixtures("canvas")
async def test_a_trigger_the_system_stopped_while_listening_goes_back_and_keeps_why(
    make_trigger, state, stopped, reason
) -> None:
    """Only the window's own ``active`` can reach these states, and left there the trigger would read as armed.

    A save would heal ``error`` back to ``active``, and an operator's bulk pause
    and resume would arm either one, though the owner never turned it on.
    """
    trigger_id = await make_trigger(**WEBHOOK, state=state)
    started, _ = await _start(trigger_id)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger_id)
        row.state = stopped
        row.last_error = "The provider stopped accepting this connection."
        session.add(row)

    assert await capture.end_stale_captures() == 1
    assert await capture.disarm_ended_captures() == 1

    window = await _capture(started.id)
    assert window.end_reason == reason
    assert window.disarmed_at is not None
    row = await _trigger(trigger_id)
    assert row.state == state
    assert row.last_error == "The provider stopped accepting this connection."


@pytest.mark.usefixtures("canvas")
async def test_a_push_source_still_subscribing_keeps_its_window(make_trigger) -> None:
    """``pending`` with no error is the state a push source arms through, so the window waits."""
    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PAUSED.value)
    started, _ = await _start(trigger_id)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger_id)
        row.state = TriggerState.PENDING.value
        session.add(row)

    assert await capture.end_stale_captures() == 0

    assert (await _capture(started.id)).state == TriggerCaptureState.LISTENING.value


@pytest.mark.usefixtures("canvas")
async def test_a_failed_subscription_ends_the_window_and_returns_the_trigger(make_trigger) -> None:
    """The owner never turned the trigger on, so a failed arm leaves it where they left it."""
    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PAUSED.value)
    started, _ = await _start(trigger_id)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger_id)
        row.state = TriggerState.ERROR.value
        row.last_error = "Source activation failed: the provider refused the subscription."
        session.add(row)

    async with session_scope() as session:
        await capture.abandon_capture(session, capture_id=started.id)

    window = await _capture(started.id)
    assert window.state == TriggerCaptureState.FAILED.value
    assert window.end_reason == TriggerReason.ERROR.value
    assert window.disarmed_at is not None
    row = await _trigger(trigger_id)
    assert row.state == TriggerState.PAUSED.value
    assert row.last_error is None


# --------------------------------------------------------------------------- #
# Listening again, and turning the trigger on for real
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("canvas")
async def test_listening_again_before_the_disarm_keeps_the_trigger_held(make_trigger) -> None:
    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PAUSED.value)
    first, _ = await _start(trigger_id)
    await _cancel(trigger_id)

    second, created = await _start(trigger_id)

    assert created is True
    assert second.mode == TriggerCaptureMode.SAMPLE_ONLY.value
    assert second.restore_state == TriggerState.PAUSED.value
    handed_over = await _capture(first.id)
    assert _aware(handed_over.disarmed_at) == _aware(second.started_at)
    assert (await _trigger(trigger_id)).state == TriggerState.ACTIVE.value
    # The first window no longer holds the trigger, so only the new one disarms it.
    await _cancel(trigger_id)
    assert await capture.disarm_ended_captures() == 1
    assert (await _trigger(trigger_id)).state == TriggerState.PAUSED.value


@pytest.mark.usefixtures("canvas")
async def test_turning_the_trigger_on_while_listening_runs_later_events(make_trigger, fake_background_service) -> None:
    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PAUSED.value)
    started, _ = await _start(trigger_id)
    async with session_scope() as session:
        await get_trigger_service().enable(session, row=await session.get(Trigger, trigger_id))

    promoted = await _capture(started.id)
    assert promoted.mode == TriggerCaptureMode.OBSERVE.value
    assert promoted.restore_state is None
    assert promoted.state == TriggerCaptureState.LISTENING.value

    delivered = await _append(trigger_id, "after-turning-on")
    assert await dispatcher.run_once(owner="sample") == 1

    assert len(fake_background_service.submits) == 1
    assert (await _capture(started.id)).event_id == delivered
    assert await capture.disarm_ended_captures() == 0
    assert (await _trigger(trigger_id)).state == TriggerState.ACTIVE.value


@pytest.mark.usefixtures("canvas")
async def test_turning_the_trigger_on_after_the_window_ended_keeps_its_events_as_samples(
    make_trigger, fake_background_service
) -> None:
    trigger_id = await make_trigger(**WEBHOOK, state=TriggerState.PAUSED.value)
    started, _ = await _start(trigger_id)
    queued = await _append(trigger_id, "from-the-window")
    await _cancel(trigger_id)

    async with session_scope() as session:
        await get_trigger_service().enable(session, row=await session.get(Trigger, trigger_id))
    later = await _append(trigger_id, "after-turning-on")
    assert await dispatcher.run_once(owner="sample") == 1

    assert (await _event(queued)).error == SAMPLE_ONLY_EVENT_ERROR
    assert (await _event(later)).state == TriggerEventState.DISPATCHED.value
    assert len(fake_background_service.submits) == 1
    assert (await _capture(started.id)).disarmed_at is not None
    assert await capture.disarm_ended_captures() == 0
    assert (await _trigger(trigger_id)).state == TriggerState.ACTIVE.value
