"""Shared receivers: one provider callback address used by several triggers.

A synthetic provider opts in to ``shared_ingress`` and ``release``. These tests
drive the real ingress route, ledger, and subscription lifecycle against it and
pin what the core promises before any real provider adopts the hooks:

* a verified delivery reaches every matching member in one commit, and every
  refusal still looks like every other refusal;
* a member that changed while a delivery was in flight is skipped without
  failing the others;
* a leaving trigger cannot take a shared receiver away from the others, on any
  path that retires subscriptions;
* deleting several members at once never hands the receiver to a trigger that
  is about to be deleted, and never deletes a live receiver without cleanup.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langflow.services.database.models.connection.model import Connection
from langflow.services.database.models.trigger.model import Trigger, TriggerCleanup, TriggerEvent, TriggerSubscription
from langflow.services.deps import get_settings_service, session_scope
from langflow.services.triggers import cleanup, source_delivery, source_runtime, subscriptions
from langflow.services.triggers.ingress import intake
from langflow.services.triggers.ingress import shared as shared_ingress
from langflow.services.triggers.ingress.shared import SharedDelivery, SharedRoute
from langflow.services.triggers.ingress.verifiers import IngressRejected
from langflow.services.triggers.providers import registry
from langflow.services.triggers.service import TriggerService
from sqlmodel import col, delete, select, update

if TYPE_CHECKING:
    from httpx import AsyncClient

pytestmark = pytest.mark.no_blockbuster

SECRET = "shared-receiver-secret"  # noqa: S105 - test fixture  # pragma: allowlist secret
MECHANISM = "pilot.webhook"
NOT_FOUND = {"detail": "Not found"}
BAD_SIGNATURE = "bad_signature"


def _sign(body: bytes) -> str:
    return hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


def _item(body: dict, *, provider: str = "pilot", **overrides) -> dict:
    item = {
        "provider": provider,
        "resource": "account",
        "id": body["id"],
        "version": "1",
        "data": {"topic": body["topic"], "text": body.get("text", "")},
    }
    item.update(overrides)
    return item


@pytest.fixture
def shared(monkeypatch, client):  # noqa: ARG001 - the app must exist before the provider is installed
    """Install a provider whose one receiver serves every ``pilot.item`` trigger.

    Members are chosen the way a real provider would: every active or pending
    trigger on the provider, routed by its ``topic``. ``release`` follows the
    documented contract: it hands the receiver to another live member, and
    retires it when none is left. ``state`` lets a test replace the routing or
    the release behavior.
    """
    receiver = f"account:{uuid4().hex[:12]}"
    public_id = uuid4().hex
    state = SimpleNamespace(
        hook_bodies=[],
        released=[],
        # "handoff" follows the contract. "keep" answers True without moving
        # the row, as a buggy provider would.
        release_mode="handoff",
        provisioned=[],
        pause_during_provision=False,
        routes=None,
        delivery=None,
    )

    async def members(session) -> list[Trigger]:
        statement = (
            select(Trigger)
            .where(Trigger.provider == "pilot", col(Trigger.state).in_(["active", "pending"]))
            .order_by(col(Trigger.id))
        )
        return list((await session.exec(statement)).all())

    async def live_receiver(session) -> TriggerSubscription | None:
        statement = (
            select(TriggerSubscription)
            .where(
                TriggerSubscription.provider == "pilot",
                TriggerSubscription.provider_subscription_id == receiver,
                TriggerSubscription.state != "expired",
            )
            .with_for_update()
        )
        return (await session.exec(statement)).first()

    async def shared_ingress_hook(session, request, address):  # noqa: ARG001 - verification needs no database
        state.hook_bodies.append(request.body)
        if request.method == "GET":
            if not hmac.compare_digest(request.query.get("proof", ""), SECRET):
                raise IngressRejected(BAD_SIGNATURE)
            if address != public_id:
                return None
            return SharedDelivery(receiver=receiver, handshake=request.query.get("challenge", ""))
        if not hmac.compare_digest(_sign(request.body), request.header("x-pilot-signature") or ""):
            raise IngressRejected(BAD_SIGNATURE)
        if address != public_id:
            return None
        if state.delivery is not None:
            return state.delivery
        body = json.loads(request.body)

        async def routes(session):
            if state.routes is not None:
                return await state.routes(session, body)
            return [
                SharedRoute(
                    trigger_id=member.id,
                    items=(_item(body),) if (member.config or {}).get("topic") == body["topic"] else (),
                    expected_config=dict(member.config or {}),
                    expected_connection_id=member.connection_id,
                )
                for member in await members(session)
            ]

        return SharedDelivery(
            receiver=receiver, routes=routes, response_status=200, response_media_type="text/plain", response_body=""
        )

    async def release(session, row, trigger):
        state.released.append((row.id if row is not None else None, trigger.id))
        if state.release_mode == "keep":
            return True
        receiver_row = row if row is not None else await live_receiver(session)
        if receiver_row is None:
            return False
        holder = await session.get(Trigger, receiver_row.trigger_id)
        holder_live = holder is not None and holder.id != trigger.id and holder.state in {"active", "pending"}
        if row is None and holder_live:
            # Another live member holds the receiver; nothing changes.
            return False
        heir = next((candidate for candidate in await members(session) if candidate.id != trigger.id), None)
        if heir is None:
            if row is None:
                # The holder is gone and so is every other member.
                await subscriptions.retire_subscription(session, receiver_row, trigger=None)
            return False
        receiver_row.trigger_id = heir.id
        receiver_row.connection_id = heir.connection_id
        session.add(receiver_row)
        await session.flush()
        return True

    async def provision(session, trigger):
        state.provisioned.append(trigger.id)
        row = await subscriptions.upsert_subscription(
            session,
            trigger_id=trigger.id,
            connection_id=trigger.connection_id,
            provider="pilot",
            provider_subscription_id=receiver,
            client_state_digest=None,
            expires_at=None,
        )
        if state.pause_during_provision:
            # Another request paused the trigger while the remote call ran.
            trigger.state = "paused"
            session.add(trigger)
            await session.flush()
        return row

    def verify(_request, _secrets, *, tolerance_s):  # noqa: ARG001
        raise IngressRejected(BAD_SIGNATURE)

    provider = registry.TriggerProvider(
        provider_id="pilot",
        bundle="pilot",
        normalize_config=lambda _kind, raw: dict(raw),
        kinds=(
            registry.TriggerKind(
                kind="pilot.item",
                component="PilotOnItemTriggerComponent",
                display_name="Pilot On Item",
                config_fields=("connection", "topic", "delivery_mode"),
                push_mechanism=MECHANISM,
                identity="service",
            ),
        ),
        verify=verify,
        provision=provision,
        shared_ingress=shared_ingress_hook,
        release=release,
    )
    monkeypatch.setattr(registry, "all_providers", lambda: (provider,))
    audit = AsyncMock(wraps=shared_ingress.audit_delivery)
    monkeypatch.setattr(shared_ingress, "audit_delivery", audit)
    return SimpleNamespace(
        provider=provider,
        receiver=receiver,
        public_id=public_id,
        url=f"/api/v1/triggers/ingress/pilot/{public_id}",
        state=state,
        audit=audit,
    )


@pytest.fixture
def member(make_trigger):
    async def _make(topic: str = "orders", **overrides):
        fields = {
            "kind": "pilot.item",
            "provider": "pilot",
            "config": {"mechanism_id": MECHANISM, "topic": topic},
        }
        fields.update(overrides)
        return await make_trigger(**fields)

    return _make


async def _deliver(client: AsyncClient, url: str, payload: dict, *, signature: str | None = None):
    body = json.dumps(payload).encode()
    return await client.post(url, content=body, headers={"x-pilot-signature": signature or _sign(body)})


async def _events(trigger_id) -> list[TriggerEvent]:
    async with session_scope() as session:
        return list((await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger_id))).all())


def _reasons(audit: AsyncMock) -> list[str | None]:
    return [call.kwargs.get("reason") for call in audit.await_args_list]


# --------------------------------------------------------------------------- #
# Fan-out
# --------------------------------------------------------------------------- #


async def test_one_verified_delivery_reaches_every_matching_member_once(client, shared, member) -> None:
    first = await member("orders")
    second = await member("orders")
    other = await member("refunds")

    payload = {"id": "item-1", "topic": "orders", "text": "hello"}
    for _ in range(2):
        response = await _deliver(client, shared.url, payload)
        assert response.status_code == 200, response.text
        assert response.text == ""

    assert len(await _events(first)) == len(await _events(second)) == 1
    assert await _events(other) == []
    accepted = [call.kwargs for call in shared.audit.await_args_list if call.kwargs["accepted"]]
    assert [(set(call["fanout"].matched), call["fanout"].created) for call in accepted] == [
        ({first, second}, 2),
        # The redelivery still matches; the per-member dedupe keys collapse it.
        ({first, second}, 0),
    ]
    assert {call["receiver"] for call in accepted} == {shared.receiver}


async def test_the_shared_branch_never_resolves_a_trigger_by_public_id(client, shared, member, monkeypatch) -> None:
    """The provider verifies first; the core never looks a trigger up for it."""

    async def resolve_target(*_args, **_kwargs):
        pytest.fail("A shared delivery resolved a trigger by public id")

    monkeypatch.setattr(intake, "resolve_target", resolve_target)
    trigger_id = await member()
    payload = {"id": "item-2", "topic": "orders"}

    response = await _deliver(client, shared.url, payload)

    assert response.status_code == 200, response.text
    assert shared.state.hook_bodies == [json.dumps(payload).encode()]
    assert len(await _events(trigger_id)) == 1


async def test_a_member_that_changed_mid_delivery_is_skipped_without_failing_the_others(client, shared, member) -> None:
    kept = await member()
    reconfigured = await member()
    paused = await member(state="paused")

    async def routes(session, body):  # noqa: ARG001
        return [
            SharedRoute(
                trigger_id=kept,
                items=(_item(body),),
                expected_config={"mechanism_id": MECHANISM, "topic": "orders"},
                expected_connection_id=None,
            ),
            # Read under an older filter than the one now stored.
            SharedRoute(
                trigger_id=reconfigured,
                items=(_item(body),),
                expected_config={"mechanism_id": MECHANISM, "topic": "old"},
                expected_connection_id=None,
            ),
            # Chosen before a pause that committed first.
            SharedRoute(
                trigger_id=paused,
                items=(_item(body),),
                expected_config={"mechanism_id": MECHANISM, "topic": "orders"},
                expected_connection_id=None,
            ),
        ]

    shared.state.routes = routes
    response = await _deliver(client, shared.url, {"id": "item-3", "topic": "orders"})

    assert response.status_code == 200, response.text
    assert len(await _events(kept)) == 1
    assert await _events(reconfigured) == []
    assert await _events(paused) == []
    fanout = shared.audit.await_args_list[-1].kwargs["fanout"]
    assert fanout.matched == (kept,)
    assert set(fanout.skipped) == {reconfigured, paused}


@pytest.mark.parametrize(
    ("read_with", "stored"),
    [
        pytest.param("first", "second", id="rebound"),
        pytest.param(None, "first", id="bound-after-read"),
        pytest.param("first", None, id="unbound-after-read"),
    ],
)
async def test_a_member_whose_connection_changed_mid_delivery_is_skipped(
    client, shared, member, trigger_owner, read_with, stored
) -> None:
    """Items chosen for one connection never reach a member now bound to another, even with the same config."""
    connections = {
        "first": await _connection(trigger_owner, status="ready"),
        "second": await _connection(trigger_owner, status="ready"),
        None: None,
    }
    kept = await member()
    rebound = await member(connection_id=connections[read_with])

    async def routes(session, body):
        listed = [
            SharedRoute(
                trigger_id=trigger_id,
                items=(_item(body),),
                expected_config={"mechanism_id": MECHANISM, "topic": "orders"},
                expected_connection_id=connection_id,
            )
            for trigger_id, connection_id in ((kept, None), (rebound, connections[read_with]))
        ]
        # The owner rebinds the member after the provider read it. The session
        # still holds the row it read, as it would after another transaction's commit.
        await session.exec(
            update(Trigger)
            .where(col(Trigger.id) == rebound)
            .values(connection_id=connections[stored])
            .execution_options(synchronize_session=False)
        )
        return listed

    shared.state.routes = routes
    response = await _deliver(client, shared.url, {"id": "item-3c", "topic": "orders"})

    assert response.status_code == 200, response.text
    assert len(await _events(kept)) == 1
    assert await _events(rebound) == []
    fanout = shared.audit.await_args_list[-1].kwargs["fanout"]
    assert fanout.matched == (kept,)
    assert fanout.skipped == (rebound,)


async def test_a_member_deleted_mid_delivery_is_reported_skipped_not_matched(client, shared, member) -> None:
    kept = await member()
    deleted = await member()
    loaded = []

    async def routes(session, body):
        listed = [
            SharedRoute(
                trigger_id=trigger_id,
                items=(_item(body),),
                expected_config={"mechanism_id": MECHANISM, "topic": "orders"},
                expected_connection_id=None,
            )
            for trigger_id in (kept, deleted)
        ]
        # The member is loaded, then deleted, as by a deletion that commits
        # after the provider listed it. The session still holds the row.
        loaded.append(await session.get(Trigger, deleted))
        await session.exec(
            delete(Trigger).where(col(Trigger.id) == deleted).execution_options(synchronize_session=False)
        )
        return listed

    shared.state.routes = routes
    response = await _deliver(client, shared.url, {"id": "item-3d", "topic": "orders"})

    assert response.status_code == 200, response.text
    assert len(await _events(kept)) == 1
    fanout = shared.audit.await_args_list[-1].kwargs["fanout"]
    assert fanout.matched == (kept,)
    assert fanout.skipped == (deleted,)


async def test_a_route_cannot_write_to_a_trigger_outside_the_providers_push_mechanism(
    client, shared, member, make_trigger
) -> None:
    allowed = await member()
    schedule = await make_trigger(kind="schedule", config={})
    polling = await member(config={"mechanism_id": "pilot.poll", "topic": "orders"})

    async def routes(session, body):  # noqa: ARG001
        return [
            SharedRoute(
                trigger_id=trigger_id, items=(_item(body),), expected_config=config, expected_connection_id=None
            )
            for trigger_id, config in (
                (allowed, {"mechanism_id": MECHANISM, "topic": "orders"}),
                (schedule, {}),
                (polling, {"mechanism_id": "pilot.poll", "topic": "orders"}),
            )
        ]

    shared.state.routes = routes
    response = await _deliver(client, shared.url, {"id": "item-4", "topic": "orders"})

    assert response.status_code == 200, response.text
    assert len(await _events(allowed)) == 1
    assert await _events(schedule) == []
    assert await _events(polling) == []
    assert set(shared.audit.await_args_list[-1].kwargs["fanout"].skipped) == {schedule, polling}


async def test_an_invalid_route_rejects_the_whole_delivery_before_any_write(client, shared, member) -> None:
    valid = await member()
    broken = await member()

    async def routes(session, body):  # noqa: ARG001
        return [
            SharedRoute(
                trigger_id=valid,
                items=(_item(body),),
                expected_config={"mechanism_id": MECHANISM, "topic": "orders"},
                expected_connection_id=None,
            ),
            SharedRoute(
                trigger_id=broken,
                items=(_item(body, provider="other"),),
                expected_config={"mechanism_id": MECHANISM, "topic": "orders"},
                expected_connection_id=None,
            ),
        ]

    shared.state.routes = routes
    response = await _deliver(client, shared.url, {"id": "item-5", "topic": "orders"})

    assert response.status_code == 404
    assert response.json() == NOT_FOUND
    assert await _events(valid) == []
    assert _reasons(shared.audit)[-1] == "bad_payload"


async def test_a_storage_failure_rolls_back_every_member_and_lets_the_provider_retry(
    client, shared, member, monkeypatch
) -> None:
    first = await member()
    second = await member()
    real = source_delivery.append_and_advance
    calls = 0

    async def flaky(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            msg = "disk full"
            raise OSError(msg)
        return await real(*args, **kwargs)

    monkeypatch.setattr(source_delivery, "append_and_advance", flaky)
    payload = {"id": "item-6", "topic": "orders"}

    failed = await _deliver(client, shared.url, payload)
    assert failed.status_code == 404
    assert failed.json() == NOT_FOUND
    assert await _events(first) == []
    assert await _events(second) == []
    assert _reasons(shared.audit)[-1] == shared_ingress.REASON_STORAGE_FAILED

    retried = await _deliver(client, shared.url, payload)
    assert retried.status_code == 200, retried.text
    assert len(await _events(first)) == len(await _events(second)) == 1


async def test_the_acknowledgment_and_audit_follow_the_commit(client, shared, member, monkeypatch) -> None:
    trigger_id = await member()
    seen_at_audit: list[int] = []
    real = shared.audit

    async def audit(**kwargs):
        if kwargs["accepted"]:
            seen_at_audit.append(len(await _events(trigger_id)))
        await real(**kwargs)

    monkeypatch.setattr(shared_ingress, "audit_delivery", audit)

    response = await _deliver(client, shared.url, {"id": "item-7", "topic": "orders"})

    assert response.status_code == 200, response.text
    assert seen_at_audit == [1]


# --------------------------------------------------------------------------- #
# Refusals
# --------------------------------------------------------------------------- #


async def test_every_shared_refusal_looks_like_every_other_refusal(client, shared, member) -> None:
    trigger_id = await member()
    payload = {"id": "item-8", "topic": "orders"}
    body = json.dumps(payload).encode()

    unknown_provider = await client.post(f"/api/v1/triggers/ingress/dropbox/{uuid4().hex}", content=body)
    bad_signature = await _deliver(client, shared.url, payload, signature="0" * 64)
    unknown_receiver = await _deliver(client, f"/api/v1/triggers/ingress/pilot/{uuid4().hex}", payload)
    shared.state.delivery = SharedDelivery(receiver="not a receiver", routes=AsyncMock(return_value=[]))
    malformed = await _deliver(client, shared.url, payload)
    shared.state.delivery = SharedDelivery(
        receiver=shared.receiver, handshake="mixed", routes=AsyncMock(return_value=[])
    )
    mixed = await _deliver(client, shared.url, payload)
    responses = [unknown_provider, bad_signature, unknown_receiver, malformed, mixed]

    assert {response.status_code for response in responses} == {404}
    assert all(response.json() == NOT_FOUND for response in responses)
    assert await _events(trigger_id) == []
    assert _reasons(shared.audit) == [
        "bad_signature",
        shared_ingress.REASON_UNKNOWN_RECEIVER,
        "verifier_error",
        "verifier_error",
    ]


async def test_a_failing_hook_is_an_audited_404(client, shared, member, monkeypatch) -> None:
    trigger_id = await member()

    async def broken(*_args):
        msg = "provider bug"
        raise KeyError(msg)

    monkeypatch.setattr(registry, "all_providers", lambda: (replace(shared.provider, shared_ingress=broken),))

    response = await _deliver(client, shared.url, {"id": "item-9", "topic": "orders"})

    assert response.status_code == 404
    assert response.json() == NOT_FOUND
    assert await _events(trigger_id) == []
    assert _reasons(shared.audit) == ["verifier_error"]


async def test_an_oversized_body_is_refused_before_the_provider_sees_it(client, shared, member, monkeypatch) -> None:
    trigger_id = await member()
    monkeypatch.setattr(get_settings_service().settings, "trigger_ingress_max_body_bytes", 64)

    response = await _deliver(client, shared.url, {"id": "item-10", "topic": "orders", "text": "x" * 200})

    assert response.status_code == 404
    assert shared.state.hook_bodies == []
    assert await _events(trigger_id) == []
    assert _reasons(shared.audit) == ["body_too_large"]


async def test_the_receiver_budget_is_charged_only_after_verification(client, shared, member, monkeypatch) -> None:
    """Unsigned requests cannot exhaust the budget the provider's real deliveries need."""
    settings = get_settings_service().settings
    monkeypatch.setattr(settings, "trigger_ingress_rate_limit_per_minute", 1)
    monkeypatch.setattr(settings, "trigger_ingress_unknown_rate_limit_per_minute", 1)
    trigger_id = await member()

    probes = [
        await _deliver(client, shared.url, {"id": f"probe-{index}", "topic": "orders"}, signature="0" * 64)
        for index in range(3)
    ]
    accepted = await _deliver(client, shared.url, {"id": "item-11", "topic": "orders"})
    limited = await _deliver(client, shared.url, {"id": "item-12", "topic": "orders"})

    assert {probe.status_code for probe in probes} == {404}
    assert accepted.status_code == 200, accepted.text
    assert limited.status_code == 404
    assert limited.json() == NOT_FOUND
    assert [event.payload["data"]["topic"] for event in await _events(trigger_id)] == ["orders"]
    # The probes' audit rows stopped with the probing budget; the refusal of a
    # verified delivery is always recorded.
    assert _reasons(shared.audit).count("bad_signature") == 1
    assert _reasons(shared.audit)[-1] == "rate_limited"


async def test_a_get_handshake_proves_the_address_and_writes_nothing(client, shared, member) -> None:
    trigger_id = await member()

    accepted = await client.get(shared.url, params={"proof": SECRET, "challenge": "12345"})
    bad_proof = await client.get(shared.url, params={"proof": "wrong", "challenge": "12345"})
    unknown = await client.get(f"/api/v1/triggers/ingress/pilot/{uuid4().hex}", params={"proof": SECRET})

    assert accepted.status_code == 200
    assert accepted.text == "12345"
    assert accepted.headers["content-type"].startswith("text/plain")
    assert bad_proof.status_code == unknown.status_code == 404
    assert bad_proof.json() == unknown.json() == NOT_FOUND
    assert await _events(trigger_id) == []
    assert _reasons(shared.audit) == ["handshake", "bad_signature", shared_ingress.REASON_UNKNOWN_RECEIVER]


async def test_a_get_cannot_carry_routes(client, shared, member) -> None:
    trigger_id = await member()
    routes = AsyncMock(return_value=[])

    async def hook(session, request, address):  # noqa: ARG001
        return SharedDelivery(receiver=shared.receiver, routes=routes)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(registry, "all_providers", lambda: (replace(shared.provider, shared_ingress=hook),))
        response = await client.get(shared.url, params={"proof": SECRET})

    assert response.status_code == 404
    routes.assert_not_awaited()
    assert await _events(trigger_id) == []
    assert _reasons(shared.audit) == ["verifier_error"]


@pytest.mark.parametrize("method", ["POST", "GET"])
async def test_the_kill_switch_closes_the_shared_branch_before_the_provider_sees_it(
    client, shared, member, monkeypatch, method
) -> None:
    trigger_id = await member()
    monkeypatch.setattr(get_settings_service().settings, "trigger_ingress_enabled", False)

    if method == "POST":
        response = await _deliver(client, shared.url, {"id": "item-13", "topic": "orders"})
    else:
        response = await client.get(shared.url, params={"proof": SECRET, "challenge": "12345"})

    assert response.status_code == 404
    assert response.json() == NOT_FOUND
    assert shared.state.hook_bodies == []
    shared.audit.assert_not_awaited()
    assert await _events(trigger_id) == []


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"response_status": 500}, id="status-500"),
        pytest.param({"response_status": "200"}, id="status-not-int"),
        pytest.param({"response_status": 204, "response_body": "x"}, id="204-with-body"),
        pytest.param({"response_body": "x" * 5000}, id="body-over-4096-bytes"),
        pytest.param({"response_media_type": "text/html"}, id="unsupported-media-type"),
        pytest.param({"response_media_type": ["text/plain"]}, id="unhashable-media-type"),
        pytest.param({"routes": None, "handshake": "ok", "handshake_media_type": "text/html"}, id="handshake-html"),
        pytest.param(
            {"routes": None, "handshake": "ok", "handshake_media_type": ["text/plain"]},
            id="handshake-unhashable-media-type",
        ),
        pytest.param({"routes": None, "handshake": "x" * 5000}, id="handshake-over-4096-bytes"),
        # A handshake skips the event branch, but its acknowledgment fields are still the provider's answer.
        pytest.param({"routes": None, "handshake": "ok", "response_status": 500}, id="handshake-status-500"),
        pytest.param({"routes": None, "handshake": "ok", "response_body": "x" * 5000}, id="handshake-body-over-4096"),
        pytest.param(
            {"routes": None, "handshake": "ok", "response_media_type": "text/html"}, id="handshake-ack-media-type"
        ),
    ],
)
async def test_an_acknowledgment_outside_the_bounds_is_an_audited_404(client, shared, member, overrides) -> None:
    trigger_id = await member()
    routes = AsyncMock(return_value=[])
    fields = {
        "receiver": shared.receiver,
        "routes": routes,
        "response_status": 200,
        "response_media_type": "text/plain",
        "response_body": "",
    }
    fields.update(overrides)
    shared.state.delivery = SharedDelivery(**fields)

    response = await _deliver(client, shared.url, {"id": "item-14", "topic": "orders"})

    assert response.status_code == 404
    assert response.json() == NOT_FOUND
    routes.assert_not_awaited()
    assert await _events(trigger_id) == []
    assert _reasons(shared.audit) == ["verifier_error"]


async def test_members_are_locked_in_trigger_id_order(client, shared, member, monkeypatch) -> None:
    """Two deliveries to one receiver lock members in the same order, so they cannot deadlock."""
    trigger_ids = [await member() for _ in range(3)]
    real = source_delivery.append_and_advance
    locked: list = []

    async def spy(session, *, trigger_id, **kwargs):
        locked.append(trigger_id)
        return await real(session, trigger_id=trigger_id, **kwargs)

    async def routes(session, body):  # noqa: ARG001
        return [
            SharedRoute(
                trigger_id=trigger_id,
                items=(_item(body),),
                expected_config={"mechanism_id": MECHANISM, "topic": "orders"},
                expected_connection_id=None,
            )
            for trigger_id in sorted(trigger_ids, reverse=True)
        ]

    monkeypatch.setattr(source_delivery, "append_and_advance", spy)
    shared.state.routes = routes

    response = await _deliver(client, shared.url, {"id": "item-15", "topic": "orders"})

    assert response.status_code == 200, response.text
    assert locked == sorted(trigger_ids)
    assert shared.audit.await_args_list[-1].kwargs["fanout"].matched == tuple(sorted(trigger_ids))


# --------------------------------------------------------------------------- #
# Leaving a shared receiver
# --------------------------------------------------------------------------- #


async def _receiver_row(shared, *, holder, connection_id=None, state: str = "active") -> TriggerSubscription:
    async with session_scope() as session:
        row = TriggerSubscription(
            trigger_id=holder,
            connection_id=connection_id,
            provider="pilot",
            provider_subscription_id=shared.receiver,
            state=state,
        )
        session.add(row)
        await session.flush()
        await session.refresh(row)
        return row


async def _cleanups() -> list[TriggerCleanup]:
    async with session_scope() as session:
        return list((await session.exec(select(TriggerCleanup).where(TriggerCleanup.provider == "pilot"))).all())


async def test_pausing_the_holder_hands_the_receiver_on_instead_of_retiring_it(shared, member) -> None:
    holder = await member()
    heir = await member()
    row = await _receiver_row(shared, holder=holder)

    async with session_scope() as session:
        trigger = await session.get(Trigger, holder)
        await TriggerService().disable(session, row=trigger)

    async with session_scope() as session:
        kept = await session.get(TriggerSubscription, row.id)
        assert kept.state == "active"
        assert kept.trigger_id == heir
        assert (await session.get(Trigger, holder)).state == "paused"
    assert shared.state.released == [(row.id, holder)]
    assert await _cleanups() == []


async def test_a_release_that_keeps_the_row_on_the_leaving_trigger_retires_it(shared, member) -> None:
    """True promises another member took the row over; a row left in place is retired."""
    holder = await member()
    await member()
    row = await _receiver_row(shared, holder=holder)
    shared.state.release_mode = "keep"

    async with session_scope() as session:
        assert await subscriptions.revoke_for_trigger(session, trigger_id=holder) == 1

    async with session_scope() as session:
        retired = await session.get(TriggerSubscription, row.id)
        assert retired.state == "expired"
        assert retired.trigger_id == holder
    assert [cleanup.id for cleanup in await _cleanups()] == [row.id]


async def test_the_last_member_leaving_retires_the_receiver_with_one_cleanup(shared, member) -> None:
    holder = await member()
    row = await _receiver_row(shared, holder=holder)

    async with session_scope() as session:
        assert await subscriptions.revoke_for_trigger(session, trigger_id=holder) == 1

    async with session_scope() as session:
        retired = await session.get(TriggerSubscription, row.id)
        assert retired.state == "expired"
        assert retired.renew_after is None
    assert shared.state.released == [(row.id, holder)]
    assert [cleanup.id for cleanup in await _cleanups()] == [row.id]


async def test_a_member_that_holds_no_row_still_tells_its_provider_it_left(shared, member) -> None:
    holder = await member()
    leaving = await member()
    row = await _receiver_row(shared, holder=holder)

    async with session_scope() as session:
        assert await subscriptions.revoke_for_trigger(session, trigger_id=leaving) == 0

    assert shared.state.released == [(None, leaving)]
    async with session_scope() as session:
        assert (await session.get(TriggerSubscription, row.id)).state == "active"
    assert await _cleanups() == []


async def test_a_provider_without_release_keeps_the_existing_retirement(shared, member, monkeypatch) -> None:
    monkeypatch.setattr(registry, "all_providers", lambda: (replace(shared.provider, release=None),))
    holder = await member()
    row = await _receiver_row(shared, holder=holder)

    async with session_scope() as session:
        assert await subscriptions.revoke_for_trigger(session, trigger_id=holder) == 1

    async with session_scope() as session:
        assert (await session.get(TriggerSubscription, row.id)).state == "expired"
    assert shared.state.released == []
    assert [cleanup.id for cleanup in await _cleanups()] == [row.id]


async def _connection(owner_id, *, status: str):
    async with session_scope() as session:
        connection = Connection(
            provider_key="pilot",
            name=f"pilot_{uuid4().hex[:6]}",
            display_name="Pilot",
            ownership_mode="user",
            owner_id=owner_id,
            status=status,
            allow_non_interactive=True,
            executing_identity={"identity": "service"},
        )
        session.add(connection)
        await session.flush()
        return connection.id


async def test_losing_the_holders_connection_hands_the_receiver_on(shared, member, trigger_owner) -> None:
    connection_id = await _connection(trigger_owner, status="revoked")
    holder = await member(connection_id=connection_id)
    heir = await member()
    row = await _receiver_row(shared, holder=holder, connection_id=connection_id)

    async with session_scope() as session:
        assert await subscriptions.revoke_unusable_connections(session) == 0

    async with session_scope() as session:
        kept = await session.get(TriggerSubscription, row.id)
        assert kept.state == "active"
        assert kept.trigger_id == heir
        assert (await session.get(Trigger, holder)).state == "needs_reconnect"
        assert (await session.get(Trigger, heir)).state == "active"
    assert shared.state.released == [(row.id, holder)]
    assert await _cleanups() == []


async def test_a_member_that_lost_its_connection_is_released_and_told_to_reconnect(
    shared, member, make_trigger, trigger_owner
) -> None:
    """The sweep reaches members that hold no row, not only the holder."""
    revoked = await _connection(trigger_owner, status="revoked")
    holder = await member()
    stranded = await member(connection_id=revoked)
    row = await _receiver_row(shared, holder=holder)
    # A provider without shared receivers is left exactly as before.
    unshared = await make_trigger(kind="schedule", provider="other", config={}, connection_id=revoked)

    async with session_scope() as session:
        assert await subscriptions.revoke_unusable_connections(session) == 0

    async with session_scope() as session:
        assert (await session.get(Trigger, stranded)).state == "needs_reconnect"
        assert (await session.get(Trigger, holder)).state == "active"
        assert (await session.get(Trigger, unshared)).state == "active"
        kept = await session.get(TriggerSubscription, row.id)
        assert kept.state == "active"
        assert kept.trigger_id == holder
    assert shared.state.released == [(None, stranded)]
    assert await _cleanups() == []

    async with session_scope() as session:
        # A second sweep finds nothing left to do.
        assert await subscriptions.revoke_unusable_connections(session) == 0
    assert shared.state.released == [(None, stranded)]


@pytest.mark.parametrize("shares", [True, False], ids=["released", "no-release-hook"])
async def test_a_pause_during_provisioning_goes_through_release(shared, member, monkeypatch, shares) -> None:
    if not shares:
        monkeypatch.setattr(registry, "all_providers", lambda: (replace(shared.provider, release=None),))
    trigger_id = await member()
    heir = await member()
    shared.state.pause_during_provision = True

    await source_runtime.ensure_subscription(trigger_id)

    assert shared.state.provisioned == [trigger_id]
    async with session_scope() as session:
        row = (
            await session.exec(
                select(TriggerSubscription).where(TriggerSubscription.provider_subscription_id == shared.receiver)
            )
        ).one()
    if shares:
        assert shared.state.released == [(row.id, trigger_id)]
        assert row.state == "active"
        assert row.trigger_id == heir
        assert await _cleanups() == []
    else:
        assert shared.state.released == []
        assert row.state == "expired"
        assert [cleanup.id for cleanup in await _cleanups()] == [row.id]


# --------------------------------------------------------------------------- #
# Deleting several members at once
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("holder_first", [True, False], ids=["holder-first", "member-first"])
async def test_deleting_every_member_at_once_retires_the_receiver_with_one_cleanup(
    shared, member, holder_first
) -> None:
    """No member about to be deleted can take the receiver over and strand it."""
    holder = await member()
    other = await member()
    row = await _receiver_row(shared, holder=holder)
    batch = [holder, other] if holder_first else [other, holder]

    async with session_scope() as session:
        await cleanup.delete_triggers(session, trigger_ids=batch)

    async with session_scope() as session:
        assert await session.get(TriggerSubscription, row.id) is None
        assert await session.get(Trigger, holder) is None
        assert await session.get(Trigger, other) is None
    assert [intent.id for intent in await _cleanups()] == [row.id]


async def test_deleting_some_members_hands_the_receiver_to_one_that_stays(shared, member) -> None:
    holder = await member()
    leaving = await member()
    staying = await member()
    row = await _receiver_row(shared, holder=holder)

    async with session_scope() as session:
        await cleanup.delete_triggers(session, trigger_ids=[holder, leaving])

    async with session_scope() as session:
        kept = await session.get(TriggerSubscription, row.id)
        assert kept is not None
        assert kept.state == "active"
        assert kept.trigger_id == staying
    assert await _cleanups() == []


async def test_deleting_the_holder_keeps_a_row_the_provider_handed_on(shared, member) -> None:
    holder = await member()
    heir = await member()
    row = await _receiver_row(shared, holder=holder)

    async with session_scope() as session:
        await TriggerService().delete(session, row=await session.get(Trigger, holder))

    async with session_scope() as session:
        kept = await session.get(TriggerSubscription, row.id)
        assert kept is not None
        assert kept.state == "active"
        assert kept.trigger_id == heir
    assert await _cleanups() == []


async def test_deleting_a_holder_whose_provider_kept_the_row_still_queues_cleanup(shared, member) -> None:
    """A provider that answers True without moving the row cannot strand the receiver."""
    holder = await member()
    await member()
    row = await _receiver_row(shared, holder=holder)
    shared.state.release_mode = "keep"

    async with session_scope() as session:
        await cleanup.delete_triggers(session, trigger_ids=[holder])

    async with session_scope() as session:
        assert await session.get(TriggerSubscription, row.id) is None
    assert [intent.id for intent in await _cleanups()] == [row.id]


async def test_deleting_a_batch_locks_every_member_in_id_order_before_any_leaves(shared, member, monkeypatch) -> None:
    """Paused members are locked too, in the order deliveries lock members, before any release runs.

    A concurrent enable then waits for the delete instead of making a batch
    member eligible to inherit the receiver, and a delivery that locks members
    in id order cannot deadlock with the deletion.
    """
    from langflow.services.triggers import locking

    holder = await member()
    paused = await member(state="paused")
    other = await member()
    row = await _receiver_row(shared, holder=holder)
    events: list[tuple[str, object]] = []
    real_lock = locking.lock_trigger
    real_release = shared.provider.release

    async def lock_spy(session, trigger_id):
        events.append(("lock", trigger_id))
        return await real_lock(session, trigger_id)

    async def release_spy(session, subscription, trigger):
        events.append(("release", trigger.id))
        return await real_release(session, subscription, trigger)

    monkeypatch.setattr(locking, "lock_trigger", lock_spy)
    monkeypatch.setattr(registry, "all_providers", lambda: (replace(shared.provider, release=release_spy),))
    batch = [other, holder, paused]

    async with session_scope() as session:
        await cleanup.delete_triggers(session, trigger_ids=batch)

    first_release = next(index for index, (kind, _) in enumerate(events) if kind == "release")
    assert events[:first_release] == [("lock", trigger_id) for trigger_id in sorted(batch)]
    async with session_scope() as session:
        assert await session.get(TriggerSubscription, row.id) is None
    assert [intent.id for intent in await _cleanups()] == [row.id]


async def test_the_unusable_connection_sweep_locks_every_leaving_member_before_any_release(
    shared, member, trigger_owner, monkeypatch
) -> None:
    """A pause locks its trigger, then the receiver. The sweep must never take them the other way round."""
    from langflow.services.triggers import locking

    revoked = await _connection(trigger_owner, status="revoked")
    holder = await member(connection_id=revoked)
    stranded = await member(connection_id=revoked)
    heir = await member()
    row = await _receiver_row(shared, holder=holder, connection_id=revoked)
    events: list[tuple[str, object]] = []
    real_lock = locking.lock_trigger
    real_release = shared.provider.release

    async def lock_spy(session, trigger_id):
        events.append(("lock", trigger_id))
        return await real_lock(session, trigger_id)

    async def release_spy(session, subscription, trigger):
        events.append(("release", trigger.id))
        return await real_release(session, subscription, trigger)

    monkeypatch.setattr(locking, "lock_trigger", lock_spy)
    monkeypatch.setattr(registry, "all_providers", lambda: (replace(shared.provider, release=release_spy),))

    async with session_scope() as session:
        await subscriptions.revoke_unusable_connections(session)

    first_release = next(index for index, (kind, _) in enumerate(events) if kind == "release")
    assert events[:first_release] == [("lock", trigger_id) for trigger_id in sorted([holder, stranded])]
    async with session_scope() as session:
        kept = await session.get(TriggerSubscription, row.id)
        assert kept.state == "active"
        assert kept.trigger_id == heir
        assert (await session.get(Trigger, holder)).state == "needs_reconnect"
        assert (await session.get(Trigger, stranded)).state == "needs_reconnect"
        assert (await session.get(Trigger, heir)).state == "active"


async def _sweep_after(gap, monkeypatch) -> int:
    """Run the sweep, committing ``gap`` in another session after its read and before its first lock."""
    from langflow.services.triggers import locking

    real_lock = locking.lock_trigger
    ran = []

    async def gap_then_lock(session, trigger_id):
        if not ran:
            ran.append(trigger_id)
            async with session_scope() as other:
                await gap(other)
        return await real_lock(session, trigger_id)

    monkeypatch.setattr(locking, "lock_trigger", gap_then_lock)
    async with session_scope() as session:
        retired = await subscriptions.revoke_unusable_connections(session)
    assert ran, "the sweep took no lock, so the gap never ran"
    return retired


@pytest.mark.parametrize("heir_connection", ["none", "ready", "revoked", "no-heir"])
async def test_a_pause_that_lands_before_the_sweep_locks_is_not_undone(
    shared, member, trigger_owner, monkeypatch, heir_connection
) -> None:
    """The sweep reads the holder before it locks. A pause in that gap has already handed the receiver on.

    Each case leaves a different stale read: a row on another trigger, a row on
    another trigger that is still on an unusable connection, or a row the pause
    retired because no member was left. A revoked heir then leaves through its
    own release, as the last live member.
    """
    revoked = await _connection(trigger_owner, status="revoked")
    holder = await member(connection_id=revoked)
    heir = None
    if heir_connection != "no-heir":
        status = None if heir_connection == "none" else heir_connection
        heir = await member(connection_id=None if status is None else await _connection(trigger_owner, status=status))
    row = await _receiver_row(shared, holder=holder, connection_id=revoked)

    async def pause_holder(other):
        await TriggerService().disable(other, row=await other.get(Trigger, holder))

    heir_leaves = heir_connection == "revoked"
    assert await _sweep_after(pause_holder, monkeypatch) == int(heir_leaves)

    async with session_scope() as session:
        kept = await session.get(TriggerSubscription, row.id)
        assert kept.trigger_id == (holder if heir is None else heir)
        assert kept.state == ("active" if heir is not None and not heir_leaves else "expired")
        # The pause stands: the sweep neither releases the holder again nor asks it to reconnect.
        assert (await session.get(Trigger, holder)).state == "paused"
        if heir is not None:
            assert (await session.get(Trigger, heir)).state == ("needs_reconnect" if heir_leaves else "active")
    assert shared.state.released == [(row.id, holder)] + ([(row.id, heir)] if heir_leaves else [])
    assert [cleanup.id for cleanup in await _cleanups()] == ([row.id] if heir is None or heir_leaves else [])


async def test_a_connection_restored_before_the_sweep_locks_keeps_its_triggers(
    shared, member, trigger_owner, monkeypatch
) -> None:
    """The owner reconnected while the sweep waited, so nothing it read as unusable still is."""
    connection_id = await _connection(trigger_owner, status="revoked")
    holder = await member(connection_id=connection_id)
    await member()
    row = await _receiver_row(shared, holder=holder, connection_id=connection_id)

    async def reconnect(other):
        connection = await other.get(Connection, connection_id)
        connection.status = "ready"
        other.add(connection)

    assert await _sweep_after(reconnect, monkeypatch) == 0

    async with session_scope() as session:
        kept = await session.get(TriggerSubscription, row.id)
        assert kept.state == "active"
        assert kept.trigger_id == holder
        assert (await session.get(Trigger, holder)).state == "active"
    assert shared.state.released == []
    assert await _cleanups() == []


async def test_a_failing_release_in_the_sweep_does_not_stop_renewals(
    shared, member, trigger_owner, monkeypatch
) -> None:
    """The failed member stays eligible for the next sweep, and due subscriptions are still claimed."""
    revoked = await _connection(trigger_owner, status="revoked")
    holder = await member(connection_id=revoked)
    await member()
    row = await _receiver_row(shared, holder=holder, connection_id=revoked)

    async def failing_release(session, subscription, trigger):  # noqa: ARG001
        msg = "synthetic release failure"
        raise RuntimeError(msg)

    claim_due = AsyncMock(return_value=[])
    monkeypatch.setattr(registry, "all_providers", lambda: (replace(shared.provider, release=failing_release),))
    monkeypatch.setattr(subscriptions, "claim_due", claim_due)

    assert await subscriptions._renew_claimed(owner="sweep-test") == 0

    claim_due.assert_awaited_once()
    async with session_scope() as session:
        # Nothing the failed sweep wrote was kept, so the next sweep retries the member.
        assert (await session.get(TriggerSubscription, row.id)).state == "active"
        assert (await session.get(Trigger, holder)).state == "active"


async def test_a_pause_during_provisioning_leaves_another_triggers_receiver_alone(shared, member) -> None:
    """The provider answered with a receiver another member holds. That member did not leave."""
    holder = await member()
    trigger_id = await member()
    await member()
    row = await _receiver_row(shared, holder=holder)
    shared.state.pause_during_provision = True

    await source_runtime.ensure_subscription(trigger_id)

    # Only the leave of the paused trigger is reported, without a row it never held.
    assert shared.state.released == [(None, trigger_id)]
    async with session_scope() as session:
        kept = await session.get(TriggerSubscription, row.id)
        assert kept.state == "active"
        assert kept.trigger_id == holder
    assert await _cleanups() == []


async def test_a_release_that_fails_after_a_raced_pause_still_queues_cleanup(shared, member, monkeypatch) -> None:
    """A failed handoff must not roll back the only record of what provisioning created remotely."""
    trigger_id = await member()
    await member()
    shared.state.pause_during_provision = True

    async def failing_release(session, subscription, trigger):  # noqa: ARG001
        msg = "synthetic release failure"
        raise RuntimeError(msg)

    monkeypatch.setattr(registry, "all_providers", lambda: (replace(shared.provider, release=failing_release),))

    await source_runtime.ensure_subscription(trigger_id)

    async with session_scope() as session:
        row = (
            await session.exec(
                select(TriggerSubscription).where(TriggerSubscription.provider_subscription_id == shared.receiver)
            )
        ).one()
    assert row.trigger_id == trigger_id
    assert row.state == "expired"
    assert [cleanup.id for cleanup in await _cleanups()] == [row.id]


async def test_a_receiver_retired_by_a_row_less_leave_is_counted_and_audited(shared, member, monkeypatch) -> None:
    """The holder already left, so the last member's release retires the receiver itself."""
    from langflow.services.triggers.constants import AUDIT_SUBSCRIPTION_REVOKE

    holder = await member(state="paused")
    last = await member()
    row = await _receiver_row(shared, holder=holder)
    audit = AsyncMock()
    monkeypatch.setattr(subscriptions, "_audit_subscription", audit)

    async with session_scope() as session:
        assert await subscriptions.revoke_for_trigger(session, trigger_id=last) == 1

    assert shared.state.released == [(None, last)]
    async with session_scope() as session:
        assert (await session.get(TriggerSubscription, row.id)).state == "expired"
    assert [intent.id for intent in await _cleanups()] == [row.id]
    revokes = [call for call in audit.await_args_list if call.args[0] == AUDIT_SUBSCRIPTION_REVOKE]
    assert [(call.kwargs["trigger_id"], call.kwargs["count"]) for call in revokes] == [(last, 1)]


@pytest.mark.parametrize("operation", ["revoke", "delete"])
async def test_revoking_or_deleting_the_holders_connection_hands_the_receiver_on(
    shared, member, trigger_owner, operation
) -> None:
    """A deleted connection takes its triggers' binding with it, so the release cannot wait for the sweep."""
    from langflow.services.connection.service import DatabaseConnectionResolverService
    from langflow.services.database.models.connection.model import Connection as ConnectionRow

    connection_id = await _connection(trigger_owner, status="ready")
    holder = await member(connection_id=connection_id)
    heir = await member(connection_id=await _connection(trigger_owner, status="ready"))
    row = await _receiver_row(shared, holder=holder, connection_id=connection_id)

    async with session_scope() as session:
        connection = await session.get(ConnectionRow, connection_id)
        await getattr(DatabaseConnectionResolverService(), operation)(session, connection)

    async with session_scope() as session:
        kept = await session.get(TriggerSubscription, row.id)
        assert kept.state == "active"
        assert kept.trigger_id == heir
        assert (await session.get(Trigger, holder)).state == "needs_reconnect"
        assert (await session.get(Trigger, heir)).state == "active"
    assert shared.state.released == [(row.id, holder)]
    assert await _cleanups() == []
