"""Listening for one real event on a trigger.

Every test runs against the real database: the one-open-capture guarantee is a
partial unique index, and the one-sample-per-window guarantee is a guarded
conditional UPDATE. A mock would test neither.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from langflow.services.database.models.trigger.model import Trigger, TriggerCapture, TriggerEvent
from langflow.services.database.models.trigger.schemas import (
    TriggerCaptureState,
    TriggerEventState,
    TriggerReason,
    TriggerState,
)
from langflow.services.deps import session_scope
from langflow.services.triggers import capture, dispatcher, ledger
from langflow.services.triggers.cleanup import delete_triggers
from langflow.services.triggers.reconciliation import NODE_REMOVED_ERROR
from langflow.services.triggers.source_delivery import SOURCE_HINT_FIELD
from sqlalchemy.exc import IntegrityError
from sqlmodel import select, update

pytestmark = pytest.mark.no_blockbuster

WEBHOOK = {"kind": "inbound_webhook", "node_id": "WebhookTrigger-abc12"}


async def _start(trigger_id, *, user_id=None, timeout_s: int = 600) -> tuple[TriggerCapture, bool]:
    async with session_scope() as session:
        return await capture.start_capture(session, trigger_id=trigger_id, user_id=user_id, timeout_s=timeout_s)


async def _append(trigger_id, dedupe_key: str, payload: dict | None = None, **fields):
    async with session_scope() as session:
        event, _ = await ledger.append_event(
            session, trigger_id=trigger_id, dedupe_key=dedupe_key, payload=payload or {"n": dedupe_key}, **fields
        )
        return event.id


async def _capture(capture_id) -> TriggerCapture:
    async with session_scope() as session:
        row = await session.get(TriggerCapture, capture_id)
        assert row is not None
        return row


async def _set_capture(capture_id, **values) -> None:
    async with session_scope() as session:
        await session.exec(update(TriggerCapture).where(TriggerCapture.id == capture_id).values(**values))


async def _set_trigger(trigger_id, **values) -> None:
    async with session_scope() as session:
        row = await session.get(Trigger, trigger_id)
        for name, value in values.items():
            setattr(row, name, value)
        session.add(row)


async def test_starting_twice_returns_the_open_capture(make_trigger, trigger_owner) -> None:
    trigger_id = await make_trigger(**WEBHOOK)

    first, created = await _start(trigger_id, user_id=trigger_owner)
    again, created_again = await _start(trigger_id, user_id=trigger_owner)

    assert created is True
    assert created_again is False
    assert again.id == first.id
    assert first.state == TriggerCaptureState.LISTENING.value
    assert first.mode == "observe"
    assert first.started_by_user_id == trigger_owner
    assert first.started_at is not None
    async with session_scope() as session:
        rows = (await session.exec(select(TriggerCapture).where(TriggerCapture.trigger_id == trigger_id))).all()
    assert len(rows) == 1


async def test_the_database_refuses_a_second_open_capture(make_trigger) -> None:
    """The partial unique index holds even for a writer that skips ``start_capture``."""
    trigger_id = await make_trigger(**WEBHOOK)
    await _start(trigger_id)
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)

    async with session_scope() as session:
        session.add(TriggerCapture(trigger_id=trigger_id, mode="observe", expires_at=expires_at))
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

    # An ended capture does not count against the index.
    async with session_scope() as session:
        session.add(TriggerCapture(trigger_id=trigger_id, mode="observe", state="canceled", expires_at=expires_at))


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        pytest.param({"kind": "schedule"}, TriggerReason.LISTEN_UNSUPPORTED, id="schedule"),
        pytest.param({**WEBHOOK, "state": "pending", "last_error": "bad"}, TriggerReason.CONFIG_INVALID, id="invalid"),
        pytest.param(
            {**WEBHOOK, "state": "paused", "last_error": NODE_REMOVED_ERROR}, TriggerReason.NODE_REMOVED, id="removed"
        ),
        pytest.param({**WEBHOOK, "state": "needs_reconnect"}, TriggerReason.NEEDS_RECONNECT, id="reconnect"),
        pytest.param({**WEBHOOK, "state": "error", "last_error": "boom"}, TriggerReason.ERROR, id="error"),
        pytest.param({**WEBHOOK, "state": "dead"}, TriggerReason.DEAD, id="dead"),
        pytest.param(
            {**WEBHOOK, "state": "paused", "admin_paused_at": datetime.now(timezone.utc)},
            TriggerReason.PAUSED_BY_ADMIN,
            id="paused-by-admin",
        ),
    ],
)
async def test_a_trigger_that_cannot_receive_events_refuses_with_its_reason(make_trigger, fields, reason) -> None:
    trigger_id = await make_trigger(**fields)

    with pytest.raises(capture.CaptureRefusedError) as refused:
        await _start(trigger_id)

    assert refused.value.code == reason.value
    async with session_scope() as session:
        assert (
            await session.exec(select(TriggerCapture).where(TriggerCapture.trigger_id == trigger_id))
        ).first() is None


async def test_an_admin_paused_trigger_is_told_who_paused_it(make_trigger) -> None:
    """An operator's pause is not the owner's to work around by listening."""
    trigger_id = await make_trigger(**{**WEBHOOK, "state": "paused", "admin_paused_at": datetime.now(timezone.utc)})

    with pytest.raises(capture.CaptureRefusedError, match="An administrator paused this trigger"):
        await _start(trigger_id)
    async with session_scope() as session:
        assert (await session.get(Trigger, trigger_id)).state == TriggerState.PAUSED.value


async def test_the_first_real_event_is_captured_and_still_runs(make_trigger, fake_background_service) -> None:
    trigger_id = await make_trigger(**WEBHOOK)
    started, _ = await _start(trigger_id)
    first = await _append(trigger_id, "delivery-1")

    assert await dispatcher.run_once(owner="capture") == 1

    captured = await _capture(started.id)
    assert captured.state == TriggerCaptureState.CAPTURED.value
    assert captured.event_id == first
    assert captured.ended_at is not None
    assert captured.end_reason is None
    # Capture never changes delivery: the sample ran the flow like any other event.
    assert len(fake_background_service.submits) == 1
    assert fake_background_service.submits[0]["request"]["idempotency_key"] == f"trg:{first}"

    await _set_trigger(trigger_id, concurrency_limit=5)
    await _append(trigger_id, "delivery-2")
    assert await dispatcher.run_once(owner="capture") == 1
    # The window is closed; the next event runs and leaves the sample alone.
    assert (await _capture(started.id)).event_id == first
    assert len(fake_background_service.submits) == 2


@pytest.mark.parametrize(
    ("dedupe_key", "payload", "replay"),
    [
        pytest.param("test:manual-1", {"test": True}, False, id="test-event"),
        pytest.param("replay:abc", {"n": 1}, True, id="replay"),
        pytest.param("hint-1", {SOURCE_HINT_FIELD: True}, False, id="source-hint"),
    ],
)
async def test_synthetic_events_never_fill_a_capture(make_trigger, dedupe_key, payload, replay) -> None:
    trigger_id = await make_trigger(**WEBHOOK)
    started, _ = await _start(trigger_id)
    original = await _append(trigger_id, f"original-{uuid4().hex[:6]}", state=TriggerEventState.COMPLETED)
    event_id = await _append(trigger_id, dedupe_key, payload, replay_of_event_id=original if replay else None)

    async with session_scope() as session:
        trigger = await session.get(Trigger, trigger_id)
        event = await session.get(TriggerEvent, event_id)
        assert await capture.claim_dispatched_event(session, trigger=trigger, event=event) is False

    assert (await _capture(started.id)).state == TriggerCaptureState.LISTENING.value


async def test_an_event_created_before_the_window_is_not_captured(make_trigger, fake_background_service) -> None:
    trigger_id = await make_trigger(**WEBHOOK)
    earlier = await _append(trigger_id, "queued-before")
    started, _ = await _start(trigger_id)
    async with session_scope() as session:
        await session.exec(
            update(TriggerEvent)
            .where(TriggerEvent.id == earlier)
            .values(created_at=datetime.now(timezone.utc) - timedelta(minutes=5))
        )

    assert await dispatcher.run_once(owner="capture") == 1

    assert len(fake_background_service.submits) == 1
    assert (await _capture(started.id)).state == TriggerCaptureState.LISTENING.value


async def test_a_capture_past_its_expiry_is_never_filled(make_trigger, fake_background_service) -> None:
    trigger_id = await make_trigger(**WEBHOOK)
    started, _ = await _start(trigger_id)
    await _append(trigger_id, "late")
    await _set_capture(started.id, expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))

    assert await dispatcher.run_once(owner="capture") == 1

    assert len(fake_background_service.submits) == 1
    late = await _capture(started.id)
    assert late.event_id is None
    assert capture.present_capture(late).state is TriggerCaptureState.TIMED_OUT


async def test_two_claims_on_one_window_fill_it_once(make_trigger) -> None:
    trigger_id = await make_trigger(**WEBHOOK)
    started, _ = await _start(trigger_id)
    first = await _append(trigger_id, "one")
    second = await _append(trigger_id, "two")

    async with session_scope() as session:
        trigger = await session.get(Trigger, trigger_id)
        one = await session.get(TriggerEvent, first)
        two = await session.get(TriggerEvent, second)
        assert await capture.claim_dispatched_event(session, trigger=trigger, event=one) is True
        assert await capture.claim_dispatched_event(session, trigger=trigger, event=two) is False

    assert (await _capture(started.id)).event_id == first


async def test_a_trigger_that_left_active_does_not_fill_its_window(make_trigger) -> None:
    trigger_id = await make_trigger(**WEBHOOK)
    started, _ = await _start(trigger_id)
    event_id = await _append(trigger_id, "while-paused")
    await _set_trigger(trigger_id, state=TriggerState.PAUSED.value)

    async with session_scope() as session:
        trigger = await session.get(Trigger, trigger_id)
        event = await session.get(TriggerEvent, event_id)
        assert await capture.claim_dispatched_event(session, trigger=trigger, event=event) is False

    assert (await _capture(started.id)).state == TriggerCaptureState.LISTENING.value


async def test_a_trigger_paused_after_the_dispatcher_read_it_does_not_fill_its_window(make_trigger) -> None:
    """The dispatcher reads the trigger before it submits the run; a pause can commit while it waits.

    The claim goes by the state the database holds when it writes, not the
    dispatcher's earlier read, and leaves the window for maintenance to end.
    """
    trigger_id = await make_trigger(**WEBHOOK)
    started, _ = await _start(trigger_id)
    event_id = await _append(trigger_id, "submitted-before-the-pause")
    async with session_scope() as session:
        read_before_submit = await session.get(Trigger, trigger_id)
    assert read_before_submit.state == TriggerState.ACTIVE.value
    await _set_trigger(trigger_id, state=TriggerState.PAUSED.value)

    async with session_scope() as session:
        event = await session.get(TriggerEvent, event_id)
        assert await capture.claim_dispatched_event(session, trigger=read_before_submit, event=event) is False

    assert (await _capture(started.id)).state == TriggerCaptureState.LISTENING.value


async def test_cancel_ends_the_window_once(make_trigger) -> None:
    trigger_id = await make_trigger(**WEBHOOK)
    started, _ = await _start(trigger_id)

    async with session_scope() as session:
        canceled = await capture.cancel_capture(session, trigger_id=trigger_id)
    async with session_scope() as session:
        again = await capture.cancel_capture(session, trigger_id=trigger_id)

    assert canceled is not None
    assert canceled.id == started.id
    assert again is None
    ended = await _capture(started.id)
    assert ended.state == TriggerCaptureState.CANCELED.value
    assert ended.end_reason == capture.END_REASON_CANCELED
    assert ended.ended_at is not None

    # A canceled window can be replaced by a new one.
    restarted, created = await _start(trigger_id)
    assert created is True
    assert restarted.id != started.id


async def test_a_writer_holding_a_stale_read_cannot_end_a_window_again(make_trigger) -> None:
    """The guard on ``state = 'listening'`` is what keeps one end per window.

    Every other test here re-reads the window before writing, and that read
    already finds nothing to end. This writer read the window while it was open
    and writes after a cancel ended it, as a dispatcher does when the builder
    cancels between its lookup and its update. Its update must change nothing.
    """
    trigger_id = await make_trigger(**WEBHOOK)
    started, _ = await _start(trigger_id)
    event_id = await _append(trigger_id, "delivery")
    async with session_scope() as session:
        stale = await capture.open_capture(session, trigger_id)
    assert stale is not None

    async with session_scope() as session:
        assert await capture.cancel_capture(session, trigger_id=trigger_id) is not None
    async with session_scope() as session:
        ended_twice = await capture._finish(
            session,
            stale,
            state=TriggerCaptureState.CAPTURED,
            end_reason=None,
            ended_at=datetime.now(timezone.utc),
            event_id=event_id,
        )

    assert ended_twice is False
    ended = await _capture(started.id)
    assert ended.state == TriggerCaptureState.CANCELED.value
    assert ended.end_reason == capture.END_REASON_CANCELED
    assert ended.event_id is None


async def test_canceling_an_expired_window_records_a_timeout(make_trigger) -> None:
    trigger_id = await make_trigger(**WEBHOOK)
    started, _ = await _start(trigger_id)
    await _set_capture(started.id, expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))

    async with session_scope() as session:
        assert await capture.cancel_capture(session, trigger_id=trigger_id) is None

    assert (await _capture(started.id)).state == TriggerCaptureState.TIMED_OUT.value


async def test_starting_over_an_expired_window_replaces_it(make_trigger) -> None:
    trigger_id = await make_trigger(**WEBHOOK)
    stale, _ = await _start(trigger_id)
    await _set_capture(stale.id, expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))

    fresh, created = await _start(trigger_id)

    assert created is True
    assert fresh.id != stale.id
    assert (await _capture(stale.id)).state == TriggerCaptureState.TIMED_OUT.value


async def test_reads_report_an_expired_window_as_timed_out_before_maintenance(make_trigger) -> None:
    trigger_id = await make_trigger(**WEBHOOK)
    started, _ = await _start(trigger_id, timeout_s=60)
    row = await _capture(started.id)

    expired_at = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
    shown = capture.present_capture(row, now=expired_at + timedelta(seconds=1))

    assert capture.present_capture(row).state is TriggerCaptureState.LISTENING
    assert shown.state is TriggerCaptureState.TIMED_OUT
    assert shown.end_reason == capture.END_REASON_TIMED_OUT
    assert shown.ended_at == expired_at


async def test_maintenance_ends_expired_windows_and_windows_whose_trigger_stopped(make_trigger) -> None:
    expiring = await make_trigger(**WEBHOOK)
    stopping = await make_trigger(**{**WEBHOOK, "node_id": "WebhookTrigger-def34"})
    healthy = await make_trigger(**{**WEBHOOK, "node_id": "WebhookTrigger-ghi56"})
    timed, _ = await _start(expiring)
    failed, _ = await _start(stopping)
    kept, _ = await _start(healthy)
    await _set_capture(timed.id, expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
    await _set_trigger(stopping, state=TriggerState.NEEDS_RECONNECT.value, last_error="token revoked")

    assert await capture.end_stale_captures() == 2
    assert await capture.end_stale_captures() == 0

    timed_row = await _capture(timed.id)
    failed_row = await _capture(failed.id)
    assert timed_row.state == TriggerCaptureState.TIMED_OUT.value
    assert timed_row.end_reason == capture.END_REASON_TIMED_OUT
    assert failed_row.state == TriggerCaptureState.FAILED.value
    assert failed_row.end_reason == TriggerReason.NEEDS_RECONNECT.value
    assert (await _capture(kept.id)).state == TriggerCaptureState.LISTENING.value


async def test_an_expired_window_past_the_pass_limit_still_times_out(make_trigger) -> None:
    """An expired window the timeout pass had no room for waits for the next pass.

    The stopped-trigger pass would otherwise record it as ``failed``, although
    reads already show it as ``timed_out``.
    """
    first = await make_trigger(**WEBHOOK)
    second = await make_trigger(**{**WEBHOOK, "node_id": "WebhookTrigger-def34"})
    windows = [(await _start(first))[0], (await _start(second))[0]]
    for window in windows:
        await _set_capture(window.id, expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
    await _set_trigger(first, state=TriggerState.PAUSED.value)
    await _set_trigger(second, state=TriggerState.PAUSED.value)

    assert await capture.end_stale_captures(limit=1) == 1
    assert await capture.end_stale_captures(limit=1) == 1

    for window in windows:
        ended = await _capture(window.id)
        assert ended.state == TriggerCaptureState.TIMED_OUT.value
        assert ended.end_reason == capture.END_REASON_TIMED_OUT


async def test_the_source_maintenance_pass_ends_stale_windows(make_trigger) -> None:
    trigger_id = await make_trigger(**WEBHOOK)
    started, _ = await _start(trigger_id)
    await _set_capture(started.id, expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))

    await dispatcher.TriggerDispatcher().source_tick()

    assert (await _capture(started.id)).state == TriggerCaptureState.TIMED_OUT.value


async def test_latest_lookups_batch_captures_and_samples(make_trigger, fake_background_service) -> None:  # noqa: ARG001
    sampled = await make_trigger(**WEBHOOK)
    listening = await make_trigger(**{**WEBHOOK, "node_id": "WebhookTrigger-def34"})
    never = await make_trigger(**{**WEBHOOK, "node_id": "WebhookTrigger-ghi56"})
    first, _ = await _start(sampled)
    event_id = await _append(sampled, "delivery")
    assert await dispatcher.run_once(owner="capture") == 1
    # Listening again keeps the earlier sample until a new one arrives.
    second, _ = await _start(sampled)
    open_one, _ = await _start(listening)

    async with session_scope() as session:
        captures = await capture.latest_captures(session, [sampled, listening, never])
        samples = await capture.latest_samples(session, [sampled, listening, never])

    assert first.id != second.id
    assert captures[sampled].id == second.id
    assert captures[listening].id == open_one.id
    assert never not in captures
    assert samples == {sampled: event_id}


async def test_a_tie_on_start_goes_to_the_window_that_ended_last(make_trigger) -> None:
    """SQLite stores ``started_at`` to the second, so two windows can tie on it.

    The capture and the sample lookups both pick the window that ended last,
    whatever order the database returns the tied rows in, so a trigger read
    never pairs the newest capture with an older window's sample.
    """
    trigger_id = await make_trigger(**WEBHOOK)
    tied_start = datetime.now(timezone.utc).replace(microsecond=0)
    newer_end = tied_start + timedelta(seconds=2)
    older_end = tied_start + timedelta(seconds=1)
    newer_event = await _append(trigger_id, "newer", state=TriggerEventState.COMPLETED)
    older_event = await _append(trigger_id, "older", state=TriggerEventState.COMPLETED)
    async with session_scope() as session:
        # The window that ended last is written first, so a lookup that keeps
        # whichever tied row comes back last picks the wrong one.
        newer = TriggerCapture(
            trigger_id=trigger_id,
            mode="observe",
            state=TriggerCaptureState.CAPTURED.value,
            started_at=tied_start,
            expires_at=tied_start + timedelta(minutes=5),
            ended_at=newer_end,
            event_id=newer_event,
        )
        session.add(newer)
        await session.flush()
        session.add(
            TriggerCapture(
                trigger_id=trigger_id,
                mode="observe",
                state=TriggerCaptureState.CAPTURED.value,
                started_at=tied_start,
                expires_at=tied_start + timedelta(minutes=5),
                ended_at=older_end,
                event_id=older_event,
            )
        )
        newer_id = newer.id

    async with session_scope() as session:
        captures = await capture.latest_captures(session, [trigger_id])
        samples = await capture.latest_samples(session, [trigger_id])

    assert captures[trigger_id].id == newer_id
    assert samples == {trigger_id: newer_event}


async def test_a_sample_whose_ledger_row_is_gone_is_not_reported(make_trigger, fake_background_service) -> None:  # noqa: ARG001
    trigger_id = await make_trigger(**WEBHOOK)
    started, _ = await _start(trigger_id)
    event_id = await _append(trigger_id, "delivery")
    assert await dispatcher.run_once(owner="capture") == 1
    async with session_scope() as session:
        await session.exec(
            update(TriggerEvent).where(TriggerEvent.id == event_id).values(state=TriggerEventState.COMPLETED.value)
        )
    long_ago = datetime.now(timezone.utc) + timedelta(days=31)

    async with session_scope() as session:
        await ledger.purge_events(session, retention_days=30, now=long_ago)

    async with session_scope() as session:
        assert await session.get(TriggerEvent, event_id) is None
        assert await session.get(TriggerCapture, started.id) is None
        assert await capture.latest_samples(session, [trigger_id]) == {}


async def test_purging_a_sample_clears_the_capture_that_kept_it(make_trigger, fake_background_service) -> None:  # noqa: ARG001
    """A capture outlives an older sample when it ended inside the retention window.

    SQLite does not enforce ``ON DELETE SET NULL``, so the purge clears the
    reference itself. Otherwise ``GET /capture`` would offer an id that the
    event route answers with 404.
    """
    trigger_id = await make_trigger(**WEBHOOK)
    started, _ = await _start(trigger_id)
    event_id = await _append(trigger_id, "delivery")
    assert await dispatcher.run_once(owner="capture") == 1
    assert (await _capture(started.id)).event_id == event_id
    now = datetime.now(timezone.utc)
    async with session_scope() as session:
        await session.exec(
            update(TriggerEvent)
            .where(TriggerEvent.id == event_id)
            .values(state=TriggerEventState.COMPLETED.value, created_at=now - timedelta(days=31))
        )

    async with session_scope() as session:
        assert await ledger.purge_events(session, retention_days=30, now=now) == 1

    kept = await _capture(started.id)
    assert kept.state == TriggerCaptureState.CAPTURED.value
    assert kept.event_id is None


async def test_purge_keeps_open_and_recent_captures(make_trigger) -> None:
    trigger_id = await make_trigger(**WEBHOOK)
    ended, _ = await _start(trigger_id)
    async with session_scope() as session:
        await capture.cancel_capture(session, trigger_id=trigger_id)
    open_one, _ = await _start(trigger_id)
    later = datetime.now(timezone.utc) + timedelta(days=31)

    async with session_scope() as session:
        await ledger.purge_events(session, retention_days=60, now=later)
    assert (await _capture(ended.id)).state == TriggerCaptureState.CANCELED.value

    async with session_scope() as session:
        await ledger.purge_events(session, retention_days=30, now=later)
    async with session_scope() as session:
        assert await session.get(TriggerCapture, ended.id) is None
    assert (await _capture(open_one.id)).state == TriggerCaptureState.LISTENING.value


async def test_deleting_a_trigger_deletes_its_captures(make_trigger, fake_background_service) -> None:  # noqa: ARG001
    trigger_id = await make_trigger(**WEBHOOK)
    started, _ = await _start(trigger_id)
    await _append(trigger_id, "delivery")
    assert await dispatcher.run_once(owner="capture") == 1
    reopened, _ = await _start(trigger_id)

    async with session_scope() as session:
        await delete_triggers(session, trigger_ids=[trigger_id])

    async with session_scope() as session:
        assert await session.get(TriggerCapture, started.id) is None
        assert await session.get(TriggerCapture, reopened.id) is None
        assert await session.get(Trigger, trigger_id) is None


async def test_deleting_a_trigger_removes_its_ledger_rows_before_its_captures(
    make_trigger,
    fake_background_service,  # noqa: ARG001
) -> None:
    """Deletion locks rows in the dispatcher's order: the event, then the window.

    A dispatch holds its event's row lock when it fills the open window. A
    deletion that locked the window first and then waited on that event would
    deadlock with it on PostgreSQL, and the database would abort one of them.
    """
    from langflow.services.deps import get_db_service
    from sqlalchemy import event as sa_event

    trigger_id = await make_trigger(**WEBHOOK)
    await _start(trigger_id)
    await _append(trigger_id, "delivery")
    assert await dispatcher.run_once(owner="capture") == 1
    reopened, _ = await _start(trigger_id)
    engine = get_db_service().engine.sync_engine
    deletes: list[str] = []
    this_task = asyncio.current_task()

    def record(_connection, _cursor, statement, _parameters, _context, _many):
        text = statement.lstrip().upper()
        if asyncio.current_task() is this_task and text.startswith("DELETE FROM"):
            deletes.append(text.split()[2].strip('"'))

    sa_event.listen(engine, "before_cursor_execute", record)
    try:
        async with session_scope() as session:
            await delete_triggers(session, trigger_ids=[trigger_id])
    finally:
        sa_event.remove(engine, "before_cursor_execute", record)

    assert deletes.index("TRIGGER_EVENT") < deletes.index("TRIGGER_CAPTURE") < deletes.index("TRIGGER")
    async with session_scope() as session:
        assert await session.get(TriggerCapture, reopened.id) is None
        assert (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger_id))).first() is None


async def test_a_failing_claim_never_undoes_the_dispatch(make_trigger, fake_background_service, monkeypatch) -> None:
    """The claim's savepoint rolls back its own write and keeps the dispatch accounting."""
    trigger_id = await make_trigger(**WEBHOOK)
    started, _ = await _start(trigger_id)
    event_id = await _append(trigger_id, "delivery")

    async def explode(session, window, **_kwargs):
        await session.exec(update(TriggerCapture).where(TriggerCapture.id == window.id).values(state="captured"))
        msg = "capture store unavailable"
        raise RuntimeError(msg)

    monkeypatch.setattr(capture, "fill_window", explode)

    assert await dispatcher.run_once(owner="capture") == 1

    assert len(fake_background_service.submits) == 1
    async with session_scope() as session:
        event = await session.get(TriggerEvent, event_id)
        assert event.state == TriggerEventState.DISPATCHED.value
    assert (await _capture(started.id)).state == TriggerCaptureState.LISTENING.value


async def test_with_no_window_open_the_hook_adds_one_read(make_trigger, fake_background_service, monkeypatch) -> None:
    """The common case costs one indexed read and no savepoint, even while another trigger listens."""
    from langflow.services.deps import get_db_service
    from sqlalchemy import event as sa_event

    trigger_id = await make_trigger(**WEBHOOK, concurrency_limit=5)
    listening = await make_trigger(**{**WEBHOOK, "node_id": "WebhookTrigger-other"})
    window, _ = await _start(listening)
    engine = get_db_service().engine.sync_engine
    real_hook = dispatcher._capture_windows

    async def no_hook(_session, *, trigger, event):  # noqa: ARG001
        return capture.NO_WINDOWS

    async def dispatch_one(dedupe_key: str, hook) -> list[str]:
        await _append(trigger_id, dedupe_key)
        statements: list[str] = []
        this_dispatch = asyncio.current_task()

        def record(_connection, _cursor, statement, _parameters, _context, _many):
            # Other tasks share the engine, such as the app's background writers.
            # Count only what this dispatch runs.
            if asyncio.current_task() is this_dispatch:
                statements.append(statement.lstrip().upper())

        monkeypatch.setattr(dispatcher, "_capture_windows", hook)
        sa_event.listen(engine, "before_cursor_execute", record)
        try:
            assert await dispatcher.run_once(owner="capture") == 1
        finally:
            sa_event.remove(engine, "before_cursor_execute", record)
        return statements

    await dispatch_one("warm-up", no_hook)
    without_hook = await dispatch_one("without-hook", no_hook)
    with_hook = await dispatch_one("with-hook", real_hook)

    added = [statement for statement in with_hook if "TRIGGER_CAPTURE" in statement]
    extra = len(with_hook) - len(without_hook)
    assert extra == 1
    assert len(added) == 1
    assert added[0].startswith("SELECT")

    def savepoints(statements: list[str]) -> int:
        return sum(statement.startswith("SAVEPOINT") for statement in statements)

    assert savepoints(with_hook) == savepoints(without_hook)
    assert len(fake_background_service.submits) == 3
    assert (await _capture(window.id)).state == TriggerCaptureState.LISTENING.value
