"""Installed owner discovery and actual ingress ledger, dispatch and cleanup."""

import hashlib
import hmac
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import lfx_whatsapp
import pytest
from langflow.services.connection.service import DatabaseConnectionResolverService
from langflow.services.database.models.connection.model import Connection, ConnectionSecret
from langflow.services.database.models.connection.schemas import ConnectionCreate, ConnectionTokenRenewal
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.trigger.model import Trigger, TriggerCleanup, TriggerEvent
from langflow.services.database.models.user.model import User
from langflow.services.deps import get_settings_service, session_scope
from langflow.services.triggers import dispatcher, leases, ledger, source_cleanup, source_runtime
from langflow.services.triggers.cleanup import delete_triggers
from langflow.services.triggers.providers import registry
from langflow.services.triggers.providers.whatsapp.lifecycle import finish_pending_cleanup
from langflow.services.triggers.providers.whatsapp.provider import PROVIDER
from langflow.services.triggers.reconciliation import reconcile_flow_triggers
from langflow.services.triggers.service import TriggerService
from langflow.services.triggers.source_cleanup import run_cleanup_pass
from langflow.services.triggers.source_errors import SourceConfigurationError
from lfx.extension import bundle_registry, load_extension
from lfx.extension.bundle_registry import BundleRecord
from lfx.integrations.errors import ConnectionNotAuthorizedError, IntegrationPolicyBlockedError
from lfx.services.deps import get_integration_policy_service, get_policy_bundle_service
from lfx_whatsapp._messages import SERVER_CONFIGURATION_HINT
from sqlmodel import select

from .support import DEBUG, PHONES, operator
from .test_events import CONFIG, MESSAGE, SECRET, STATUS, payload

__all__ = ["operator"]
pytestmark = pytest.mark.no_blockbuster

#: The combined trigger saved by earlier releases.
LEGACY = "WhatsAppOnEventTriggerComponent"


@pytest.fixture
def installed(monkeypatch, client):  # noqa: ARG001
    loaded = load_extension(Path(lfx_whatsapp.__file__).parent, distribution="lfx-whatsapp")
    assert loaded.ok, loaded.errors
    owner = loaded.integrations[0]
    record = BundleRecord(
        bundle="whatsapp",
        extension_id="lfx-whatsapp",
        extension_version=owner.extension_version,
        slot="official",
        integrations=(owner,),
        components=tuple(
            SimpleNamespace(class_name=cap.component_ref) for cap in owner.capability_manifest.capabilities
        ),
    )
    monkeypatch.setattr(
        bundle_registry,
        "get_default_registry",
        lambda: SimpleNamespace(snapshot=lambda: {"whatsapp": record}, list_integrations=lambda: [owner]),
    )
    original = registry.metadata.entry_points
    monkeypatch.setattr(
        registry.metadata,
        "entry_points",
        lambda **kwargs: [
            SimpleNamespace(
                name="whatsapp", dist=SimpleNamespace(metadata={"Name": "lfx-whatsapp"}), load=lambda: PROVIDER
            )
        ]
        if kwargs.get("group") == registry.ENTRY_POINT_GROUP
        else original(**kwargs),
    )
    monkeypatch.setattr(registry, "_cache_key", None)
    monkeypatch.setattr(registry, "_cache_records", ())
    monkeypatch.setattr(registry, "_providers", {})
    monkeypatch.setenv("LANGFLOW_CONNECTION_OAUTH_CONTEXT", "self_managed")
    monkeypatch.setattr(get_settings_service().settings, "trigger_ingress_origin", "https://langflow.example")
    state = {"callback": None, "requests": []}

    def graph(request):
        state["requests"].append(request)
        if request.url.path.endswith("debug_token"):
            return httpx.Response(200, json=DEBUG)
        if request.url.path.endswith("phone_numbers"):
            return httpx.Response(200, json=PHONES)
        if request.url.path.endswith("subscribed_apps"):
            if request.method == "POST":
                state["callback"] = json.loads(request.content).get("override_callback_uri")
                return httpx.Response(200, json={"success": True})
            return httpx.Response(
                200,
                json={
                    "data": [{"whatsapp_business_api_data": {"id": "111"}, "override_callback_uri": state["callback"]}]
                },
            )
        pytest.fail("Unexpected provider request")

    monkeypatch.setattr("lfx_whatsapp._client.httpx.AsyncHTTPTransport", lambda **_kwargs: httpx.MockTransport(graph))
    return state


async def connection(owner_id, *, allow=True):
    async with session_scope() as session:
        owner = await session.get(User, owner_id)
        return await DatabaseConnectionResolverService().create(
            session,
            user=owner,
            payload=ConnectionCreate(
                provider_key="whatsapp",
                name="business",
                display_name="Business",
                executing_identity={"identity": "service"},
                allow_non_interactive=allow,
                credentials={"access_token": "synthetic-system-user-token"},
            ),
        )


async def reconcile(flow_id, owner_id, *, component=LEGACY, include_delivery=True, allowed_senders=None, **overrides):
    fields = {**CONFIG, **overrides}
    if allowed_senders is not None:
        fields["allowed_senders"] = allowed_senders
    if include_delivery:
        fields["delivery_mode"] = "push"
    data = {
        "nodes": [
            {
                "id": "whatsapp-source",
                "data": {
                    "type": f"ext:whatsapp:{component}@official",
                    "node": {"template": {name: {"value": value} for name, value in fields.items()}},
                },
            }
        ],
        "edges": [],
    }
    async with session_scope() as session:
        flow = await session.get(Flow, flow_id)
        flow.data = data
        session.add(flow)
        await reconcile_flow_triggers(session, flow_id=flow_id, owner_id=owner_id, flow_data=data)
    async with session_scope() as session:
        return (await session.exec(select(Trigger).where(Trigger.flow_id == flow_id))).one()


async def test_saved_trigger_without_hidden_delivery_uses_push(installed, trigger_owner, owned_flow):
    await connection(trigger_owner)
    trigger = await reconcile(owned_flow, trigger_owner, include_delivery=False)
    assert trigger.last_error is None
    assert trigger.config["delivery_mode"] == "push"
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        assert row.state == "active"
        assert row.config["mechanism_id"] == "whatsapp.webhook"
    assert installed["callback"].endswith(trigger.public_id)


@pytest.mark.parametrize("legacy_config", [False, True], ids=["saved-clear", "legacy-clear"])
async def test_cleared_sender_allowlist_resumes_and_accepts_other_senders(
    installed, trigger_owner, owned_flow, client, legacy_config
):
    await connection(trigger_owner)
    trigger = await reconcile(owned_flow, trigger_owner, allowed_senders=["5500000000001"])
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        assert row.state == "active"

    trigger = await reconcile(owned_flow, trigger_owner, allowed_senders=[""])
    assert trigger.state == "paused"
    assert trigger.config["allowed_senders"] == []
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().disable(session, row=row)
        if legacy_config:
            row.config = {**row.config, "allowed_senders": [""]}
            row.connection_id = None
            session.add(row)
    if legacy_config:
        assert await run_cleanup_pass() == 1
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        assert row.state == "active"
        assert row.config["allowed_senders"] == []
        public_id = row.public_id
    assert installed["callback"].endswith(public_id)

    body = json.dumps(payload()).encode()
    signed = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    response = await client.post(
        f"/api/v1/triggers/ingress/whatsapp/{public_id}",
        content=body,
        headers={"X-Hub-Signature-256": signed},
    )
    assert response.status_code == 200, response.text
    async with session_scope() as session:
        event = (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger.id))).one()
        assert event.state == "pending"
        assert event.error is None
        assert event.payload["data"]["sender"] == "15551234567"
        assert event.payload["data"]["text"] == "Hello"


async def test_real_owner_discovery_enable_batch_intake_dedupe_dispatch_and_cleanup(
    installed, trigger_owner, owned_flow, client, fake_background_service
):
    from langflow.services.auth.utils import decrypt_api_key

    assert registry.get_provider("whatsapp") is PROVIDER
    await connection(trigger_owner)
    trigger = await reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        assert row.state == "active"
        public_id = row.public_id
        proof = decrypt_api_key(row.signing_secret_encrypted)
    assert installed["callback"].endswith(public_id)
    assert await source_runtime.sync_source(trigger.id) == 0
    assert await dispatcher.reconcile_push_sources() == 0
    url = f"/api/v1/triggers/ingress/whatsapp/{public_id}"
    handshake = await client.get(
        url, params={"hub.mode": "subscribe", "hub.verify_token": proof, "hub.challenge": "1234"}
    )
    assert handshake.status_code == 200
    assert handshake.text == "1234"
    body = json.dumps(payload(statuses=[STATUS])).encode()
    headers = {"X-Hub-Signature-256": "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()}
    for _ in range(2):
        response = await client.post(url, content=body, headers=headers)
        assert response.status_code == 200, response.text
    assert (await client.post(url, content=body, headers={"X-Hub-Signature-256": "forged"})).status_code == 404
    # Another signed envelope containing the same item must dedupe across batches.
    second = json.dumps(payload(messages=[], statuses=[STATUS])).encode()
    signed = "sha256=" + hmac.new(SECRET.encode(), second, hashlib.sha256).hexdigest()
    assert (await client.post(url, content=second, headers={"X-Hub-Signature-256": signed})).status_code == 200
    async with session_scope() as session:
        events = (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger.id))).all()
        assert len(events) == 2
    assert await dispatcher.run_once(owner="whatsapp-contract") == 1
    assert len(fake_background_service.submits) == 1
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().disable(session, row=row)
        assert (await session.exec(select(TriggerCleanup).where(TriggerCleanup.trigger_id == trigger.id))).one()
    assert await run_cleanup_pass() == 1
    assert installed["callback"] is None
    assert not any(request.method == "DELETE" for request in installed["requests"])
    assert (await client.post(url, content=body, headers=headers)).status_code == 404


async def test_noninteractive_consent_is_required_before_callback_creation(installed, trigger_owner, owned_flow):
    await connection(trigger_owner, allow=False)
    trigger = await reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        with pytest.raises((ValueError, ConnectionNotAuthorizedError), match=r".+"):
            await TriggerService().enable_and_activate(session, row=row)
    assert installed["callback"] is None


async def test_token_less_connection_cannot_reserve_the_app_receiver(installed, trigger_owner, owned_flow):
    """A phone and WABA the client typed in were never verified with Meta."""
    from langflow.services.database.models.trigger.model import TriggerSubscription

    async with session_scope() as session:
        owner = await session.get(User, trigger_owner)
        forged = await DatabaseConnectionResolverService().create(
            session,
            user=owner,
            payload=ConnectionCreate(
                provider_key="whatsapp",
                name="business",
                display_name="forged",
                granted_scopes=DEBUG["data"]["scopes"],
                executing_identity={"identity": "service", "account": {"id": "333", "tenant_id": "111:222"}},
                allow_non_interactive=True,
            ),
        )
        assert not forged.has_credentials
    trigger = await reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        with pytest.raises(SourceConfigurationError, match="no verified credential"):
            await TriggerService().enable_and_activate(session, row=row)
    async with session_scope() as session:
        assert not (await session.exec(select(TriggerSubscription))).all()
    assert installed["callback"] is None
    assert installed["requests"] == []


async def test_enable_without_server_settings_is_refused_not_failed(
    installed, active_user, logged_in_headers, client, monkeypatch
):
    """A server without its WhatsApp settings refuses the enable like every other refusal."""
    await connection(active_user.id)
    async with session_scope() as session:
        flow = Flow(
            name=f"whatsapp-settings-{uuid4().hex[:6]}", user_id=active_user.id, data={"nodes": [], "edges": []}
        )
        session.add(flow)
        await session.flush()
        flow_id = flow.id
    trigger = await reconcile(flow_id, active_user.id)
    for key in ("APP_ID", "WABA_ID", "PHONE_ID", "GRAPH_VERSION", "APP_SECRET"):
        monkeypatch.delenv("LANGFLOW_WHATSAPP_" + key)

    response = await client.post(f"api/v1/triggers/{trigger.id}/enable", headers=logged_in_headers)

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["message"] == SERVER_CONFIGURATION_HINT
    assert installed["callback"] is None
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        assert row.state == trigger.state


async def test_revoke_stops_ingress_and_marks_trigger_before_reconciliation(
    installed, trigger_owner, owned_flow, client
):
    created = await connection(trigger_owner)
    trigger = await reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        public_id = row.public_id
    assert installed["callback"].endswith(public_id)
    async with session_scope() as session:
        row = await session.get(Connection, created.id)
        await DatabaseConnectionResolverService().revoke(session, row)
        trigger_row = await session.get(Trigger, trigger.id, populate_existing=True)
        assert trigger_row.state == "needs_reconnect"
    body = json.dumps(payload()).encode()
    signed = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    response = await client.post(
        f"/api/v1/triggers/ingress/whatsapp/{public_id}",
        content=body,
        headers={"X-Hub-Signature-256": signed},
    )
    assert response.status_code == 404
    async with session_scope() as session:
        assert not (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger.id))).all()


async def test_resume_drains_only_its_backed_off_receiver_after_reconnect(installed, trigger_owner, owned_flow):
    created = await connection(trigger_owner)
    trigger = await reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().disable(session, row=row)
        row.state = "error"
        row.last_error = "The trigger node was removed from the flow."
        task = (await session.exec(select(TriggerCleanup).where(TriggerCleanup.trigger_id == trigger.id))).one()
        task.available_at = datetime.now(timezone.utc) + timedelta(hours=1)
        task.attempt = 4
        session.add(task)
        cleanup_id = task.id
        unrelated = TriggerCleanup(
            id=uuid4(),
            trigger_id=uuid4(),
            user_id=trigger_owner,
            connection_id=created.id,
            provider="whatsapp",
            kind="whatsapp.event",
            provider_subscription_id="waba:111:999",
            provider_state={"callback_url": "https://other.example/hook"},
            available_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
        session.add(unrelated)
        unrelated_id = unrelated.id
        next_row = Trigger(
            flow_id=owned_flow,
            user_id=trigger_owner,
            node_id="replacement-whatsapp-source",
            provider="whatsapp",
            kind="whatsapp.event",
            name="WhatsApp replacement",
            config=dict(row.config),
            connection_id=created.id,
            state="pending",
        )
        session.add(next_row)
        await session.flush()
        next_id = next_row.id
        await DatabaseConnectionResolverService().revoke(session, await session.get(Connection, created.id))
    async with session_scope() as session:
        await DatabaseConnectionResolverService().renew_token(
            session,
            row=await session.get(Connection, created.id),
            user=await session.get(User, trigger_owner),
            payload=ConnectionTokenRenewal(
                allow_non_interactive=True,
                credentials={"access_token": "synthetic-system-user-token"},
            ),
        )
    async with session_scope() as session:
        row = await session.get(Trigger, next_id)
        await TriggerService().enable_and_activate(session, row=row)
        assert row.state == "active"
        assert await session.get(TriggerCleanup, cleanup_id) is None
        assert await session.get(TriggerCleanup, unrelated_id) is not None
        assert installed["callback"].endswith(row.public_id)


async def test_sender_filter_records_deduplicated_skipped_event_without_dispatch(
    installed, trigger_owner, owned_flow, client, fake_background_service
):
    await connection(trigger_owner)
    trigger = await reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        row.config = {**row.config, "allowed_senders": ["15550000000"]}
        session.add(row)
        await TriggerService().enable_and_activate(session, row=row)
        public_id = row.public_id
    assert installed["callback"].endswith(public_id)
    body = json.dumps(payload()).encode()
    signed = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    for _ in range(2):
        response = await client.post(
            f"/api/v1/triggers/ingress/whatsapp/{public_id}",
            content=body,
            headers={"X-Hub-Signature-256": signed},
        )
        assert response.status_code == 200
    async with session_scope() as session:
        event = (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger.id))).one()
        assert event.state == "skipped"
        assert event.error == "sender_not_allowed"
        assert "text" not in event.payload["data"]
        replay = await ledger.replay_event(session, trigger_id=trigger.id, event_id=event.id, replay_window_days=1)
        assert replay.state == "skipped"
        assert replay.error == "sender_not_allowed"
    assert await dispatcher.run_once(owner="whatsapp-skipped") == 0
    assert fake_background_service.submits == []


async def new_flow(owner_id):
    async with session_scope() as session:
        flow = Flow(name=f"whatsapp-flow-{uuid4().hex[:6]}", user_id=owner_id, data={"nodes": [], "edges": []})
        session.add(flow)
        await session.flush()
        return flow.id


async def enabled(trigger_id):
    async with session_scope() as session:
        row = await session.get(Trigger, trigger_id)
        await TriggerService().enable_and_activate(session, row=row)
        assert row.state == "active", row.last_error
        return row


def signed_post(client, public_id, body_payload):
    body = json.dumps(body_payload).encode()
    signature = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return client.post(
        f"/api/v1/triggers/ingress/whatsapp/{public_id}", content=body, headers={"X-Hub-Signature-256": signature}
    )


async def events_of(trigger_id):
    async with session_scope() as session:
        rows = (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger_id))).all()
        return sorted((event.payload["version"], event.state) for event in rows)


async def test_refused_receiver_persists_an_error_instead_of_pending(
    installed, trigger_owner, owned_flow, active_user, logged_in_headers, client
):
    """The receiver is shared by one owner's triggers only. Another owner's trigger is refused."""
    trigger = await reconcile(owned_flow, trigger_owner)
    await connection(trigger_owner)
    await enabled(trigger.id)
    stranger = active_user.id
    await connection(stranger)
    other = await reconcile(await new_flow(stranger), stranger)
    async with session_scope() as session:
        row = await session.get(Trigger, other.id)
        with pytest.raises(SourceConfigurationError, match="already has a receiver"):
            await TriggerService().enable_and_activate(session, row=row)
    async with session_scope() as session:
        other = await session.get(Trigger, other.id)
        assert other.state == "error"
        assert "already has a receiver" in other.last_error
        assert installed["callback"].endswith(trigger.public_id)
    # The refused trigger reports its own address, never the other owner's receiver.
    response = await client.get(f"api/v1/triggers/{other.id}/ingress", headers=logged_in_headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["public_id"] == other.public_id
    assert body["ingress_url"] == f"https://langflow.example/api/v1/triggers/ingress/whatsapp/{other.public_id}"
    assert body["ingress_url"] != installed["callback"]


async def test_saved_triggers_in_three_flows_share_one_receiver_until_the_last_leaves(
    installed, trigger_owner, owned_flow, client, monkeypatch
):
    """Saved combined triggers keep their behavior, and a second one can now be enabled."""
    from langflow.api.utils.flow_utils import cascade_delete_flow
    from langflow.services.authorization.audit import drain_pending_audit_writes
    from langflow.services.database.models.auth import AuthzAuditLog
    from langflow.services.database.models.trigger.model import TriggerSubscription

    monkeypatch.setattr(get_settings_service().auth_settings, "AUTHZ_AUDIT_ENABLED", True)
    await connection(trigger_owner)
    flows = [owned_flow, await new_flow(trigger_owner), await new_flow(trigger_owner)]
    holder, statuses, filtered = [
        await enabled((await reconcile(flow_id, trigger_owner, **overrides)).id)
        for flow_id, overrides in zip(
            flows, [{}, {"receive_messages": False}, {"allowed_senders": ["15550000000"]}], strict=True
        )
    ]
    # Meta was asked to install one override, for the trigger that claimed the receiver.
    assert [request.method for request in installed["requests"]].count("POST") == 1
    assert installed["callback"] == f"https://langflow.example/api/v1/triggers/ingress/whatsapp/{holder.public_id}"

    batch = payload(statuses=[STATUS])
    for _ in range(2):
        assert (await signed_post(client, holder.public_id, batch)).status_code == 200
    # Meta posts only to the receiver's address. A member's own address is not one.
    assert (await signed_post(client, statuses.public_id, batch)).status_code == 404
    delivered = ("delivered:1792700001", "pending")
    assert await events_of(holder.id) == [delivered, ("message", "pending")]
    assert await events_of(statuses.id) == [delivered]
    assert await events_of(filtered.id) == [("delivered:1792700001", "skipped"), ("message", "skipped")]

    # Pausing a member leaves the receiver with its holder.
    async with session_scope() as session:
        await TriggerService().disable(session, row=await session.get(Trigger, statuses.id))
    later = {**STATUS, "id": "wamid.later", "status": "read"}
    assert (await signed_post(client, holder.public_id, payload(messages=[], statuses=[later]))).status_code == 200
    assert len(await events_of(holder.id)) == 3
    assert await events_of(statuses.id) == [delivered]

    # Deleting the holder's flow hands the receiver on. Meta is not called.
    installed["requests"].clear()
    async with session_scope() as session:
        assert await cascade_delete_flow(session, holder.flow_id)
    assert installed["requests"] == []
    await drain_pending_audit_writes()
    async with session_scope() as session:
        row = (await session.exec(select(TriggerSubscription).where(TriggerSubscription.state != "expired"))).one()
        assert row.trigger_id == filtered.id
        assert not (await session.exec(select(TriggerCleanup))).all()
        (handoff,) = (
            await session.exec(select(AuthzAuditLog).where(AuthzAuditLog.action == "trigger_subscription:handoff"))
        ).all()
        assert handoff.resource_id == filtered.id
        assert handoff.details["previous_trigger_id"] == str(holder.id)
    assert (await signed_post(client, holder.public_id, payload(messages=[], statuses=[later]))).status_code == 200
    assert len(await events_of(filtered.id)) == 3

    # The last member leaving queues cleanup of the override, as one trigger did before.
    async with session_scope() as session:
        assert await cascade_delete_flow(session, filtered.flow_id)
        assert not (await session.exec(select(TriggerSubscription).where(TriggerSubscription.state != "expired"))).all()
        task = (await session.exec(select(TriggerCleanup))).one()
        assert task.provider_state["callback_url"] == installed["callback"]
    assert (await signed_post(client, holder.public_id, batch)).status_code == 404
    assert await run_cleanup_pass() == 1
    assert installed["callback"] is None


async def test_event_specific_triggers_share_the_receiver_with_a_saved_combined_trigger(
    installed, trigger_owner, owned_flow, client, fake_background_service
):
    """One signed batch reaches every trigger whose kind wants an item, and each one runs its own flow."""
    from langflow.api.utils.flow_utils import cascade_delete_flow
    from langflow.services.database.models.trigger.model import TriggerSubscription

    await connection(trigger_owner)
    flows = [owned_flow, await new_flow(trigger_owner), await new_flow(trigger_owner)]
    components = [LEGACY, "WhatsAppOnMessageReceivedTriggerComponent", "WhatsAppOnMessageFailedTriggerComponent"]
    combined, received, failed = [
        await enabled((await reconcile(flow_id, trigger_owner, component=component)).id)
        for flow_id, component in zip(flows, components, strict=True)
    ]
    assert (combined.kind, received.kind, failed.kind) == (
        "whatsapp.event",
        "whatsapp.message.received",
        "whatsapp.message.failed",
    )
    # The event-specific triggers store only their shared settings. The combined
    # trigger keeps its message and status switches.
    assert "receive_messages" not in received.config
    assert "receive_statuses" not in failed.config
    assert combined.config["receive_statuses"] is True
    assert {received.config["mechanism_id"], failed.config["mechanism_id"]} == {"whatsapp.webhook"}
    # Meta was asked to install one override, for the trigger that claimed the receiver.
    assert [request.method for request in installed["requests"]].count("POST") == 1
    assert installed["callback"].endswith(combined.public_id)

    failure = {**STATUS, "id": "wamid.failed", "status": "failed", "errors": [{"code": 131026}]}
    batch = payload(statuses=[STATUS, failure])
    for _ in range(2):
        assert (await signed_post(client, combined.public_id, batch)).status_code == 200
    delivered = ("delivered:1792700001", "pending")
    failed_item = ("failed:1792700001", "pending")
    message = ("message", "pending")
    assert await events_of(combined.id) == [delivered, failed_item, message]
    assert await events_of(received.id) == [message]
    assert await events_of(failed.id) == [failed_item]
    async with session_scope() as session:
        (event,) = (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == failed.id))).all()
        assert event.payload["data"]["delivery_error_code"] == 131026
        assert "recipient uses WhatsApp" in event.payload["data"]["delivery_error"]

    # Each trigger starts its own flow.
    assert await dispatcher.run_once(owner="whatsapp-kinds") == 3
    assert sorted(str(submit["flow_id"]) for submit in fake_background_service.submits) == sorted(
        str(flow_id) for flow_id in flows
    )

    # Pausing the message trigger leaves the others receiving.
    async with session_scope() as session:
        await TriggerService().disable(session, row=await session.get(Trigger, received.id))
    later = {**MESSAGE, "id": "wamid.later"}
    late_failure = {**failure, "id": "wamid.failed-later", "timestamp": "1792700009"}
    assert (
        await signed_post(client, combined.public_id, payload(messages=[later], statuses=[late_failure]))
    ).status_code == 200
    assert [version for version, _state in await events_of(received.id)] == ["message"]
    assert len(await events_of(combined.id)) == 5
    assert [version for version, _state in await events_of(failed.id)] == ["failed:1792700001", "failed:1792700009"]

    # Deleting the combined trigger's flow hands the receiver to the failed trigger.
    # Meta is not called, and the callback address does not change.
    installed["requests"].clear()
    async with session_scope() as session:
        assert await cascade_delete_flow(session, combined.flow_id)
    assert installed["requests"] == []
    async with session_scope() as session:
        row = (await session.exec(select(TriggerSubscription).where(TriggerSubscription.state != "expired"))).one()
        assert row.trigger_id == failed.id
    third_failure = {**failure, "id": "wamid.failed-third", "timestamp": "1792700010"}
    assert (await signed_post(client, combined.public_id, payload(statuses=[third_failure]))).status_code == 200
    assert len(await events_of(failed.id)) == 3

    # The last enabled trigger leaving queues cleanup of the override. The paused
    # message trigger does not keep the receiver.
    async with session_scope() as session:
        assert await cascade_delete_flow(session, failed.flow_id)
        assert not (await session.exec(select(TriggerSubscription).where(TriggerSubscription.state != "expired"))).all()
        task = (await session.exec(select(TriggerCleanup))).one()
        assert task.provider_state["callback_url"] == installed["callback"]
    assert (await signed_post(client, combined.public_id, batch)).status_code == 404
    assert await run_cleanup_pass() == 1
    assert installed["callback"] is None


async def test_a_saved_trigger_that_was_never_enabled_neither_receives_nor_inherits_the_receiver(
    installed, trigger_owner, owned_flow, client
):
    """Saving a flow never arms its trigger, even while another trigger holds the receiver."""
    from langflow.services.database.models.trigger.model import TriggerSubscription

    await connection(trigger_owner)
    holder = await enabled((await reconcile(owned_flow, trigger_owner)).id)
    draft = await reconcile(await new_flow(trigger_owner), trigger_owner)
    assert draft.state == "pending"
    assert draft.signing_secret_encrypted is None
    assert draft.config["mechanism_id"] == "whatsapp.webhook"

    assert (await signed_post(client, holder.public_id, payload(statuses=[STATUS]))).status_code == 200
    assert await events_of(draft.id) == []
    assert len(await events_of(holder.id)) == 2

    # Pausing the only enabled trigger retires the receiver. The draft does not inherit it.
    async with session_scope() as session:
        await TriggerService().disable(session, row=await session.get(Trigger, holder.id))
    async with session_scope() as session:
        assert not (await session.exec(select(TriggerSubscription).where(TriggerSubscription.state != "expired"))).all()
        assert (await session.exec(select(TriggerCleanup))).one()
        assert (await session.get(Trigger, draft.id)).state == "pending"
    assert (await signed_post(client, holder.public_id, payload(statuses=[STATUS]))).status_code == 404
    assert await run_cleanup_pass() == 1
    assert installed["callback"] is None
    assert await events_of(draft.id) == []


async def test_resume_finishes_cleanup_left_by_a_member_that_inherited_the_receiver(
    installed, trigger_owner, owned_flow
):
    """The last holder's cleanup names the first holder's address, and any of the owner's triggers can finish it."""
    await connection(trigger_owner)
    first = await enabled((await reconcile(owned_flow, trigger_owner)).id)
    heir = await enabled((await reconcile(await new_flow(trigger_owner), trigger_owner)).id)
    resumed = await reconcile(await new_flow(trigger_owner), trigger_owner)
    address = installed["callback"]
    assert address.endswith(first.public_id)
    for identifier in (first.id, heir.id):
        async with session_scope() as session:
            await TriggerService().disable(session, row=await session.get(Trigger, identifier))
    async with session_scope() as session:
        task = (await session.exec(select(TriggerCleanup))).one()
        assert task.trigger_id == heir.id
        assert task.provider_state["callback_url"] == address
        task.available_at = datetime.now(timezone.utc) + timedelta(hours=1)
        session.add(task)
        task_id = task.id
    assert installed["callback"] == address

    await finish_pending_cleanup(resumed.id)

    assert installed["callback"] is None
    async with session_scope() as session:
        assert await session.get(TriggerCleanup, task_id) is None


@pytest.mark.usefixtures("installed")
async def test_an_interrupted_member_activation_asks_for_a_retry(trigger_owner, owned_flow, client):
    """A member owns no subscription row, so its signing secret marks the enable that never finished."""
    await connection(trigger_owner)
    holder = await enabled((await reconcile(owned_flow, trigger_owner)).id)
    member = await reconcile(await new_flow(trigger_owner), trigger_owner)
    draft = await reconcile(await new_flow(trigger_owner), trigger_owner)
    async with session_scope() as session:
        # The enable commits ``pending``, and activation never runs.
        await TriggerService().enable(session, row=await session.get(Trigger, member.id))
    stale = datetime.now(timezone.utc) - timedelta(hours=2)
    async with session_scope() as session:
        for identifier in (holder.id, member.id, draft.id):
            row = await session.get(Trigger, identifier)
            row.updated_at = stale
            session.add(row)

    await source_runtime.mark_interrupted_activations()

    async with session_scope() as session:
        member = await session.get(Trigger, member.id)
        assert member.state == "error"
        assert member.last_error == "Source activation was interrupted. Enable the trigger to retry."
        draft = await session.get(Trigger, draft.id)
        assert (draft.state, draft.last_error) == ("pending", None)
        assert (await session.get(Trigger, holder.id)).state == "active"
    assert (await signed_post(client, holder.public_id, payload(statuses=[STATUS]))).status_code == 200
    assert await events_of(member.id) == []
    assert len(await events_of(holder.id)) == 2


async def test_every_member_reports_the_receiver_address_meta_posts_to(
    installed, active_user, logged_in_headers, client
):
    from langflow.api.utils.flow_utils import cascade_delete_flow

    await connection(active_user.id)
    first, second = [await reconcile(await new_flow(active_user.id), active_user.id) for _ in range(2)]
    first, second = await enabled(first.id), await enabled(second.id)
    assert second.public_id != first.public_id

    async def reported(trigger):
        response = await client.get(f"api/v1/triggers/{trigger.id}/ingress", headers=logged_in_headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["has_signing_secret"] is True
        return body["public_id"], body["ingress_url"]

    expected = (first.public_id, installed["callback"])
    assert await reported(first) == expected
    assert await reported(second) == expected
    # The address stays the same after the receiver moves to another member.
    async with session_scope() as session:
        assert await cascade_delete_flow(session, first.flow_id)
    assert await reported(second) == expected


@pytest.mark.parametrize("invalid", ["callback", "phone", "owner", "background", "active", "leased"])
async def test_resume_cleanup_keeps_binding_consent_and_lease_guards(installed, trigger_owner, owned_flow, invalid):
    created = await connection(trigger_owner)
    trigger = await reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        await TriggerService().disable(session, row=row)
        task = (await session.exec(select(TriggerCleanup).where(TriggerCleanup.trigger_id == trigger.id))).one()
        task.available_at = datetime.now(timezone.utc) + timedelta(hours=1)
        task_id = task.id
        if invalid == "callback":
            task.provider_state = {**task.provider_state, "callback_url": "https://another.example/hook"}
        elif invalid == "phone":
            task.provider_state = {**task.provider_state, "phone_id": "999"}
        elif invalid == "owner":
            task.user_id = uuid4()
        elif invalid == "background":
            conn = await session.get(Connection, created.id)
            conn.allow_non_interactive = False
            session.add(conn)
        elif invalid == "active":
            row.state = "active"
            session.add(row)
        else:
            assert await leases.acquire(session, name=f"trigger-cleanup:{task_id}", owner="other-cleaner", ttl_s=60)
        session.add(task)
    original = installed["callback"]
    installed["requests"].clear()
    await finish_pending_cleanup(trigger.id)
    assert installed["requests"] == []
    assert installed["callback"] == original
    async with session_scope() as session:
        assert await session.get(TriggerCleanup, task_id) is not None


@pytest.mark.parametrize("component", [LEGACY, "WhatsAppOnMessageFailedTriggerComponent"])
@pytest.mark.parametrize("failure", ["foreign-owner", "policy"])
async def test_owner_and_policy_denials_precede_callback_writes(
    installed, trigger_owner, owned_flow, failure, component
):
    """Every WhatsApp trigger is blocked by the combined trigger's policy key."""
    owner_id = trigger_owner
    if failure == "foreign-owner":
        async with session_scope() as session:
            other = User(username=f"whatsapp-other-{uuid4().hex}", password="not-a-login", is_active=True)  # noqa: S106
            session.add(other)
            await session.flush()
            owner_id = other.id
    await connection(owner_id)
    trigger = await reconcile(owned_flow, trigger_owner, component=component)
    bundle = get_policy_bundle_service()
    original = bundle.snapshot
    if failure == "policy":
        bundle.publish(
            replace(
                original,
                revision=original.revision + 1,
                initialized=True,
                blocked_integration_action_keys=frozenset({"integrations.whatsapp.trigger.event.webhook"}),
            )
        )
        get_integration_policy_service().invalidate()

    try:
        async with session_scope() as session:
            row = await session.get(Trigger, trigger.id)
            with pytest.raises((ValueError, IntegrationPolicyBlockedError), match=r".+"):
                await TriggerService().enable_and_activate(session, row=row)
        assert installed["callback"] is None
    finally:
        bundle.publish(replace(original, revision=bundle.snapshot.revision + 1))
        get_integration_policy_service().invalidate()


async def retained_cleanup_after_owner_deletion(owner_id, flow_id):
    created = await connection(owner_id)
    trigger = await reconcile(flow_id, owner_id)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
    async with session_scope() as session:
        await delete_triggers(session, trigger_ids=[trigger.id])
        await source_cleanup.preserve_user_cleanup_credentials(session, user_id=owner_id)
        task = (await session.exec(select(TriggerCleanup).where(TriggerCleanup.trigger_id == trigger.id))).one()
        assert task.encrypted_credential is not None
        task_id = task.id
        await session.delete(await session.get(Connection, created.id))
        await session.delete(await session.get(User, owner_id))
    async with session_scope() as session:
        assert await session.get(User, owner_id) is None
        assert await session.get(Connection, created.id) is None
        assert await session.get(ConnectionSecret, created.id) is None
        assert await session.get(Trigger, trigger.id) is None
    return task_id


@pytest.mark.parametrize("callback", ["own", "foreign"])
async def test_deleted_owner_retained_cleanup_uses_only_bound_fixed_operations(
    installed, trigger_owner, owned_flow, callback
):
    task_id = await retained_cleanup_after_owner_deletion(trigger_owner, owned_flow)
    if callback == "foreign":
        installed["callback"] = "https://another-receiver.example/hook"
    original_callback = installed["callback"]
    installed["requests"].clear()
    assert await run_cleanup_pass() == 1
    requests = installed["requests"]
    expected = [
        ("GET", "/v25.0/debug_token"),
        ("GET", "/v25.0/222/phone_numbers"),
        ("GET", "/v25.0/222/subscribed_apps"),
    ]
    if callback == "own":
        expected.append(("POST", "/v25.0/222/subscribed_apps"))
        assert requests[-1].content == b"{}"
        assert installed["callback"] is None
    else:
        assert installed["callback"] == original_callback
    assert [(request.method, request.url.path) for request in requests] == expected
    assert all(not request.url.path.endswith("/messages") for request in requests)
    async with session_scope() as session:
        assert await session.get(TriggerCleanup, task_id) is None


@pytest.mark.parametrize("failure", ["tampered-callback", "tampered-phone", "extended-deadline", "expired", "policy"])
async def test_deleted_owner_cleanup_denies_invalid_retained_authority_before_http(
    installed, trigger_owner, owned_flow, monkeypatch, failure
):
    task_id = await retained_cleanup_after_owner_deletion(trigger_owner, owned_flow)
    async with session_scope() as session:
        task = await session.get(TriggerCleanup, task_id)
        if failure == "tampered-callback":
            task.provider_state = {**task.provider_state, "callback_url": "https://tampered.example/hook"}
        elif failure == "tampered-phone":
            task.provider_state = {**task.provider_state, "phone_id": "999"}
        elif failure == "extended-deadline":
            task.credential_expires_at += timedelta(hours=1)
        elif failure == "expired":
            task.credential_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        session.add(task)
    if failure == "policy":

        async def denied(provider, *, user_id):
            assert provider == "whatsapp"
            assert user_id == str(trigger_owner)
            raise IntegrationPolicyBlockedError(provider=provider, policy_key="integration:whatsapp")

        monkeypatch.setattr(source_cleanup, "enforce_integration_policy_for_provider", denied)
    installed["requests"].clear()
    original_callback = installed["callback"]
    assert await run_cleanup_pass() == 0
    assert installed["requests"] == []
    assert installed["callback"] == original_callback
    async with session_scope() as session:
        task = await session.get(TriggerCleanup, task_id)
        assert task is not None
        assert task.attempt == 1
        if failure == "expired":
            assert task.encrypted_credential is None
