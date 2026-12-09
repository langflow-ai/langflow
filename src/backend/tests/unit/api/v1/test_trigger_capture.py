"""The capture routes: listening for one real event on a trigger, over HTTP.

Starting and canceling need flow write, reading needs flow read, and a trigger
that cannot receive events refuses with the same reason code its badge shows.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import pytest
from langflow.services.database.models.auth import AuthzAuditLog
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.trigger.model import Trigger, TriggerCapture, TriggerEvent
from langflow.services.database.models.user.model import User
from langflow.services.deps import session_scope
from langflow.services.triggers import capture, ledger
from sqlmodel import select, update

if TYPE_CHECKING:
    from httpx import AsyncClient

pytestmark = pytest.mark.no_blockbuster


async def _flow(owner_id: UUID) -> UUID:
    async with session_scope() as session:
        flow = Flow(name=f"flow-{uuid4().hex[:6]}", user_id=owner_id)
        session.add(flow)
        await session.flush()
        return flow.id


async def _trigger(flow_id: UUID, owner_id: UUID, *, state: str = "active", **fields) -> UUID:
    fields.setdefault("kind", "inbound_webhook")
    fields.setdefault("config", {})
    async with session_scope() as session:
        row = Trigger(
            flow_id=flow_id,
            user_id=owner_id,
            name=f"trigger-{uuid4().hex[:6]}",
            provider_state={},
            state=state,
            concurrency_limit=1,
            max_attempts=5,
            **fields,
        )
        session.add(row)
        await session.flush()
        return row.id


async def _event(trigger_id: UUID, dedupe_key: str = "delivery") -> UUID:
    async with session_scope() as session:
        event, _ = await ledger.append_event(
            session, trigger_id=trigger_id, dedupe_key=dedupe_key, payload={"issue": {"title": "Printer on fire"}}
        )
        return event.id


async def _claim(trigger_id: UUID, event_id: UUID) -> None:
    """Fill the open window as the dispatcher does once it has submitted the run."""
    async with session_scope() as session:
        trigger = await session.get(Trigger, trigger_id)
        event = await session.get(TriggerEvent, event_id)
        assert await capture.claim_dispatched_event(session, trigger=trigger, event=event) is True


async def _audits(trigger_id: UUID) -> list[str]:
    async with session_scope() as session:
        rows = (await session.exec(select(AuthzAuditLog).where(AuthzAuditLog.resource_id == trigger_id))).all()
        return sorted(row.action for row in rows if (row.details or {}).get("event") == "mutation")


async def test_listen_capture_and_read_the_sample(
    client: AsyncClient, logged_in_headers: dict[str, str], active_user
) -> None:
    trigger_id = await _trigger(await _flow(active_user.id), active_user.id)
    url = f"api/v1/triggers/{trigger_id}"

    assert (await client.get(f"{url}/capture", headers=logged_in_headers)).status_code == 404

    started = await client.post(f"{url}/capture", json={"timeout_s": 120}, headers=logged_in_headers)
    assert started.status_code == 201, started.text
    body = started.json()
    assert body["state"] == "listening"
    assert body["mode"] == "observe"
    assert body["started_by_user_id"] == str(active_user.id)
    expires_at = datetime.fromisoformat(body["expires_at"])
    assert timedelta(seconds=100) < expires_at - datetime.now(timezone.utc) <= timedelta(seconds=120)

    again = await client.post(f"{url}/capture", headers=logged_in_headers)
    assert again.status_code == 200, again.text
    assert again.json()["id"] == body["id"]

    listening = (await client.get(url, headers=logged_in_headers)).json()
    assert listening["capture"]["state"] == "listening"
    assert "stop_listening" in listening["allowed_actions"]
    assert "listen" not in listening["allowed_actions"]
    assert listening["sample_event_id"] is None

    event_id = await _event(trigger_id)
    await _claim(trigger_id, event_id)

    detail = await client.get(f"{url}/capture", headers=logged_in_headers)
    assert detail.status_code == 200, detail.text
    detail = detail.json()
    assert detail["state"] == "captured"
    assert detail["event_id"] == str(event_id)
    assert detail["event"]["id"] == str(event_id)
    assert detail["event"]["payload"] == {"issue": {"title": "Printer on fire"}}

    read = (await client.get(url, headers=logged_in_headers)).json()
    assert read["capture"]["state"] == "captured"
    assert read["sample_event_id"] == str(event_id)
    assert "listen" in read["allowed_actions"]
    listed = {row["id"]: row for row in (await client.get("api/v1/triggers", headers=logged_in_headers)).json()}
    assert listed[str(trigger_id)]["sample_event_id"] == str(event_id)

    single = await client.get(f"{url}/events/{event_id}", headers=logged_in_headers)
    assert single.status_code == 200, single.text
    assert single.json()["payload"] == {"issue": {"title": "Printer on fire"}}

    # Only the start that opened a window is audited.
    assert await _audits(trigger_id) == ["trigger:listen_start"]


async def test_cancel_is_idempotent_and_audited_once(
    client: AsyncClient, logged_in_headers: dict[str, str], active_user
) -> None:
    trigger_id = await _trigger(await _flow(active_user.id), active_user.id)
    url = f"api/v1/triggers/{trigger_id}/capture"

    assert (await client.delete(url, headers=logged_in_headers)).status_code == 204
    started = (await client.post(url, headers=logged_in_headers)).json()
    assert (await client.delete(url, headers=logged_in_headers)).status_code == 204
    assert (await client.delete(url, headers=logged_in_headers)).status_code == 204

    ended = (await client.get(url, headers=logged_in_headers)).json()
    assert ended["id"] == started["id"]
    assert ended["state"] == "canceled"
    assert ended["end_reason"] == "canceled"
    assert await _audits(trigger_id) == ["trigger:listen_cancel", "trigger:listen_start"]


async def test_an_expired_window_reads_as_timed_out(
    client: AsyncClient, logged_in_headers: dict[str, str], active_user
) -> None:
    trigger_id = await _trigger(await _flow(active_user.id), active_user.id)
    url = f"api/v1/triggers/{trigger_id}"
    started = (await client.post(f"{url}/capture", headers=logged_in_headers)).json()
    async with session_scope() as session:
        await session.exec(
            update(TriggerCapture)
            .where(TriggerCapture.id == UUID(started["id"]))
            .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        )

    shown = (await client.get(f"{url}/capture", headers=logged_in_headers)).json()
    assert shown["state"] == "timed_out"
    assert shown["end_reason"] == "timed_out"
    read = (await client.get(url, headers=logged_in_headers)).json()
    assert read["capture"]["state"] == "timed_out"
    assert "listen" in read["allowed_actions"]

    # Listening again replaces the expired window with a new one.
    restarted = await client.post(f"{url}/capture", headers=logged_in_headers)
    assert restarted.status_code == 201, restarted.text
    assert restarted.json()["id"] != started["id"]


async def test_a_failed_audit_leaves_no_window_open(
    client: AsyncClient, logged_in_headers: dict[str, str], active_user, monkeypatch
) -> None:
    """The window and its audit row commit together, or neither does."""
    from langflow.services.authorization import audit

    trigger_id = await _trigger(await _flow(active_user.id), active_user.id)

    def fail_audit(**kwargs):
        if kwargs.get("required"):
            message = "database-private-detail"
            raise ValueError(message)
        return False

    monkeypatch.setattr(audit, "stage_audit_decision", fail_audit)
    with pytest.raises(audit.AuditPersistenceError):
        await client.post(f"api/v1/triggers/{trigger_id}/capture", headers=logged_in_headers)

    async with session_scope() as session:
        rows = (await session.exec(select(TriggerCapture).where(TriggerCapture.trigger_id == trigger_id))).all()
    assert rows == []


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        pytest.param(
            {"kind": "schedule", "config": {"cron": "0 8 * * 1-5", "timezone": "UTC"}},
            "listen_unsupported",
            id="schedule",
        ),
        pytest.param({"state": "pending", "last_error": "bad"}, "config_invalid", id="config-invalid"),
        pytest.param({"state": "needs_reconnect"}, "needs_reconnect", id="needs-reconnect"),
        pytest.param({"state": "dead"}, "dead", id="dead"),
        pytest.param(
            {"state": "paused", "admin_paused_at": datetime.now(timezone.utc)}, "paused_by_admin", id="paused-by-admin"
        ),
    ],
)
async def test_a_trigger_that_cannot_listen_says_why(
    client: AsyncClient, logged_in_headers: dict[str, str], active_user, fields, code
) -> None:
    trigger_id = await _trigger(await _flow(active_user.id), active_user.id, **fields)

    refused = await client.post(f"api/v1/triggers/{trigger_id}/capture", headers=logged_in_headers)

    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == code
    assert refused.json()["detail"]["message"]
    assert await _audits(trigger_id) == []


async def _audit_details(trigger_id: UUID, action: str) -> dict:
    async with session_scope() as session:
        rows = (await session.exec(select(AuthzAuditLog).where(AuthzAuditLog.resource_id == trigger_id))).all()
        return next(row.details for row in rows if row.action == action)


async def test_listening_on_a_paused_trigger_arms_it_until_canceled(
    client: AsyncClient, logged_in_headers: dict[str, str], active_user
) -> None:
    trigger_id = await _trigger(await _flow(active_user.id), active_user.id, state="paused")
    url = f"api/v1/triggers/{trigger_id}"

    before = (await client.get(url, headers=logged_in_headers)).json()
    assert before["reason"] == "paused"
    assert "listen" in before["allowed_actions"]

    started = await client.post(f"{url}/capture", headers=logged_in_headers)
    assert started.status_code == 201, started.text
    assert started.json()["mode"] == "sample_only"

    armed = (await client.get(url, headers=logged_in_headers)).json()
    assert armed["state"] == "active"
    assert armed["reason"] == "listening_for_sample"
    assert "resume" in armed["allowed_actions"]
    assert "stop_listening" in armed["allowed_actions"]
    assert "pause" not in armed["allowed_actions"]
    assert "pause" not in armed["blocked_actions"]
    details = await _audit_details(trigger_id, "trigger:listen_start")
    assert details["mode"] == "sample_only"
    assert details["restore_state"] == "paused"

    assert (await client.delete(f"{url}/capture", headers=logged_in_headers)).status_code == 204

    restored = (await client.get(url, headers=logged_in_headers)).json()
    assert restored["state"] == "paused"
    assert restored["reason"] == "paused"
    assert "listen" in restored["allowed_actions"]
    assert restored["capture"]["state"] == "canceled"
    assert await _audits(trigger_id) == ["trigger:listen_cancel", "trigger:listen_start"]


async def test_canceling_after_the_window_ended_still_puts_the_trigger_back(
    client: AsyncClient, logged_in_headers: dict[str, str], active_user
) -> None:
    """Stop listening is idempotent, and it also disarms a window that ended before the maintenance pass ran."""
    trigger_id = await _trigger(await _flow(active_user.id), active_user.id, state="pending")
    url = f"api/v1/triggers/{trigger_id}"
    started = (await client.post(f"{url}/capture", headers=logged_in_headers)).json()
    async with session_scope() as session:
        await session.exec(
            update(TriggerCapture)
            .where(TriggerCapture.id == UUID(started["id"]))
            .values(state="captured", ended_at=datetime.now(timezone.utc))
        )
    assert (await client.get(url, headers=logged_in_headers)).json()["reason"] == "listening_for_sample"

    assert (await client.delete(f"{url}/capture", headers=logged_in_headers)).status_code == 204

    assert (await client.get(url, headers=logged_in_headers)).json()["state"] == "pending"
    # Nothing was canceled, so only the start is audited.
    assert await _audits(trigger_id) == ["trigger:listen_start"]


async def test_turning_on_a_trigger_listening_for_a_sample_keeps_the_window(
    client: AsyncClient, logged_in_headers: dict[str, str], active_user
) -> None:
    trigger_id = await _trigger(await _flow(active_user.id), active_user.id, state="paused")
    url = f"api/v1/triggers/{trigger_id}"
    assert (await client.post(f"{url}/capture", headers=logged_in_headers)).status_code == 201

    enabled = await client.post(f"{url}/enable", headers=logged_in_headers)
    assert enabled.status_code == 200, enabled.text

    read = enabled.json()
    assert read["state"] == "active"
    assert read["reason"] is None
    assert read["capture"]["state"] == "listening"
    assert read["capture"]["mode"] == "observe"
    assert "pause" in read["allowed_actions"]
    assert (await client.delete(f"{url}/capture", headers=logged_in_headers)).status_code == 204
    assert (await client.get(url, headers=logged_in_headers)).json()["state"] == "active"


async def _left_as_it_was(trigger_id: UUID, state: str) -> None:
    """A refused start changes nothing: the trigger keeps its state and no window opens."""
    async with session_scope() as session:
        assert (await session.get(Trigger, trigger_id)).state == state
        assert (
            await session.exec(select(TriggerCapture).where(TriggerCapture.trigger_id == trigger_id))
        ).first() is None
    assert "trigger:listen_start" not in await _audits(trigger_id)


async def test_a_policy_denial_refuses_listening_as_it_refuses_enable(
    client: AsyncClient, logged_in_headers: dict[str, str], active_user, monkeypatch
) -> None:
    """403 with the enable route's code, and a durable denial even with the optional audit off."""
    from langflow.services.deps import get_settings_service
    from lfx.services.policy_bundle import PolicyBundleService, PolicyBundleSnapshot

    bundle = PolicyBundleService()
    bundle.publish(PolicyBundleSnapshot(revision=2, approved_trigger_kinds=frozenset()))
    monkeypatch.setattr("lfx.services.deps.get_policy_bundle_service", lambda: bundle)
    monkeypatch.setattr(get_settings_service().auth_settings, "AUTHZ_AUDIT_ENABLED", False)
    trigger_id = await _trigger(await _flow(active_user.id), active_user.id, state="paused")

    refused = await client.post(f"api/v1/triggers/{trigger_id}/capture", headers=logged_in_headers)

    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["code"] == "policy_blocked"
    await _left_as_it_was(trigger_id, "paused")
    async with session_scope() as session:
        denials = (
            await session.exec(
                select(AuthzAuditLog).where(
                    AuthzAuditLog.resource_id == trigger_id, AuthzAuditLog.action == "trigger:policy_denied"
                )
            )
        ).all()
    assert len(denials) == 1
    assert denials[0].result == "deny"
    assert denials[0].details["purpose"] == "enable"
    assert denials[0].user_id == active_user.id


async def test_a_provider_ceiling_refuses_listening_and_names_the_integration(
    client: AsyncClient, logged_in_headers: dict[str, str], active_user, monkeypatch
) -> None:
    from lfx.services.policy_bundle import PolicyBundleService, PolicyBundleSnapshot

    bundle = PolicyBundleService()
    bundle.publish(
        PolicyBundleSnapshot(
            revision=2,
            approved_trigger_kinds=frozenset({"google.calendar"}),
            approved_integration_provider_ids=frozenset({"slack"}),
        )
    )
    monkeypatch.setattr("lfx.services.deps.get_policy_bundle_service", lambda: bundle)
    trigger_id = await _trigger(
        await _flow(active_user.id), active_user.id, state="paused", kind="google.calendar", provider="google"
    )

    refused = await client.post(f"api/v1/triggers/{trigger_id}/capture", headers=logged_in_headers)

    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"] == {
        "code": "governance_blocked",
        "message": "The 'google' integration is not available: it is outside the approved "
        "integration set. Ask an administrator to approve it.",
    }
    await _left_as_it_was(trigger_id, "paused")


async def test_an_integration_policy_block_while_arming_answers_as_enable_does(
    client: AsyncClient, logged_in_headers: dict[str, str], active_user, monkeypatch
) -> None:
    """A blocked connection action surfaces with its own error code, the shape ``/enable`` answers with."""
    from langflow.services.triggers.service import TriggerService
    from lfx.integrations.errors import IntegrationPolicyBlockedError

    async def blocked(self, session, *, row):  # noqa: ARG001
        raise IntegrationPolicyBlockedError(provider="slack")

    monkeypatch.setattr(TriggerService, "enable", blocked)
    trigger_id = await _trigger(await _flow(active_user.id), active_user.id, state="paused")

    refused = await client.post(f"api/v1/triggers/{trigger_id}/capture", headers=logged_in_headers)

    assert refused.status_code == 403, refused.text
    detail = refused.json()["detail"]
    assert detail["error_code"] == IntegrationPolicyBlockedError.code
    assert detail["provider"] == "slack"
    assert detail["hint"]
    await _left_as_it_was(trigger_id, "paused")


async def test_a_subscription_that_fails_after_arming_returns_the_trigger(
    client: AsyncClient, logged_in_headers: dict[str, str], active_user, monkeypatch
) -> None:
    """A push source subscribes after the commit; when that fails, the owner's state comes back."""
    from langflow.services.triggers.service import TriggerService

    async def fail_to_subscribe(self, session, *, row):  # noqa: ARG001
        await session.commit()
        async with session_scope() as other:
            stored = await other.get(Trigger, row.id)
            stored.state = "error"
            stored.last_error = "Source activation failed: the provider refused the subscription."
            other.add(stored)
        msg = "Source activation failed: the provider refused the subscription."
        raise ValueError(msg)

    monkeypatch.setattr(TriggerService, "activate_push_source", fail_to_subscribe)
    trigger_id = await _trigger(await _flow(active_user.id), active_user.id, state="paused")
    url = f"api/v1/triggers/{trigger_id}"

    refused = await client.post(f"{url}/capture", headers=logged_in_headers)

    assert refused.status_code == 409, refused.text
    assert "refused the subscription" in refused.json()["detail"]["message"]
    read = (await client.get(url, headers=logged_in_headers)).json()
    assert read["state"] == "paused"
    assert read["last_error"] is None
    assert read["capture"]["state"] == "failed"
    assert read["capture"]["end_reason"] == "error"


async def test_a_listener_trigger_with_no_listener_cannot_listen(
    client: AsyncClient, logged_in_headers: dict[str, str], active_user, monkeypatch
) -> None:
    """The window could only time out, so the start is refused and the badge says why."""
    from langflow.services.database.models.connection.model import Connection
    from langflow.services.deps import get_settings_service
    from langflow.services.triggers.constants import MECHANISM_SLACK_SOCKET_MODE

    monkeypatch.setattr(get_settings_service().settings, "listeners_mode", "off")
    async with session_scope() as session:
        connection = Connection(
            provider_key="slack",
            name=f"conn_{uuid4().hex[:8]}",
            display_name="Slack",
            ownership_mode="user",
            owner_id=active_user.id,
            status="ready",
            allow_non_interactive=True,
        )
        session.add(connection)
        await session.flush()
        connection_id = connection.id
    trigger_id = await _trigger(
        await _flow(active_user.id),
        active_user.id,
        kind="slack.message",
        provider="slack",
        connection_id=connection_id,
        config={"mechanism_id": MECHANISM_SLACK_SOCKET_MODE},
    )

    refused = await client.post(f"api/v1/triggers/{trigger_id}/capture", headers=logged_in_headers)

    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "listener_unavailable"
    read = (await client.get(f"api/v1/triggers/{trigger_id}", headers=logged_in_headers)).json()
    assert read["blocked_actions"]["listen"] == "listener_unavailable"


async def test_the_timeout_is_bounded(client: AsyncClient, logged_in_headers: dict[str, str], active_user) -> None:
    trigger_id = await _trigger(await _flow(active_user.id), active_user.id)
    url = f"api/v1/triggers/{trigger_id}/capture"

    for timeout_s in (59, 1801):
        response = await client.post(url, json={"timeout_s": timeout_s}, headers=logged_in_headers)
        assert response.status_code == 422, response.text
    assert (await client.post(url, json={"mode": "sample_only"}, headers=logged_in_headers)).status_code == 422


async def test_a_single_event_is_addressed_through_its_own_trigger(
    client: AsyncClient, logged_in_headers: dict[str, str], active_user
) -> None:
    flow_id = await _flow(active_user.id)
    mine = await _trigger(flow_id, active_user.id)
    other = await _trigger(flow_id, active_user.id)
    event_id = await _event(other)

    wrong = await client.get(f"api/v1/triggers/{mine}/events/{event_id}", headers=logged_in_headers)
    right = await client.get(f"api/v1/triggers/{other}/events/{event_id}", headers=logged_in_headers)
    missing = await client.get(f"api/v1/triggers/{other}/events/{uuid4()}", headers=logged_in_headers)

    assert wrong.status_code == 404
    assert wrong.json()["detail"] == "Event not found"
    assert right.status_code == 200, right.text
    assert right.json()["id"] == str(event_id)
    assert missing.status_code == 404


@pytest.mark.parametrize(
    ("permissions", "read_status", "start_status", "cancel_status"),
    [
        pytest.param({"read"}, 200, 403, 403, id="reader"),
        pytest.param({"read", "execute"}, 200, 403, 403, id="executor"),
        pytest.param({"read", "write"}, 200, 200, 204, id="writer"),
        # The same split the other trigger routes make: each route checks its own action.
        pytest.param({"write"}, 404, 200, 204, id="write-without-read"),
        pytest.param(set(), 404, 404, 404, id="no-access"),
    ],
)
async def test_capture_routes_follow_flow_permissions(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
    active_user,
    monkeypatch,
    permissions,
    read_status,
    start_status,
    cancel_status,
) -> None:
    """Under an authorization plugin, listening follows flow write and reading follows flow read."""
    from langflow.services.authorization import fetch, guards
    from langflow.services.deps import get_settings_service

    async with session_scope() as session:
        owner = User(username=f"capture-owner-{uuid4().hex[:8]}", password=str(uuid4()), is_active=True)
        session.add(owner)
        await session.flush()
        owner_id = owner.id
    flow_id = await _flow(owner_id)
    trigger_id = await _trigger(flow_id, owner_id)
    event_id = await _event(trigger_id)
    async with session_scope() as session:
        opened, _ = await capture.start_capture(session, trigger_id=trigger_id, user_id=owner_id, timeout_s=600)
        opened_id = opened.id

    class FlowPermissions:
        async def supports_cross_user_fetch(self):
            return True

        async def is_enabled(self):
            return True

        async def enforce(self, *, user_id, domain, obj, act, context):  # noqa: ARG002
            assert user_id == active_user.id
            return obj == f"flow:{flow_id}" and act in permissions

    authz = FlowPermissions()
    monkeypatch.setattr(get_settings_service().auth_settings, "AUTHZ_ENABLED", True)
    monkeypatch.setattr(fetch, "get_authorization_service", lambda: authz)
    monkeypatch.setattr(guards, "get_authorization_service", lambda: authz)
    url = f"api/v1/triggers/{trigger_id}"

    read = await client.get(f"{url}/capture", headers=logged_in_headers)
    assert read.status_code == read_status, read.text
    single = await client.get(f"{url}/events/{event_id}", headers=logged_in_headers)
    assert single.status_code == read_status, single.text
    started = await client.post(f"{url}/capture", headers=logged_in_headers)
    assert started.status_code == start_status, started.text
    canceled = await client.delete(f"{url}/capture", headers=logged_in_headers)
    assert canceled.status_code == cancel_status, canceled.text

    async with session_scope() as session:
        stored = await session.get(TriggerCapture, opened_id)
        assert stored.state == ("canceled" if cancel_status == 204 else "listening")
    expected = ["trigger:listen_cancel"] if cancel_status == 204 else []
    assert await _audits(trigger_id) == expected
