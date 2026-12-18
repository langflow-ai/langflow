"""A synthetic installed provider exercises shared ownership and delivery."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from langflow.services.connection.service import DatabaseConnectionResolverService
from langflow.services.database.models.connection.schemas import ConnectionCreate
from langflow.services.database.models.trigger.model import Trigger, TriggerCleanup, TriggerEvent, TriggerSubscription
from langflow.services.database.models.user.model import User
from langflow.services.deps import session_scope
from langflow.services.triggers import dispatcher, source_runtime
from langflow.services.triggers.ingress.verifiers import REASON_VERIFIER_ERROR, IngressRejected, Verified
from langflow.services.triggers.providers import registry
from langflow.services.triggers.reconciliation import reconcile_flow_triggers
from langflow.services.triggers.service import TriggerService
from langflow.services.triggers.source_cleanup import run_cleanup_pass
from langflow.services.triggers.source_clients import SourceHTTP
from langflow.services.triggers.subscriptions import upsert_subscription
from lfx.extension.bundle_registry import BundleRecord
from lfx.extension.loader._types import LoadedIntegration
from lfx.integrations.capabilities import IntegrationCapabilityManifest
from lfx.integrations.errors import IntegrationPolicyBlockedError
from lfx.integrations.models import ConnectionRef
from lfx.services.deps import get_integration_policy_service, get_policy_bundle_service
from sqlmodel import select

pytestmark = pytest.mark.no_blockbuster


@pytest.fixture
def ingress_audit(monkeypatch):
    from langflow.services.triggers.ingress import intake

    audit = AsyncMock(wraps=intake.audit_ingress)
    monkeypatch.setattr(intake, "audit_ingress", audit)
    return audit


@pytest.fixture
def pilot(monkeypatch, client):  # noqa: ARG001
    from lfx.extension import bundle_registry

    manifest = IntegrationCapabilityManifest.model_validate(
        {
            "schema_version": 1,
            "provider_id": "pilot",
            "display_name": "Pilot",
            "auth_profiles": [
                {
                    "id": "pilot-token",
                    "kind": "api_key",
                    "identity": "service",
                    "client_type_by_context": {"self_managed": "external"},
                }
            ],
            "capabilities": [
                {
                    "id": "pilot.trigger.item",
                    "display_name": "Pilot On Item",
                    "auth_profile_id": "pilot-token",
                    "identity": "service",
                    "policy_keys": ["integrations.pilot.trigger.item"],
                    "substrate": "rest",
                    "maturity": "preview",
                    "deployment_contexts": ["self_managed"],
                    "risk": "read",
                    "component_ref": "PilotOnItemTriggerComponent",
                }
            ],
        }
    )
    owner = LoadedIntegration(
        extension_id="lfx-pilot",
        extension_version="0.1.0",
        bundle="pilot",
        provider_id="pilot",
        manifest_path=Path("pilot.json"),
        capability_manifest=manifest,
        distribution="lfx-pilot",
    )
    record = BundleRecord(
        bundle="pilot",
        extension_id="lfx-pilot",
        extension_version="0.1.0",
        slot="official",
        integrations=(owner,),
        components=(SimpleNamespace(class_name="PilotOnItemTriggerComponent"),),
    )
    monkeypatch.setattr(
        bundle_registry,
        "get_default_registry",
        lambda: SimpleNamespace(snapshot=lambda: {"pilot": record}, list_integrations=lambda: [owner]),
    )
    monkeypatch.setattr(registry, "_cache_key", None)
    monkeypatch.setattr(registry, "_cache_records", ())
    monkeypatch.setattr(registry, "_providers", {})
    deleted = []
    provisions = []
    prepared = []

    def normalize(_kind, raw):
        if raw.get("repository") != "acme/widgets":
            msg = "Choose a supported repository."
            raise ValueError(msg)
        return {field: value for field, value in raw.items() if value is not None}

    async def validate(payload, *, context):  # noqa: ARG001
        return payload

    def verify(request, secrets, *, tolerance_s):  # noqa: ARG001
        signature = hmac.new(secrets.signing_secret.encode(), request.body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, request.header("x-pilot-signature") or ""):
            msg = "bad_signature"
            raise IngressRejected(msg)
        body = json.loads(request.body)
        if body.get("repository") != secrets.target_config["repository"]:
            msg = "bad_signature"
            raise IngressRejected(msg)
        return Verified(payload={"item_id": body["id"]}, dedupe_suffix=hashlib.sha256(request.body).hexdigest())

    def verify_get(request, secrets, *, tolerance_s):  # noqa: ARG001
        if not hmac.compare_digest(request.query.get("proof", ""), secrets.signing_secret):
            msg = "bad_signature"
            raise IngressRejected(msg)
        return Verified(handshake=request.query.get("challenge", ""))

    async def provision(session, trigger):
        provisions.append(trigger.id)
        return await upsert_subscription(
            session,
            trigger_id=trigger.id,
            connection_id=trigger.connection_id,
            provider="pilot",
            provider_subscription_id=f"pilot:{trigger.id}",
            client_state_digest=None,
            expires_at=None,
            provider_state={"repository": trigger.config["repository"]},
        )

    async def prepare(session, trigger):
        prepared.append(trigger.id)
        existing = (
            await session.exec(
                select(TriggerSubscription).where(
                    TriggerSubscription.trigger_id == trigger.id,
                    TriggerSubscription.state != "expired",
                )
            )
        ).first()
        if existing is not None:
            return
        claim = await upsert_subscription(
            session,
            trigger_id=trigger.id,
            connection_id=trigger.connection_id,
            provider="pilot",
            provider_subscription_id=f"pilot:{trigger.id}",
            client_state_digest=None,
            expires_at=None,
            provider_state={"repository": trigger.config["repository"]},
        )
        if trigger.config.get("mechanism_id") == "pilot.webhook":
            claim.state = "pending"
            session.add(claim)
            await session.flush()

    async def revoke(task, lease):
        assert lease.ref.provider == "pilot"
        deleted.append(task.provider_subscription_id)

    provider = registry.TriggerProvider(
        provider_id="pilot",
        bundle="pilot",
        normalize_config=normalize,
        kinds=(
            registry.TriggerKind(
                kind="pilot.item",
                component="PilotOnItemTriggerComponent",
                display_name="Pilot On Item",
                config_fields=("connection", "repository", "delivery_mode"),
                push_mechanism="pilot.webhook",
                identity="service",
            ),
        ),
        verify=verify,
        verify_get=verify_get,
        provision=provision,
        revoke=revoke,
        validate_manual_credential=validate,
        api_origins=("https://api.pilot.example",),
        prepare=prepare,
    )
    original_entry_points = registry.metadata.entry_points
    monkeypatch.setattr(
        registry.metadata,
        "entry_points",
        lambda **kwargs: [
            SimpleNamespace(name="pilot", dist=SimpleNamespace(metadata={"Name": "lfx-pilot"}), load=lambda: provider)
        ]
        if kwargs.get("group") == registry.ENTRY_POINT_GROUP
        else original_entry_points(**kwargs),
    )
    monkeypatch.setenv("LANGFLOW_CONNECTION_OAUTH_CONTEXT", "self_managed")
    from langflow.services.deps import get_settings_service

    monkeypatch.setattr(get_settings_service().settings, "trigger_ingress_origin", "https://langflow.example")
    return SimpleNamespace(provider=provider, deleted=deleted, provisions=provisions, prepared=prepared)


async def _connection(owner_id, *, name="work", allow=True, identity="service"):
    async with session_scope() as session:
        owner = await session.get(User, owner_id)
        return await DatabaseConnectionResolverService().create(
            session,
            user=owner,
            payload=ConnectionCreate(
                provider_key="pilot",
                name=name,
                display_name="Pilot work",
                executing_identity={"identity": identity},
                allow_non_interactive=allow,
                credentials={"access_token": "synthetic-pilot-credential"},
            ),
        )


async def _reconcile(flow_id, owner_id):
    data = {
        "nodes": [
            {
                "id": "pilot-source",
                "data": {
                    "type": "ext:pilot:PilotOnItemTriggerComponent@official",
                    "node": {
                        "template": {
                            name: {"value": value}
                            for name, value in {
                                "connection": "pilot/work",
                                "repository": "acme/widgets",
                                "delivery_mode": "push",
                            }.items()
                        }
                    },
                },
            }
        ],
        "edges": [],
    }
    async with session_scope() as session:
        await reconcile_flow_triggers(session, flow_id=flow_id, owner_id=owner_id, flow_data=data)
    async with session_scope() as session:
        return (await session.exec(select(Trigger).where(Trigger.flow_id == flow_id))).one()


@pytest.mark.parametrize("error_type", [TypeError, KeyError, ValueError])
async def test_provider_normalization_failure_stays_with_its_node(
    pilot, trigger_owner, owned_flow, monkeypatch, error_type
):
    await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)

    def normalize(_kind, _config):
        msg = "synthetic-private-detail"
        raise error_type(msg)

    monkeypatch.setattr(registry, "all_providers", lambda: (replace(pilot.provider, normalize_config=normalize),))
    data = {
        "nodes": [
            {
                "id": "schedule-source",
                "data": {
                    "type": "ScheduleTrigger",
                    "node": {"template": {"cron_expression": {"value": "0 8 * * *"}}},
                },
            },
            {
                "id": "pilot-source",
                "data": {
                    "type": "ext:pilot:PilotOnItemTriggerComponent@official",
                    "node": {
                        "template": {
                            "connection": {"value": "pilot/work"},
                            "repository": {"value": "acme/widgets"},
                        }
                    },
                },
            },
        ],
        "edges": [],
    }
    # This legacy canvas exercises failure isolation through direct reconciliation.
    # The save wrapper rejects two trigger nodes before provider normalization.
    async with session_scope() as session:
        await reconcile_flow_triggers(session, flow_id=owned_flow, owner_id=trigger_owner, flow_data=data)
    expected = (
        "synthetic-private-detail"
        if error_type is ValueError
        else "The trigger provider could not validate this source configuration."
    )
    async with session_scope() as session:
        rows = (await session.exec(select(Trigger).where(Trigger.flow_id == owned_flow))).all()
        assert len(rows) == 2, "One provider failure must not roll back the other node's reconciliation"
        assert next(row for row in rows if row.kind == "schedule").last_error is None
        row = await session.get(Trigger, trigger.id)
        assert row.last_error == expected
        with pytest.raises(ValueError, match=expected):
            await TriggerService().enable_and_activate(session, row=row)
    assert pilot.provisions == []


async def test_save_enable_signed_delivery_dispatch_and_cleanup(
    pilot,
    trigger_owner,
    owned_flow,
    client,
    fake_background_service,
):
    from langflow.services.auth.utils import decrypt_api_key

    await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    assert trigger.state == "pending"
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        assert row.state == "active"
        assert row.signing_secret_encrypted
        secret = decrypt_api_key(row.signing_secret_encrypted)
        public_id = row.public_id
    assert pilot.provisions == [trigger.id]
    assert pilot.prepared == [trigger.id]
    assert await source_runtime.sync_source(trigger.id) == 0
    assert await dispatcher.reconcile_push_sources() == 0
    assert pilot.provisions == [trigger.id]

    body = json.dumps({"repository": "acme/widgets", "id": "item-7"}).encode()
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    url = f"/api/v1/triggers/ingress/pilot/{public_id}"
    for _ in range(2):
        response = await client.post(url, content=body, headers={"x-pilot-signature": signature})
        assert response.status_code == 202, response.text
    assert (await client.post(url, content=body, headers={"x-pilot-signature": "wrong"})).status_code == 404
    async with session_scope() as session:
        events = (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger.id))).all()
        assert len(events) == 1
        assert events[0].payload == {"provider": "pilot", "delivery": {"item_id": "item-7"}}
    assert await dispatcher.run_once(owner="pilot-dispatch-test") == 1
    assert len(fake_background_service.submits) == 1

    challenge = await client.get(url, params={"proof": secret, "challenge": "verified-challenge"})
    assert challenge.status_code == 200
    assert challenge.text == "verified-challenge"
    assert (await client.get(url, params={"proof": "wrong", "challenge": "bad"})).status_code == 404
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().disable(session, row=row)
        subscription = (
            await session.exec(select(TriggerSubscription).where(TriggerSubscription.trigger_id == trigger.id))
        ).one()
        assert subscription.state == "expired"
        assert subscription.expires_at is None
        assert subscription.renew_after is None
        assert len((await session.exec(select(TriggerCleanup))).all()) == 1
    assert await run_cleanup_pass() == 1
    assert pilot.deleted == [f"pilot:{trigger.id}"]
    assert (await client.post(url, content=body, headers={"x-pilot-signature": signature})).status_code == 404


async def test_direct_webhook_with_poll_fallback_never_collects_on_push(
    pilot,
    trigger_owner,
    owned_flow,
    monkeypatch,
):
    from langflow.services.triggers.source_poll import collect_source

    async def collect(_trigger, _lease):
        pytest.fail("A direct webhook called the polling API")

    provider = replace(
        pilot.provider, collect=collect, kinds=(replace(pilot.provider.kinds[0], poll_mechanism="pilot.poll"),)
    )
    monkeypatch.setattr(registry, "all_providers", lambda: (provider,))
    await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
    assert await source_runtime.sync_source(trigger.id) == 0
    assert await dispatcher.reconcile_push_sources() == 0
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        with pytest.raises(ValueError, match="cannot enter source polling"):
            await collect_source(row, None)


@pytest.mark.usefixtures("pilot")
@pytest.mark.parametrize("migration_paused", [False, True])
async def test_get_handshake_requires_provider_proof_and_never_queues_events(
    trigger_owner, owned_flow, client, monkeypatch, tmp_path, migration_paused
):
    from langflow.services.auth.utils import decrypt_api_key

    await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        secret = decrypt_api_key(row.signing_secret_encrypted)
        public_id = row.public_id
    if migration_paused:
        from langflow.services.deps import get_settings_service

        monkeypatch.setattr(get_settings_service().settings, "config_dir", str(tmp_path))
        (tmp_path / "migrations").mkdir()
        (tmp_path / "migrations" / "migration.json").write_text(
            json.dumps({"pause": {"frozen_at": "2026-10-22T12:00:00+00:00", "frozen_by": "operator"}})
        )
    url = f"/api/v1/triggers/ingress/pilot/{public_id}"
    accepted = await client.get(url, params={"proof": secret, "challenge": "verified-challenge"})
    assert accepted.status_code == 200
    assert accepted.text == "verified-challenge"
    bad_proof = await client.get(url, params={"proof": "wrong", "challenge": "bad"})
    unknown = await client.get("/api/v1/triggers/ingress/pilot/unknown-trigger", params={"proof": secret})
    assert bad_proof.status_code == unknown.status_code == 404
    assert bad_proof.json() == unknown.json() == {"detail": "Not found"}
    async with session_scope() as session:
        assert not (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger.id))).all()
        row = await session.get(Trigger, trigger.id)
        await TriggerService().disable(session, row=row)
    paused = await client.get(url, params={"proof": secret, "challenge": "bad"})
    assert paused.status_code == 404
    assert paused.json() == bad_proof.json()


@pytest.mark.parametrize("extra", ["lifecycle", "source_items", "payload"])
async def test_get_handshake_cannot_apply_provider_event_side_effects(
    pilot, trigger_owner, owned_flow, client, monkeypatch, extra, ingress_audit
):
    from langflow.services.auth.utils import decrypt_api_key

    def verify_get(request, secrets, *, tolerance_s):
        result = pilot.provider.verify_get(request, secrets, tolerance_s=tolerance_s)
        changes = {
            "lifecycle": ((f"pilot:{trigger.id}", "subscriptionRemoved"),),
            "source_items": ({"provider": "pilot", "resource": "items", "id": "1", "version": "1", "data": {}},),
            "payload": {"unexpected": "event"},
        }
        return replace(result, **{extra: changes[extra]})

    monkeypatch.setattr(registry, "all_providers", lambda: (replace(pilot.provider, verify_get=verify_get),))
    await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        secret = decrypt_api_key(row.signing_secret_encrypted)
        public_id = row.public_id
    response = await client.get(
        f"/api/v1/triggers/ingress/pilot/{public_id}", params={"proof": secret, "challenge": "verified-challenge"}
    )
    assert response.status_code == 404
    assert ingress_audit.await_args.kwargs["accepted"] is False
    assert ingress_audit.await_args.kwargs["reason"] == REASON_VERIFIER_ERROR
    async with session_scope() as session:
        assert not (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger.id))).all()
        subscription = (
            await session.exec(select(TriggerSubscription).where(TriggerSubscription.trigger_id == trigger.id))
        ).one()
        assert subscription.state == "active"
        assert subscription.renew_after is None
        assert not (await session.exec(select(TriggerCleanup).where(TriggerCleanup.trigger_id == trigger.id))).all()


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("failure", ["exception", "malformed_state", "invalid_result"])
async def test_ingress_secret_hook_failures_do_not_reveal_the_target(
    pilot, trigger_owner, owned_flow, client, monkeypatch, caplog, method, failure
):
    async def secrets(_session, row):
        if failure == "invalid_result":
            return {}
        if failure == "malformed_state":
            return row.provider_state["synthetic-private-detail"]
        msg = "synthetic-private-detail"
        raise RuntimeError(msg)

    await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        public_id = row.public_id
    monkeypatch.setattr(registry, "all_providers", lambda: (replace(pilot.provider, ingress_secrets=secrets),))
    response = await client.request(method, f"/api/v1/triggers/ingress/pilot/{public_id}")
    unknown = await client.request(method, "/api/v1/triggers/ingress/pilot/unknown-trigger")
    assert response.status_code == unknown.status_code == 404
    assert response.json() == unknown.json() == {"detail": "Not found"}
    assert "synthetic-private-detail" not in caplog.text
    async with session_scope() as session:
        assert not (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger.id))).all()
        assert (await session.get(Trigger, trigger.id)).provider_state == {}


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize(
    ("media_type", "accepted"),
    [("text/plain", True), ("application/json", True), ("text/html", False), ("text/plain\r\nx-extra: yes", False)],
)
async def test_provider_handshake_media_is_bounded_before_any_side_effect(
    pilot, trigger_owner, owned_flow, client, monkeypatch, method, media_type, accepted, ingress_audit
):
    from langflow.services.auth.utils import decrypt_api_key

    def verify(request, secrets, *, tolerance_s):
        original = pilot.provider.verify_get if method == "GET" else pilot.provider.verify
        result = original(request, secrets, tolerance_s=tolerance_s)
        return replace(result, handshake="verified-challenge", handshake_media_type=media_type)

    provider = replace(pilot.provider, **{"verify_get" if method == "GET" else "verify": verify})
    monkeypatch.setattr(registry, "all_providers", lambda: (provider,))
    await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        secret = decrypt_api_key(row.signing_secret_encrypted)
        public_id = row.public_id
    body = json.dumps({"repository": "acme/widgets", "id": "delivery-7"}).encode()
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    response = await client.request(
        method,
        f"/api/v1/triggers/ingress/pilot/{public_id}",
        params={"proof": secret},
        content=body,
        headers={"x-pilot-signature": signature},
    )
    assert response.status_code == (200 if accepted else 404)
    if accepted:
        assert response.headers["content-type"].startswith(media_type)
    else:
        assert ingress_audit.await_args.kwargs["accepted"] is False
        assert ingress_audit.await_args.kwargs["reason"] == REASON_VERIFIER_ERROR
    async with session_scope() as session:
        assert not (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger.id))).all()
        assert (await session.get(Trigger, trigger.id)).provider_state == {}


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize(
    "metadata",
    [
        pytest.param({"response_status": 204, "response_body": "invalid-body"}, id="204-body"),
        pytest.param({"response_status": []}, id="invalid-status-type"),
        pytest.param({"response_media_type": []}, id="invalid-response-media-type"),
        pytest.param({"response_body": {}}, id="invalid-response-body-type"),
        pytest.param({"response_body": "\ud800"}, id="invalid-response-body-encoding"),
        pytest.param({"handshake": {}}, id="invalid-handshake-type"),
        pytest.param({"handshake": "\ud800"}, id="invalid-handshake-encoding"),
        pytest.param({"handshake": "challenge", "handshake_media_type": []}, id="invalid-handshake-media-type"),
    ],
)
async def test_provider_response_metadata_is_rejected_before_durable_delivery(
    pilot, trigger_owner, owned_flow, client, monkeypatch, method, metadata, ingress_audit
):
    from langflow.services.auth.utils import decrypt_api_key
    from langflow.services.database.models.trigger.model import TriggerSourceVersion

    def verify(request, secrets, *, tolerance_s):
        original = pilot.provider.verify_get if method == "GET" else pilot.provider.verify
        result = original(request, secrets, tolerance_s=tolerance_s)
        changes = dict(metadata)
        if method == "POST":
            changes["source_items"] = (
                {"provider": "pilot", "resource": "items", "id": "1", "version": "1", "data": {}},
            )
        return replace(result, **changes)

    provider = replace(pilot.provider, **{"verify_get" if method == "GET" else "verify": verify})
    monkeypatch.setattr(registry, "all_providers", lambda: (provider,))
    await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        secret = decrypt_api_key(row.signing_secret_encrypted)
        public_id = row.public_id
    body = json.dumps({"repository": "acme/widgets", "id": "delivery-7"}).encode()
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    response = await client.request(
        method,
        f"/api/v1/triggers/ingress/pilot/{public_id}",
        params={"proof": secret, "challenge": "verified-challenge"},
        content=body,
        headers={"x-pilot-signature": signature},
    )
    assert response.status_code == 404
    assert ingress_audit.await_args.kwargs["accepted"] is False
    assert ingress_audit.await_args.kwargs["reason"] == REASON_VERIFIER_ERROR
    async with session_scope() as session:
        assert not (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger.id))).all()
        assert not (
            await session.exec(select(TriggerSourceVersion).where(TriggerSourceVersion.trigger_id == trigger.id))
        ).all()
        assert (await session.get(Trigger, trigger.id)).provider_state == {}


@pytest.mark.parametrize("mechanism", ["microsoft.graph_change_notifications", "pilot.other_webhook"])
async def test_ingress_url_requires_this_kinds_push_mechanism(
    pilot, trigger_owner, owned_flow, client, monkeypatch, mechanism
):
    from langflow.services.auth.utils import create_token
    from langflow.services.triggers.ingress.intake import resolve_target
    from langflow.services.triggers.providers.registry import push_mechanisms

    other_kind = replace(
        pilot.provider.kinds[0],
        kind="pilot.other",
        component="PilotOnOtherTriggerComponent",
        push_mechanism="pilot.other_webhook",
    )
    provider = replace(pilot.provider, kinds=(*pilot.provider.kinds, other_kind))
    monkeypatch.setattr(registry, "all_providers", lambda: (provider,))
    assert mechanism in push_mechanisms(), "The regression must use a registered push mechanism"
    await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        public_id = row.public_id
        session_version = (await session.get(User, trigger_owner)).session_version
    token = create_token(
        data={"sub": str(trigger_owner), "type": "access", "session_version": session_version},
        expires_delta=timedelta(minutes=5),
    )
    headers = {"Authorization": f"Bearer {token}"}
    assert (await client.get(f"/api/v1/triggers/{trigger.id}/ingress", headers=headers)).status_code == 200
    async with session_scope() as session:
        assert await resolve_target(session, provider="pilot", public_id=public_id) is not None
        row = await session.get(Trigger, trigger.id)
        row.config = {**row.config, "mechanism_id": mechanism}
        session.add(row)
    response = await client.get(f"/api/v1/triggers/{trigger.id}/ingress", headers=headers)
    assert response.status_code == 409
    async with session_scope() as session:
        assert await resolve_target(session, provider="pilot", public_id=public_id) is None


@pytest.mark.parametrize("failure", ["missing-id", "oversized-version", "foreign-provider"])
async def test_ingress_rejects_invalid_canonical_items_without_partial_delivery(
    pilot, trigger_owner, owned_flow, client, monkeypatch, failure
):
    from langflow.services.auth.utils import decrypt_api_key
    from langflow.services.database.models.trigger.model import TriggerSourceVersion

    good = {"provider": "pilot", "resource": "items", "id": "1", "version": "1", "data": {}}
    malformed = {**good, "id": "2"}
    if failure == "missing-id":
        malformed.pop("id")
    elif failure == "oversized-version":
        malformed["version"] = "x" * 256
    else:
        malformed["provider"] = "other"

    def verify(request, secrets, *, tolerance_s):
        result = pilot.provider.verify(request, secrets, tolerance_s=tolerance_s)
        return replace(result, source_items=(good, malformed))

    provider = replace(pilot.provider, verify=verify)
    monkeypatch.setattr(registry, "all_providers", lambda: (provider,))
    await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        secret = decrypt_api_key(row.signing_secret_encrypted)
        public_id = row.public_id
    body = json.dumps({"repository": "acme/widgets", "id": "delivery-7"}).encode()
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    response = await client.post(
        f"/api/v1/triggers/ingress/pilot/{public_id}", content=body, headers={"x-pilot-signature": signature}
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "Not found"}
    async with session_scope() as session:
        assert not (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger.id))).all()
        assert not (
            await session.exec(select(TriggerSourceVersion).where(TriggerSourceVersion.trigger_id == trigger.id))
        ).all()
        assert (await session.get(Trigger, trigger.id)).provider_state == {}


@pytest.mark.parametrize("failure", ["missing-id", "oversized-version", "foreign-provider"])
async def test_collector_rejects_invalid_canonical_items(pilot, monkeypatch, failure):
    from langflow.services.triggers.source_poll import SourceRound, collect_source

    item = {"provider": "pilot", "resource": "items", "id": "1", "version": "1", "data": {}}
    if failure == "missing-id":
        item.pop("id")
    elif failure == "oversized-version":
        item["version"] = "x" * 256
    else:
        item["provider"] = "other"

    async def collect(trigger, _lease):
        return SourceRound(
            items=[item],
            cursor={"offset": 2},
            previous_cursor={},
            baseline=False,
            snapshot_resource=None,
            connection_id=trigger.connection_id,
            mechanism_id="pilot.poll",
        )

    provider = replace(
        pilot.provider, collect=collect, kinds=(replace(pilot.provider.kinds[0], poll_mechanism="pilot.poll"),)
    )
    monkeypatch.setattr(registry, "all_providers", lambda: (provider,))
    trigger = Trigger(
        id=uuid4(),
        flow_id=uuid4(),
        user_id=uuid4(),
        name="Pilot",
        kind="pilot.item",
        provider="pilot",
        config={"mechanism_id": "pilot.poll"},
        provider_state={},
    )
    with pytest.raises(ValueError, match="source item"):
        await collect_source(trigger, None)
    assert trigger.provider_state == {}


async def test_polling_prepare_claim_is_cleaned_up_on_pause(pilot, trigger_owner, owned_flow, monkeypatch):
    async def collect(_trigger, _lease):
        pytest.fail("Enabling a polling source should not collect inside its write transaction")

    provider = replace(
        pilot.provider, collect=collect, kinds=(replace(pilot.provider.kinds[0], poll_mechanism="pilot.poll"),)
    )
    monkeypatch.setattr(registry, "all_providers", lambda: (provider,))
    await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        row.config = {**row.config, "delivery_mode": "poll"}
        session.add(row)
        await session.flush()
        await TriggerService().enable_and_activate(session, row=row)
        assert row.state == "active"
        assert row.config["mechanism_id"] == "pilot.poll"
        await TriggerService().disable(session, row=row)
    assert pilot.prepared == [trigger.id]
    assert pilot.provisions == []
    assert await run_cleanup_pass() == 1
    assert pilot.deleted == [f"pilot:{trigger.id}"]


@pytest.mark.parametrize("uncertain_first_create", [False, True])
async def test_push_provisioning_recovers_pending_claims_and_reuses_completed_subscriptions(
    pilot, trigger_owner, owned_flow, monkeypatch, uncertain_first_create
):
    remote_callbacks = set()
    provisions = []

    async def provision(session, trigger):
        provisions.append(trigger.id)
        claim = (
            await session.exec(select(TriggerSubscription).where(TriggerSubscription.trigger_id == trigger.id))
        ).one()
        assert claim.state == "pending"
        # A provider must reconcile an uncertain create by stable callback
        # identity before creating another remote object.
        remote_callbacks.add(trigger.public_id)
        if uncertain_first_create and len(provisions) == 1:
            msg = "The provider accepted the callback but its response timed out."
            raise TimeoutError(msg)
        return await pilot.provider.provision(session, trigger)

    monkeypatch.setattr(registry, "all_providers", lambda: (replace(pilot.provider, provision=provision),))
    await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    if uncertain_first_create:
        async with session_scope() as session:
            row = await session.get(Trigger, trigger.id)
            with pytest.raises(ValueError, match="Source activation failed"):
                await TriggerService().enable_and_activate(session, row=row)
        async with session_scope() as session:
            assert (await session.get(Trigger, trigger.id)).state == "error"
            claim = (
                await session.exec(select(TriggerSubscription).where(TriggerSubscription.trigger_id == trigger.id))
            ).one()
            assert claim.state == "pending"
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        assert row.state == "active"
    completed_calls = len(provisions)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        assert row.state == "active"
        subscriptions = (
            await session.exec(select(TriggerSubscription).where(TriggerSubscription.trigger_id == trigger.id))
        ).all()
        assert len(subscriptions) == 1
        assert subscriptions[0].state == "active"
    assert len(provisions) == completed_calls == (2 if uncertain_first_create else 1)
    assert len(remote_callbacks) == 1


@pytest.mark.parametrize("provider_change", ["removed", "replaced", "renewal-removed"])
async def test_renewal_uses_only_the_current_installed_provider(
    pilot, trigger_owner, owned_flow, monkeypatch, provider_change
):
    from langflow.services.triggers import subscriptions

    calls = []

    async def old_renew(_session, _subscription):
        calls.append("old")
        return datetime.now(timezone.utc) + timedelta(days=1)

    async def current_renew(_session, _subscription):
        calls.append("current")
        return datetime.now(timezone.utc) + timedelta(days=2)

    available = [replace(pilot.provider, renew=old_renew)]
    monkeypatch.setattr(registry, "all_providers", lambda: tuple(available))
    monkeypatch.setattr(subscriptions, "_RENEWERS", {})
    monkeypatch.setattr(subscriptions, "_REVOKERS", {})
    await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        subscription = (
            await session.exec(select(TriggerSubscription).where(TriggerSubscription.trigger_id == trigger.id))
        ).one()
        subscription.expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
        subscription.renew_after = datetime.now(timezone.utc) - timedelta(minutes=1)
        session.add(subscription)
        previous_expiry = subscription.expires_at
        subscription_id = subscription.id

    # A long-lived process already discovered this provider before the
    # operator reloads the validated bundle catalog.
    subscriptions._ensure_source_handlers("pilot")
    assert "pilot" in subscriptions.registered_renewers()
    available[:] = (
        []
        if provider_change == "removed"
        else [replace(pilot.provider, renew=current_renew if provider_change == "replaced" else None)]
    )
    assert await subscriptions.run_renewal_pass(owner="replica-a") == (provider_change == "replaced")
    assert calls == (["current"] if provider_change == "replaced" else [])
    async with session_scope() as session:
        subscription = await session.get(TriggerSubscription, subscription_id)
        assert subscription.state == "active"
        assert subscription.lease_owner is None
        assert subscription.lease_until is None
        assert "renew_failures" not in subscription.provider_state
        if provider_change != "replaced":
            assert subscription.expires_at.replace(tzinfo=timezone.utc) == previous_expiry


@pytest.mark.parametrize("node_status", ["present", "removed", "replaced-with-core-node"])
async def test_save_with_unavailable_provider_preserves_only_present_bundle_nodes(
    pilot, trigger_owner, owned_flow, monkeypatch, node_status
):
    from langflow.services.triggers import subscriptions
    from langflow.services.triggers.reconciliation import NODE_REMOVED_ERROR

    await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        before = row.model_dump()
    available = registry.all_providers
    monkeypatch.setattr(registry, "all_providers", lambda: ())
    monkeypatch.setattr(subscriptions, "_REVOKERS", {})
    data = {"nodes": [], "edges": []}
    if node_status != "removed":
        data["nodes"] = [
            {
                "id": "pilot-source",
                "data": {
                    "type": "ext:pilot:PilotOnItemTriggerComponent@official"
                    if node_status == "present"
                    else "TextInput",
                    "node": {"template": {}},
                },
            }
        ]
    async with session_scope() as session:
        touched = await reconcile_flow_triggers(session, flow_id=owned_flow, owner_id=trigger_owner, flow_data=data)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        subscription = (
            await session.exec(select(TriggerSubscription).where(TriggerSubscription.trigger_id == trigger.id))
        ).one()
        cleanup = (await session.exec(select(TriggerCleanup).where(TriggerCleanup.trigger_id == trigger.id))).all()
        if node_status == "present":
            assert touched == 0
            assert row.model_dump() == before
            assert subscription.state == "active"
            assert cleanup == []
        else:
            assert touched == 1
            assert row.state == "paused"
            assert row.last_error == NODE_REMOVED_ERROR
            assert subscription.state == "expired"
            assert len(cleanup) == 1
            assert cleanup[0].provider_subscription_id == f"pilot:{trigger.id}"
    monkeypatch.setattr(registry, "all_providers", available)
    if node_status != "present":
        assert await run_cleanup_pass() == 1
        assert pilot.deleted == [f"pilot:{trigger.id}"]


async def test_loaded_poll_provider_runs_through_supervisor_and_commits_cursor(
    pilot, trigger_owner, owned_flow, monkeypatch
):
    from langflow.services.triggers.listeners import adapters
    from langflow.services.triggers.listeners.supervisor import ListenerSupervisor
    from langflow.services.triggers.source_poll import SourceRound

    collected = asyncio.Event()

    async def collect(trigger, lease):
        assert lease.ref.provider == "pilot"
        collected.set()
        return SourceRound(
            items=[{"provider": "pilot", "resource": "items", "id": "7", "version": "1", "data": {"name": "Item"}}],
            cursor={"offset": 8},
            previous_cursor={},
            baseline=False,
            snapshot_resource=None,
            connection_id=trigger.connection_id,
            mechanism_id=trigger.config["mechanism_id"],
        )

    provider = replace(
        pilot.provider, collect=collect, kinds=(replace(pilot.provider.kinds[0], poll_mechanism="pilot.poll"),)
    )
    monkeypatch.setattr(registry, "all_providers", lambda: (provider,))
    monkeypatch.setattr(adapters, "_REGISTRY", {})
    connection = await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        row.config = {**row.config, "delivery_mode": "poll"}
        session.add(row)
        await session.flush()
        await TriggerService().enable_and_activate(session, row=row)

    adapters.register_builtin_adapters()
    supervisor = ListenerSupervisor(holder="pilot-listener")

    async def wait_for_delivery():
        while True:
            async with session_scope() as session:
                events = (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger.id))).all()
                if events:
                    row = await session.get(Trigger, trigger.id)
                    assert row.provider_state == {"offset": 8}
                    assert len(events) == 1
                    assert events[0].payload["id"] == "7"
                    return
            await asyncio.sleep(0.01)

    try:
        await supervisor.reconcile()
        assert connection.id in supervisor.workers
        assert isinstance(supervisor.workers[connection.id].adapter, adapters.ProviderSourcePollAdapter)
        await asyncio.wait_for(collected.wait(), timeout=5)
        await asyncio.wait_for(wait_for_delivery(), timeout=5)
    finally:
        await supervisor.stop()


@pytest.mark.parametrize("failure", ["unknown-provider", "wrong-kind", "unsupported-mechanism", "unloaded-provider"])
async def test_poll_adapter_rejects_unsupported_or_unloaded_extension_before_io(pilot, monkeypatch, failure):
    from langflow.services.triggers.listeners import adapters

    async def collect(_trigger, _lease):
        pytest.fail("An unsupported snapshot reached its provider")

    provider = replace(
        pilot.provider, collect=collect, kinds=(replace(pilot.provider.kinds[0], poll_mechanism="pilot.poll"),)
    )
    monkeypatch.setattr(registry, "all_providers", lambda: (provider,) if failure != "unloaded-provider" else ())
    snapshot = adapters.ListenerTrigger(
        id=uuid4(),
        flow_id=uuid4(),
        user_id=uuid4(),
        kind="pilot.unknown" if failure == "wrong-kind" else "pilot.item",
        provider="unknown" if failure == "unknown-provider" else "pilot",
        mechanism_id="pilot.webhook" if failure == "unsupported-mechanism" else "pilot.poll",
    )
    # No connection_id or callbacks: any attempt to touch the database fails.
    ctx = SimpleNamespace(triggers=[snapshot], stopping=asyncio.Event())
    assert await adapters.ProviderSourcePollAdapter(interval_s=30).poll(ctx) == 0


@pytest.mark.parametrize("failure", ["foreign-owner", "consent", "identity", "policy"])
async def test_activation_enforces_owner_consent_identity_and_policy(pilot, trigger_owner, owned_flow, failure):
    owner_id = trigger_owner
    if failure == "foreign-owner":
        async with session_scope() as session:
            other = User(username=f"pilot-other-{uuid4().hex}", password="not-a-login", is_active=True)  # noqa: S106
            session.add(other)
            await session.flush()
            owner_id = other.id
    await _connection(owner_id, allow=failure != "consent", identity="bot" if failure == "identity" else "service")
    trigger = await _reconcile(owned_flow, trigger_owner)
    bundle = get_policy_bundle_service()
    original = bundle.snapshot
    if failure == "policy":
        bundle.publish(
            replace(
                original,
                revision=original.revision + 1,
                initialized=True,
                blocked_integration_action_keys=frozenset({"integrations.pilot.trigger.item"}),
            )
        )
        get_integration_policy_service().invalidate()
    try:
        async with session_scope() as session:
            row = await session.get(Trigger, trigger.id)
            with pytest.raises((ValueError, IntegrationPolicyBlockedError)):
                await TriggerService().enable_and_activate(session, row=row)
        assert pilot.provisions == []
    finally:
        bundle.publish(replace(original, revision=bundle.snapshot.revision + 1))
        get_integration_policy_service().invalidate()


@pytest.mark.usefixtures("pilot")
async def test_provider_dispatch_policy_block_does_not_require_reconnecting_credentials(
    trigger_owner, owned_flow, client, fake_background_service
):
    from langflow.services.auth.utils import decrypt_api_key
    from langflow.services.database.models.connection.model import Connection

    connection = await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        secret = decrypt_api_key(row.signing_secret_encrypted)
        public_id = row.public_id
    bundle = get_policy_bundle_service()
    original = bundle.snapshot

    async def deliver(item_id):
        body = json.dumps({"repository": "acme/widgets", "id": item_id}).encode()
        signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        response = await client.post(
            f"/api/v1/triggers/ingress/pilot/{public_id}", content=body, headers={"x-pilot-signature": signature}
        )
        assert response.status_code == 202

    try:
        bundle.publish(
            replace(
                original,
                revision=original.revision + 1,
                initialized=True,
                blocked_integration_action_keys=frozenset({"integrations.pilot.trigger.item"}),
            )
        )
        get_integration_policy_service().invalidate()
        await deliver("while-blocked")
        assert await dispatcher.run_once(owner="pilot-policy-test") == 0
        assert fake_background_service.submits == []
        async with session_scope() as session:
            row = await session.get(Trigger, trigger.id)
            assert row.state == "active"
            assert row.last_error == "policy-blocked"
            assert (await session.get(Connection, connection.id)).status == "ready"
            event = (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger.id))).one()
            assert event.state == "failed"
            assert event.error == "policy-blocked"
        bundle.publish(replace(original, revision=bundle.snapshot.revision + 1))
        get_integration_policy_service().invalidate()
        await deliver("after-unblock")
        assert await dispatcher.run_once(owner="pilot-policy-test") == 1
        assert len(fake_background_service.submits) == 1
        async with session_scope() as session:
            row = await session.get(Trigger, trigger.id)
            assert row.state == "active"
            assert row.last_error is None
            assert (await session.get(Connection, connection.id)).status == "ready"
    finally:
        bundle.publish(replace(original, revision=bundle.snapshot.revision + 1))
        get_integration_policy_service().invalidate()


@pytest.mark.usefixtures("pilot")
@pytest.mark.parametrize("source_hint", [False, True])
async def test_unloaded_provider_keeps_queued_delivery_until_reload(
    pilot, trigger_owner, owned_flow, client, fake_background_service, monkeypatch, source_hint
):
    from langflow.services.auth.utils import decrypt_api_key
    from langflow.services.database.models.connection.model import Connection
    from langflow.services.triggers.source_delivery import SOURCE_HINT_FIELD

    connection = await _connection(trigger_owner)
    trigger = await _reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        await TriggerService().enable_and_activate(session, row=row)
        secret = decrypt_api_key(row.signing_secret_encrypted)
        public_id = row.public_id
    body = json.dumps({"repository": "acme/widgets", "id": "before-provider-unload"}).encode()
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    response = await client.post(
        f"/api/v1/triggers/ingress/pilot/{public_id}", content=body, headers={"x-pilot-signature": signature}
    )
    assert response.status_code == 202
    async with session_scope() as session:
        event = (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger.id))).one()
        if source_hint:
            event.payload = {**event.payload, SOURCE_HINT_FIELD: True}
            session.add(event)
        event_id = event.id
    monkeypatch.setattr(registry, "all_providers", lambda: ())
    for _ in range(2):
        assert await dispatcher.run_once(owner="pilot-reload-test") == 0
        async with session_scope() as session:
            row = await session.get(Trigger, trigger.id)
            assert row.state == "active"
            assert row.last_error == "provider-unavailable"
            assert (await session.get(Connection, connection.id)).status == "ready"
            event = await session.get(TriggerEvent, event_id)
            assert event.state == "pending"
            assert event.error == "provider-unavailable"
            assert event.attempt == 0
            assert event.lease_owner is None
            assert event.available_at.replace(tzinfo=timezone.utc) > datetime.now(timezone.utc)
            event.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            session.add(event)
    assert fake_background_service.submits == []
    monkeypatch.setattr(registry, "all_providers", lambda: (pilot.provider,))
    if source_hint:
        # Observe the same queued wakeup reaching its registered collector after reload.
        expanded = []

        async def reconcile(trigger_id, **_kwargs):
            expanded.append(trigger_id)

        monkeypatch.setattr(source_runtime, "reconcile_source", reconcile)
    assert await dispatcher.run_once(owner="pilot-reload-test") == (0 if source_hint else 1)
    async with session_scope() as session:
        event = await session.get(TriggerEvent, event_id)
        assert event.state == ("completed" if source_hint else "dispatched")
        assert event.error is None
        assert (await session.get(Trigger, trigger.id)).last_error is None
    if source_hint:
        assert expanded == [trigger.id]
    else:
        assert len(fake_background_service.submits) == 1


@pytest.mark.usefixtures("pilot")
async def test_source_http_rejects_foreign_origin_before_credential_resolution():
    class Lease:
        ref = ConnectionRef(provider="pilot", name="work")

        async def get_token(self):
            pytest.fail("A forbidden destination resolved credentials")

    with pytest.raises(ValueError, match="not allowed"):
        SourceHTTP(Lease(), origin="https://attacker.example")
    async with SourceHTTP(
        Lease(),
        origin="https://api.pilot.example",
        transport=httpx.MockTransport(lambda _request: pytest.fail("A forbidden continuation reached HTTP")),
    ) as source:
        with pytest.raises(ValueError, match="left its API origin"):
            await source.request("GET", "https://attacker.example/private")


@pytest.mark.parametrize("requires_expiry", [False, True])
@pytest.mark.parametrize("capability_context", ["desktop", "self_managed"])
async def test_catalog_advertises_only_the_trusted_manual_expiry_requirement(
    pilot, client, logged_in_headers, monkeypatch, requires_expiry, capability_context
):
    from lfx.extension import bundle_registry

    record = bundle_registry.get_default_registry().snapshot()["pilot"]
    owner = record.integrations[0]
    manifest = owner.capability_manifest
    capability = manifest.capabilities[0].model_copy(update={"deployment_contexts": (capability_context,)})
    owner = replace(owner, capability_manifest=manifest.model_copy(update={"capabilities": (capability,)}))
    record = replace(record, integrations=(owner,))
    monkeypatch.setattr(
        bundle_registry,
        "get_default_registry",
        lambda: SimpleNamespace(snapshot=lambda: {"pilot": record}, list_integrations=lambda: [owner]),
    )
    provider = replace(pilot.provider, manual_token_requires_expiry=requires_expiry)
    monkeypatch.setattr(registry, "all_providers", lambda: (provider,))
    response = await client.get("/api/v1/integrations", headers=logged_in_headers)
    assert response.status_code == 200, response.text
    listed = next(item for item in response.json()["providers"] if item["provider_id"] == "pilot")
    expected = [{"id": "pilot-token", "identity": "service", "required_scopes": [], "requires_expiry": requires_expiry}]
    assert listed["manual_token_profiles"] == (expected if capability_context == "self_managed" else [])


@pytest.mark.parametrize("invalid_expiry", [None, "2000-01-01T00:00:00Z", "2100-01-01T00:00:00"])
async def test_expiring_manual_credentials_require_a_future_timezone_aware_expiration(
    pilot, trigger_owner, monkeypatch, invalid_expiry
):
    from langflow.services.connection.slack_credentials import ManualCredentialError
    from langflow.services.database.models.connection.model import Connection

    provider = replace(pilot.provider, manual_token_requires_expiry=True)
    monkeypatch.setattr(registry, "all_providers", lambda: (provider,))
    fields = {
        "provider_key": "pilot",
        "name": "expiring",
        "display_name": "Expiring token",
        "executing_identity": {"identity": "service"},
    }
    async with session_scope() as session:
        user = await session.get(User, trigger_owner)
        payload = ConnectionCreate(
            **fields, credentials={"access_token": "synthetic-expiring-credential", "expires_at": invalid_expiry}
        )
        with pytest.raises(ManualCredentialError, match="future token expiration time with a time zone"):
            await DatabaseConnectionResolverService().create(session, user=user, payload=payload)
        assert not (await session.exec(select(Connection).where(Connection.owner_id == trigger_owner))).all()
        valid = datetime.now(timezone.utc) + timedelta(hours=1)
        connection = await DatabaseConnectionResolverService().create(
            session,
            user=user,
            payload=ConnectionCreate(
                **fields, credentials={"access_token": "synthetic-expiring-credential", "expires_at": valid}
            ),
        )
        assert connection.status == "ready"
        assert connection.has_credentials
