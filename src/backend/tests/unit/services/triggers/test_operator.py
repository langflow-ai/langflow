"""Operator actions preserve owner intent and commit their audit atomically."""

from datetime import datetime, timezone

import pytest
from langflow.services.database.models.auth import AuthzAuditLog
from langflow.services.database.models.trigger.model import Trigger, TriggerEvent
from langflow.services.database.models.trigger.schemas import TriggerBulkRequest
from langflow.services.deps import get_settings_service, get_trigger_service, session_scope
from langflow.services.triggers import operator
from langflow.services.triggers.constants import AUDIT_ADMIN_PAUSE, AUDIT_ADMIN_RESUME
from sqlmodel import select

pytestmark = pytest.mark.no_blockbuster

SCHEDULE = {"cron": "0 8 * * 1-5", "timezone": "UTC"}


@pytest.mark.parametrize(
    ("initial_state", "admin_action", "owner_action", "expected_state"),
    [
        ("active", "pause", "disable", "paused"),
        ("paused", "resume", "disable", "paused"),
        ("active", "pause", "enable", "active"),
        ("paused", "resume", "enable", "active"),
    ],
)
async def test_owner_action_refreshes_state_after_an_operator_change(
    make_trigger, trigger_owner, initial_state, admin_action, owner_action, expected_state
) -> None:
    trigger_id = await make_trigger(
        config=SCHEDULE,
        state=initial_state,
        admin_paused_at=datetime.now(timezone.utc) if initial_state == "paused" else None,
    )
    service = get_trigger_service()
    request = TriggerBulkRequest(trigger_ids=[trigger_id])
    async with session_scope() as owner_session:
        stale_row = await service.get(owner_session, trigger_id)
        async with session_scope() as admin_session:
            result = await getattr(operator, f"bulk_{admin_action}")(
                admin_session, service, request=request, actor_id=trigger_owner
            )
            assert result.changed == [trigger_id]
        await getattr(service, owner_action)(owner_session, row=stale_row)

    async with session_scope() as session:
        row = await service.get(session, trigger_id)
        assert row.state == expected_state
        assert row.admin_paused_at is None
        result = await operator.bulk_resume(session, service, request=request, actor_id=trigger_owner)
        assert result.unchanged == [trigger_id], "an owner's pause must never be re-armed by the operator"


async def test_a_kind_selects_the_core_triggers_that_have_no_provider(make_trigger, trigger_owner) -> None:
    schedule_id = await make_trigger(config=SCHEDULE)
    webhook_id = await make_trigger(kind="inbound_webhook", config={})
    async with session_scope() as session:
        result = await operator.bulk_pause(
            session, get_trigger_service(), request=TriggerBulkRequest(kind="schedule"), actor_id=trigger_owner
        )
    assert schedule_id in result.changed
    assert webhook_id not in {*result.changed, *result.unchanged}


async def test_pause_leaves_a_run_once_schedule_that_already_ran(make_trigger, trigger_owner) -> None:
    """Nothing is left to stop, and the resume that follows could not arm it again."""
    passed = {"run_at": "2020-01-01T08:00", "timezone": "UTC"}
    ran = await make_trigger(config=passed, next_fire_at=None)
    due = await make_trigger(config=passed, next_fire_at=datetime(2020, 1, 1, 8, tzinfo=timezone.utc))
    upcoming = await make_trigger(config={"run_at": "2999-01-01T08:00", "timezone": "UTC"}, next_fire_at=None)
    queued = await make_trigger(config=passed, next_fire_at=None)
    claimed = await make_trigger(config=passed, next_fire_at=None)
    async with session_scope() as session:
        for trigger_id, state in ((ran, "completed"), (queued, "pending"), (claimed, "claimed")):
            session.add(TriggerEvent(trigger_id=trigger_id, dedupe_key="tick", state=state, attempt=0))
    async with session_scope() as session:
        result = await operator.bulk_pause(
            session,
            get_trigger_service(),
            request=TriggerBulkRequest(trigger_ids=[ran, due, upcoming, queued, claimed]),
            actor_id=trigger_owner,
        )
    assert result.unchanged == [ran]
    assert set(result.changed) == {due, upcoming, queued, claimed}
    assert result.failed == []


async def test_resume_leaves_an_owner_pause_unchanged_after_its_connection_is_removed(make_trigger, trigger_owner):
    trigger_id = await make_trigger(
        kind="github.issue",
        provider="github",
        config={"connection": "github/removed"},
        connection_id=None,
        state="paused",
        admin_paused_at=None,
        last_error="owner-selected-pause",
    )
    async with session_scope() as session:
        result = await operator.bulk_resume(
            session,
            get_trigger_service(),
            request=TriggerBulkRequest(trigger_ids=[trigger_id]),
            actor_id=trigger_owner,
        )
        assert result.matched == 1
        assert result.unchanged == [trigger_id]
        assert result.failed == []
        assert result.changed == []
    async with session_scope() as session:
        row = await session.get(Trigger, trigger_id)
        assert (row.state, row.admin_paused_at, row.last_error) == ("paused", None, "owner-selected-pause")
        assert not (await session.exec(select(AuthzAuditLog).where(AuthzAuditLog.resource_id == trigger_id))).all()


@pytest.mark.parametrize(("enabled", "durable"), [(False, False), (True, False), (True, True)])
async def test_operator_changes_always_commit_their_audit(make_trigger, trigger_owner, monkeypatch, enabled, durable):
    trigger_id = await make_trigger(config=SCHEDULE)
    settings = get_settings_service().auth_settings
    monkeypatch.setattr(settings, "AUTHZ_AUDIT_ENABLED", enabled)
    monkeypatch.setattr(settings, "AUTHZ_AUDIT_DURABLE", durable)
    request = TriggerBulkRequest(trigger_ids=[trigger_id])
    service = get_trigger_service()
    for action in (operator.bulk_pause, operator.bulk_resume):
        async with session_scope() as session:
            result = await action(session, service, request=request, actor_id=trigger_owner)
            assert result.changed == [trigger_id]
            assert result.failed == []

    async with session_scope() as session:
        logs = (await session.exec(select(AuthzAuditLog).where(AuthzAuditLog.resource_id == trigger_id))).all()
    assert {row.action for row in logs} == {AUDIT_ADMIN_PAUSE, AUDIT_ADMIN_RESUME}
    assert len(logs) == 2
    assert all(row.user_id == trigger_owner for row in logs)


async def test_refused_resume_audits_the_release(make_trigger, trigger_owner, monkeypatch):
    trigger_id = await make_trigger(
        state="paused", admin_paused_at=datetime.now(timezone.utc), config={"cron": "invalid", "timezone": "UTC"}
    )
    settings = get_settings_service().auth_settings
    monkeypatch.setattr(settings, "AUTHZ_AUDIT_ENABLED", True)
    monkeypatch.setattr(settings, "AUTHZ_AUDIT_DURABLE", True)
    async with session_scope() as session:
        result = await operator.bulk_resume(
            session, get_trigger_service(), request=TriggerBulkRequest(trigger_ids=[trigger_id]), actor_id=trigger_owner
        )
        assert [failure.trigger_id for failure in result.failed] == [trigger_id]

    async with session_scope() as session:
        row = await session.get(Trigger, trigger_id)
        assert (row.state, row.admin_paused_at) == ("paused", None)
        logs = (await session.exec(select(AuthzAuditLog).where(AuthzAuditLog.resource_id == trigger_id))).all()
    assert len(logs) == 1
    assert logs[0].user_id == trigger_owner
    assert logs[0].action == AUDIT_ADMIN_RESUME
    assert logs[0].details["outcome"] == "enable_refused"
    assert logs[0].details["reason"] == result.failed[0].detail


@pytest.mark.parametrize("refused_resume", [False, True])
@pytest.mark.parametrize("failure_type", [RuntimeError, ValueError])
async def test_audit_failure_rolls_back_the_change_and_continues(
    make_trigger, trigger_owner, monkeypatch, refused_resume, failure_type
):
    from langflow.services import deps

    broken = await make_trigger(
        state="paused" if refused_resume else "active",
        admin_paused_at=datetime.now(timezone.utc) if refused_resume else None,
        config={"cron": "invalid", "timezone": "UTC"} if refused_resume else SCHEDULE,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    healthy = await make_trigger(
        state="paused" if refused_resume else "active",
        admin_paused_at=datetime.now(timezone.utc) if refused_resume else None,
        config=SCHEDULE,
        created_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
    )
    authz = deps.get_authorization_service()
    real_stage = authz.stage_audit_events

    def fail_broken_audit(*, session, events):
        if any(isinstance(row, AuthzAuditLog) and row.resource_id == broken for row in session.new):
            msg = "simulated audit storage failure"
            raise failure_type(msg)
        real_stage(session=session, events=events)

    monkeypatch.setattr(authz, "stage_audit_events", fail_broken_audit)
    action = operator.bulk_resume if refused_resume else operator.bulk_pause
    async with session_scope() as session:
        result = await action(
            session,
            get_trigger_service(),
            request=TriggerBulkRequest(trigger_ids=[broken, healthy]),
            actor_id=trigger_owner,
        )
    assert result.changed == [healthy]
    assert [failure.trigger_id for failure in result.failed] == [broken]
    assert "simulated" not in result.failed[0].detail
    async with session_scope() as session:
        row = await session.get(Trigger, broken)
        assert row.state == ("paused" if refused_resume else "active")
        assert (row.admin_paused_at is not None) is refused_resume
        logs = (await session.exec(select(AuthzAuditLog).where(AuthzAuditLog.resource_id == broken))).all()
        assert logs == []
