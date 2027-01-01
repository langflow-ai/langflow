"""Real database reservation, shared membership, and HTTP provisioning and cleanup contracts."""

import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from langflow.services.database.models.connection.model import Connection
from langflow.services.database.models.connection.schemas import ConnectionCreate
from langflow.services.database.models.trigger.model import Trigger, TriggerCleanup, TriggerSubscription
from langflow.services.triggers.ingress.verifiers import IngressRejected, IngressRequest, state_digest
from langflow.services.triggers.providers.whatsapp import lifecycle, receiver
from langflow.services.triggers.providers.whatsapp.credentials import validate_manual_credential
from langflow.services.triggers.source_errors import SourceConfigurationError
from lfx.integrations.errors import ConnectionNotAuthorizedError
from lfx.integrations.models import ConnectionAccount, ResolvedCredential
from lfx_whatsapp._client import settings
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from .support import DEBUG, PHONES, GraphTransport, lease, operator
from .test_events import CONFIG, SECRET, STATUS, payload

__all__ = ["operator"]
pytestmark = pytest.mark.no_blockbuster
APPS = {"data": [{"whatsapp_business_api_data": {"id": "111"}}]}


@pytest.fixture
async def database():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync: SQLModel.metadata.create_all(
                sync,
                tables=[
                    Connection.__table__,
                    Trigger.__table__,
                    TriggerSubscription.__table__,
                    TriggerCleanup.__table__,
                ],
            )
        )
    yield engine
    await engine.dispose()


TOKEN = "synthetic-challenge-token"  # noqa: S105  # pragma: allowlist secret


async def saved_trigger(session, *, owner=None, connection=None, kind="whatsapp.event", config=None, state="active"):
    """A WhatsApp trigger. Pass ``owner`` to add another member for the same owner."""
    # An owner's connections need distinct names.
    name = "business" if owner is None else f"business-{uuid4().hex[:8]}"
    owner = owner or uuid4()
    if connection is None:
        connection = Connection(
            owner_id=owner,
            ownership_mode="user",
            provider_key="whatsapp",
            name=name,
            display_name="Business",
            status="ready",
            allow_non_interactive=True,
            executing_identity={"identity": "service", "account": {"id": "333", "tenant_id": "111:222"}},
        )
        session.add(connection)
        await session.flush()
    trigger = Trigger(
        flow_id=uuid4(),
        user_id=owner,
        name="WhatsApp",
        kind=kind,
        provider="whatsapp",
        config={
            **(CONFIG if config is None else config),
            "connection": f"whatsapp/{connection.name}",
            "mechanism_id": "whatsapp.webhook",
        },
        connection_id=connection.id,
        public_id=uuid4().hex,
        signing_secret_encrypted=f"synthetic-envelope-{uuid4().hex}",  # pragma: allowlist secret
        state=state,
    )
    session.add(trigger)
    await session.flush()
    return trigger


async def live_receiver(session):
    return await receiver.receiver(session, settings(), lock=False)


def handshake(token=TOKEN):
    return IngressRequest(
        provider="whatsapp",
        method="GET",
        body=b"",
        headers={},
        query={"hub.mode": "subscribe", "hub.verify_token": token, "hub.challenge": "4321"},
    )


def signed(body_payload):
    body = json.dumps(body_payload).encode()
    signature = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return IngressRequest(provider="whatsapp", body=body, headers={"X-Hub-Signature-256": signature}, query={})


@pytest.fixture
def callbacks(monkeypatch):
    async def address(_session, trigger):
        return f"https://receiver.example/api/v1/triggers/ingress/whatsapp/{trigger.public_id}"

    async def source_lease(*_args, **_kwargs):
        return lease()

    monkeypatch.setattr(lifecycle, "source_ingress_url", address)
    monkeypatch.setattr(lifecycle, "source_lease", source_lease)
    monkeypatch.setattr(lifecycle, "decrypt_api_key", lambda _value: TOKEN)
    monkeypatch.setattr(receiver, "decrypt_api_key", lambda _value: TOKEN)


@pytest.fixture
def distinct_tokens(monkeypatch, callbacks):  # noqa: ARG001 - set up after ``callbacks`` to replace its token
    """Give every trigger its own verify token, derived from its sealed secret."""

    def decrypt(value):
        return f"token-{value}"

    monkeypatch.setattr(lifecycle, "decrypt_api_key", decrypt)
    monkeypatch.setattr(receiver, "decrypt_api_key", decrypt)
    return lambda trigger: decrypt(trigger.signing_secret_encrypted)


async def installed_receiver(session, monkeypatch, holder):
    """Claim and install the receiver for ``holder``, as a first enable does."""
    await lifecycle.prepare(session, holder)
    GraphTransport([DEBUG, PHONES, APPS, {"success": True}]).install(monkeypatch)
    row = await lifecycle.provision(session, holder)
    assert row is not None
    assert row.state == "active"
    return row


@pytest.mark.usefixtures("callbacks")
async def test_prepare_is_db_only_and_a_second_trigger_joins_the_claimed_receiver(database, monkeypatch):
    transport = GraphTransport([]).install(monkeypatch)
    async with AsyncSession(database, expire_on_commit=False) as session:
        first = await saved_trigger(session)
        second = await saved_trigger(session, owner=first.user_id)
        same_connection = await saved_trigger(
            session, owner=first.user_id, connection=await session.get(Connection, first.connection_id)
        )
        await lifecycle.prepare(session, first)
        await session.commit()
        await lifecycle.prepare(session, first)
        await lifecycle.prepare(session, second)
        await lifecycle.prepare(session, same_connection)
        (row,) = (await session.exec(select(TriggerSubscription))).all()
        assert row.trigger_id == first.id
        assert row.connection_id == first.connection_id
        assert row.client_state_digest == state_digest(TOKEN)
        assert row.provider_state["callback_url"].endswith(first.public_id)
    assert not transport.requests


@pytest.mark.usefixtures("callbacks")
async def test_another_owner_is_refused_the_claimed_receiver(database):
    async with AsyncSession(database, expire_on_commit=False) as session:
        first = await saved_trigger(session)
        await lifecycle.prepare(session, first)
        with pytest.raises(SourceConfigurationError, match="already has a receiver"):
            await lifecycle.prepare(session, await saved_trigger(session))
        assert (await live_receiver(session)).trigger_id == first.id


@pytest.mark.usefixtures("callbacks")
async def test_pending_cleanup_blocks_same_trigger_reenable_and_replacement(database):
    async with AsyncSession(database, expire_on_commit=False) as session:
        trigger = await saved_trigger(session)
        await lifecycle.prepare(session, trigger)
        row = await live_receiver(session)
        row.state = "expired"
        session.add(row)
        task = TriggerCleanup(
            id=uuid4(),
            trigger_id=trigger.id,
            user_id=trigger.user_id,
            provider="whatsapp",
            kind="whatsapp.event",
            provider_subscription_id=row.provider_subscription_id,
            provider_state=dict(row.provider_state),
        )
        session.add(task)
        await session.flush()
        with pytest.raises(SourceConfigurationError, match="cleanup is pending"):
            await lifecycle.prepare(session, trigger)
        other = await saved_trigger(session)
        with pytest.raises(SourceConfigurationError, match="cleanup is pending"):
            await lifecycle.prepare(session, other)
        await session.delete(task)
        await session.flush()
        await lifecycle.prepare(session, trigger)
        assert (await live_receiver(session)).state == "pending"


@pytest.mark.usefixtures("callbacks")
@pytest.mark.parametrize("existing", [None, "self", "foreign"])
async def test_provision_retries_own_uncertain_create_without_overwriting_another_callback(
    database, monkeypatch, existing
):
    async with AsyncSession(database, expire_on_commit=False) as session:
        trigger = await saved_trigger(session)
        await lifecycle.prepare(session, trigger)
        row = await live_receiver(session)
        apps = {
            "data": [
                {
                    "whatsapp_business_api_data": {"id": "111"},
                    "override_callback_uri": row.provider_state["callback_url"]
                    if existing == "self"
                    else "https://other.example/hook"
                    if existing == "foreign"
                    else None,
                }
            ]
        }
        transport = GraphTransport([DEBUG, PHONES, apps, {"success": True}]).install(monkeypatch)
        if existing == "foreign":
            with pytest.raises(SourceConfigurationError, match="left unchanged"):
                await lifecycle.provision(session, trigger)
            assert len(transport.requests) == 3
        else:
            result = await lifecycle.provision(session, trigger)
            assert result.state == "active"
            assert result.expires_at is None
            assert result.renew_after is None
            assert json.loads(transport.requests[-1].content) == {
                "override_callback_uri": row.provider_state["callback_url"],
                "verify_token": TOKEN,
            }
            assert result.client_state_digest == state_digest(TOKEN)
            delivery = await receiver.shared_ingress(session, handshake(), trigger.public_id)
            assert delivery.receiver == "waba:111:222"
            assert delivery.handshake == "4321"


@pytest.mark.usefixtures("callbacks")
@pytest.mark.parametrize("current", ["self", "foreign", None])
async def test_cleanup_removes_only_exact_owned_override_without_unsubscribing(database, monkeypatch, current):
    async with AsyncSession(database, expire_on_commit=False) as session:
        trigger = await saved_trigger(session)
        await lifecycle.prepare(session, trigger)
        row = await live_receiver(session)
        task = TriggerCleanup(
            id=uuid4(),
            trigger_id=trigger.id,
            user_id=trigger.user_id,
            provider="whatsapp",
            kind="whatsapp.event",
            provider_subscription_id=row.provider_subscription_id,
            provider_state=row.provider_state,
        )
        apps = {
            "data": [
                {
                    "whatsapp_business_api_data": {"id": "111"},
                    "override_callback_uri": row.provider_state["callback_url"]
                    if current == "self"
                    else "https://other.example"
                    if current == "foreign"
                    else None,
                }
            ]
        }
        transport = GraphTransport([DEBUG, PHONES, apps, {"success": True}]).install(monkeypatch)
        await lifecycle.revoke(task, lease())
        assert not any(request.method == "DELETE" for request in transport.requests)
        assert len(transport.requests) == (4 if current == "self" else 3)
        if current == "self":
            assert transport.requests[-1].content == b"{}"


def connection_payload(**overrides):
    values = {
        "provider_key": "whatsapp",
        "name": "business",
        "display_name": "Business",
        "executing_identity": {"identity": "service", "account": {"id": "forged"}},
        "granted_scopes": ["forged"],
        "credentials": {"access_token": "synthetic-system-user-token"},
        **overrides,
    }
    return ConnectionCreate.model_validate(values)


async def test_manual_validation_replaces_untrusted_account_scopes_and_expiry(monkeypatch):
    GraphTransport([DEBUG, PHONES]).install(monkeypatch)
    result = await validate_manual_credential(connection_payload(), context="self_managed")
    assert result.executing_identity.account.id == "333"
    assert result.executing_identity.account.tenant_id == "111:222"
    assert result.granted_scopes == ["whatsapp_business_management", "whatsapp_business_messaging"]
    assert result.credentials.expires_at is None


@pytest.mark.parametrize("context", ["desktop", "headless"])
async def test_manual_validation_rejects_unsupported_context(context):
    with pytest.raises(ValueError, match="system-user"):
        await validate_manual_credential(connection_payload(), context=context)


async def test_retained_adapter_delegates_each_read_without_caching_or_extending_authority():
    deadline = datetime.now(timezone.utc) + timedelta(minutes=20)

    class OriginalLease:
        calls = 0

        async def get_credential(self):
            self.calls += 1
            return ResolvedCredential(
                access_token=SecretStr(f"synthetic-{self.calls}"),
                provider="whatsapp",
                expires_at=deadline,
                connection_id="original-deleted-connection",
                owner_kind="user",
            )

    original = OriginalLease()
    account = ConnectionAccount(id="333", tenant_id="111:222")
    wrapped = lifecycle._RetainedCleanupLease(original, account)
    for expected in range(1, 5):
        credential = await wrapped.get_credential()
        assert original.calls == expected
        assert credential.access_token.get_secret_value() == f"synthetic-{expected}"
        assert credential.expires_at == deadline
        assert credential.connection_id == "original-deleted-connection"
        assert credential.owner_kind == "user"
        assert credential.identity == "service"
        assert credential.account == account


async def test_retained_adapter_rejects_a_foreign_provider_credential():
    class OriginalLease:
        async def get_credential(self):
            return ResolvedCredential(access_token=SecretStr("synthetic"), provider="github")

    wrapped = lifecycle._RetainedCleanupLease(OriginalLease(), ConnectionAccount(id="333", tenant_id="111:222"))
    with pytest.raises(ConnectionNotAuthorizedError):
        await wrapped.get_credential()


@pytest.mark.usefixtures("callbacks")
async def test_member_provision_checks_its_own_credential_without_touching_the_override(database, monkeypatch):
    async with AsyncSession(database, expire_on_commit=False) as session:
        holder = await saved_trigger(session)
        await installed_receiver(session, monkeypatch, holder)
        member = await saved_trigger(session, owner=holder.user_id)
        await lifecycle.prepare(session, member)
        transport = GraphTransport([DEBUG, PHONES]).install(monkeypatch)
        assert await lifecycle.provision(session, member) is None
        assert [request.url.path for request in transport.requests] == [
            "/v25.0/debug_token",
            "/v25.0/222/phone_numbers",
        ]
        assert (await live_receiver(session)).trigger_id == holder.id


@pytest.mark.usefixtures("callbacks")
async def test_member_waits_while_the_holder_is_still_installing(database, monkeypatch):
    transport = GraphTransport([]).install(monkeypatch)
    async with AsyncSession(database, expire_on_commit=False) as session:
        holder = await saved_trigger(session, state="pending")
        await lifecycle.prepare(session, holder)
        member = await saved_trigger(session, owner=holder.user_id)
        await lifecycle.prepare(session, member)
        with pytest.raises(SourceConfigurationError, match="still running"):
            await lifecycle.provision(session, member)
        assert (await live_receiver(session)).trigger_id == holder.id
    assert not transport.requests


async def test_member_takes_over_a_receiver_whose_holder_failed_setup(database, monkeypatch, distinct_tokens):
    async with AsyncSession(database, expire_on_commit=False) as session:
        failed = await saved_trigger(session)
        await lifecycle.prepare(session, failed)
        failed.state = "error"
        session.add(failed)
        member = await saved_trigger(session, owner=failed.user_id)
        await lifecycle.prepare(session, member)
        row = await live_receiver(session)
        assert row.trigger_id == member.id
        assert row.connection_id == member.connection_id
        # The digest Meta's verification is checked against is committed before
        # the install, and it is the new holder's token.
        assert row.client_state_digest == state_digest(distinct_tokens(member))
        address = row.provider_state["callback_url"]
        assert address.endswith(failed.public_id)
        transport = GraphTransport([DEBUG, PHONES, APPS, {"success": True}]).install(monkeypatch)
        assert (await lifecycle.provision(session, member)).state == "active"
        assert json.loads(transport.requests[-1].content) == {
            "override_callback_uri": address,
            "verify_token": distinct_tokens(member),
        }


async def test_holder_install_is_refused_when_its_token_no_longer_matches_the_reservation(
    database, monkeypatch, distinct_tokens
):
    """Meta checks the token against the committed digest while it installs, so a mismatch never reaches Meta."""
    transport = GraphTransport([]).install(monkeypatch)
    async with AsyncSession(database, expire_on_commit=False) as session:
        holder = await saved_trigger(session, state="pending")
        await lifecycle.prepare(session, holder)
        assert (await live_receiver(session)).client_state_digest == state_digest(distinct_tokens(holder))
        holder.signing_secret_encrypted = f"synthetic-envelope-{uuid4().hex}"  # pragma: allowlist secret
        session.add(holder)
        await session.flush()
        with pytest.raises(SourceConfigurationError, match="reservation changed"):
            await lifecycle.provision(session, holder)
        assert (await live_receiver(session)).state == "pending"
    assert not transport.requests


@pytest.mark.usefixtures("callbacks")
async def test_changed_ingress_origin_is_refused_until_the_receiver_is_retired(database, monkeypatch):
    transport = GraphTransport([]).install(monkeypatch)
    async with AsyncSession(database, expire_on_commit=False) as session:
        holder = await saved_trigger(session)
        await lifecycle.prepare(session, holder)
        row = await live_receiver(session)
        row.provider_state = {**row.provider_state, "callback_url": f"https://old.example/hook/{holder.public_id}"}
        session.add(row)
        await session.flush()
        member = await saved_trigger(session, owner=holder.user_id)
        for trigger in (holder, member):
            with pytest.raises(SourceConfigurationError, match="ingress origin"):
                await lifecycle.prepare(session, trigger)
        with pytest.raises(SourceConfigurationError, match="ingress origin"):
            await lifecycle.provision(session, holder)
    assert not transport.requests


@pytest.mark.usefixtures("callbacks")
async def test_holder_leaving_hands_the_live_receiver_to_the_oldest_member(database, monkeypatch):
    async with AsyncSession(database, expire_on_commit=False) as session:
        holder = await saved_trigger(session)
        row = await installed_receiver(session, monkeypatch, holder)
        address = row.provider_state["callback_url"]
        # Older than every member, but none of them may inherit the receiver.
        other_mechanism = await saved_trigger(session, owner=holder.user_id)
        other_mechanism.config = {**other_mechanism.config, "mechanism_id": "whatsapp.poll"}
        draft = await saved_trigger(session, owner=holder.user_id, state="pending")
        draft.signing_secret_encrypted = None
        refused = await saved_trigger(session, owner=holder.user_id, state="pending")
        refused.last_error = "Source settings changed during activation. Enable the trigger to retry."
        for decoy in (other_mechanism, draft, refused):
            decoy.created_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        session.add_all([other_mechanism, draft, refused])
        await session.flush()
        first = await saved_trigger(session, owner=holder.user_id)
        second = await saved_trigger(session, owner=holder.user_id)
        assert await receiver.release(session, None, first) is False
        assert (await live_receiver(session)).trigger_id == holder.id
        holder.state = "paused"
        session.add(holder)
        assert await receiver.release(session, row, holder) is True
        row = await live_receiver(session)
        assert row.trigger_id in {first.id, second.id}
        assert row.trigger_id == min((first, second), key=lambda t: (t.created_at, t.id)).id
        assert row.state == "active"
        # Meta keeps posting to the address it was given, and so does the receiver.
        assert row.provider_state["callback_url"] == address
        assert row.client_state_digest == state_digest(TOKEN)
        assert not (await session.exec(select(TriggerCleanup))).all()


@pytest.mark.usefixtures("callbacks")
async def test_last_member_leaving_retires_the_receiver_for_cleanup(database, monkeypatch):
    async with AsyncSession(database, expire_on_commit=False) as session:
        holder = await saved_trigger(session)
        row = await installed_receiver(session, monkeypatch, holder)
        member = await saved_trigger(session, owner=holder.user_id)
        # The holder leaving as the last member is retired by the core, as before.
        member.state = "paused"
        session.add(member)
        assert await receiver.release(session, row, holder) is False
        assert (await live_receiver(session)).trigger_id == holder.id
        # A holder that stopped without leaving, then the last member leaves.
        member.state = "active"
        holder.state = "error"
        session.add_all([member, holder])
        await session.flush()
        member.state = "paused"
        assert await receiver.release(session, None, member) is False
        assert await live_receiver(session) is None
        task = (await session.exec(select(TriggerCleanup))).one()
        assert task.provider_subscription_id == "waba:111:222"
        assert task.provider_state["callback_url"] == row.provider_state["callback_url"]
        # The holder's connection still works, so cleanup keeps using it.
        assert task.connection_id == holder.connection_id


@pytest.mark.usefixtures("callbacks")
async def test_cleanup_uses_the_leaving_members_connection_once_the_holders_is_revoked(database, monkeypatch):
    async with AsyncSession(database, expire_on_commit=False) as session:
        holder = await saved_trigger(session)
        row = await installed_receiver(session, monkeypatch, holder)
        member = await saved_trigger(session, owner=holder.user_id)
        assert member.connection_id != holder.connection_id
        (await session.get(Connection, holder.connection_id)).status = "revoked"
        holder.state = "error"
        member.state = "paused"
        session.add_all([holder, member])
        await session.flush()
        assert await receiver.release(session, None, member) is False
        assert await live_receiver(session) is None
        task = (await session.exec(select(TriggerCleanup))).one()
        assert task.trigger_id == holder.id
        assert task.connection_id == member.connection_id
        assert task.provider_state["callback_url"] == row.provider_state["callback_url"]


@pytest.mark.usefixtures("callbacks")
async def test_another_owners_trigger_leaving_never_changes_the_receiver(database, monkeypatch):
    async with AsyncSession(database, expire_on_commit=False) as session:
        holder = await saved_trigger(session)
        await installed_receiver(session, monkeypatch, holder)
        holder.state = "error"
        session.add(holder)
        stranger = await saved_trigger(session)
        assert await receiver.release(session, None, stranger) is False
        row = await live_receiver(session)
        assert row.trigger_id == holder.id
        assert row.state == "active"


async def test_receiver_without_a_stored_digest_keeps_verifying_after_a_handoff(database, monkeypatch, distinct_tokens):
    """Rows saved before receivers were shared verify Meta with the holder's secret."""
    async with AsyncSession(database, expire_on_commit=False) as session:
        holder = await saved_trigger(session)
        row = await installed_receiver(session, monkeypatch, holder)
        row.client_state_digest = None
        session.add(row)
        await session.flush()
        receiver_id = holder.public_id
        original = distinct_tokens(holder)
        assert (await receiver.shared_ingress(session, handshake(original), receiver_id)).handshake
        member = await saved_trigger(session, owner=holder.user_id)
        await lifecycle.prepare(session, member)
        holder.state = "paused"
        session.add(holder)
        assert await receiver.release(session, row, holder) is True
        row = await live_receiver(session)
        assert row.trigger_id == member.id
        assert row.client_state_digest == state_digest(original)
        assert (await receiver.shared_ingress(session, handshake(original), receiver_id)).handshake
        with pytest.raises(IngressRejected):
            await receiver.shared_ingress(session, handshake(distinct_tokens(member)), receiver_id)


async def test_rotating_the_holders_signing_secret_keeps_meta_verification(database, monkeypatch, distinct_tokens):
    """Meta keeps the token it was given at install, so the row's digest, not the secret, decides."""
    async with AsyncSession(database, expire_on_commit=False) as session:
        holder = await saved_trigger(session)
        await installed_receiver(session, monkeypatch, holder)
        installed = distinct_tokens(holder)
        holder.signing_secret_encrypted = f"synthetic-envelope-{uuid4().hex}"  # pragma: allowlist secret
        session.add(holder)
        await session.flush()
        delivery = await receiver.shared_ingress(session, handshake(installed), holder.public_id)
        assert delivery.handshake == "4321"
        with pytest.raises(IngressRejected):
            await receiver.shared_ingress(session, handshake(distinct_tokens(holder)), holder.public_id)


@pytest.mark.usefixtures("callbacks")
async def test_one_delivery_is_routed_to_every_member_by_its_own_kind_and_settings(database, monkeypatch):
    async with AsyncSession(database, expire_on_commit=False) as session:
        holder = await saved_trigger(session)
        await installed_receiver(session, monkeypatch, holder)
        owner = holder.user_id
        statuses = await saved_trigger(session, owner=owner, config={**CONFIG, "receive_messages": False})
        filtered = await saved_trigger(session, owner=owner, config={**CONFIG, "allowed_senders": ["15550000000"]})
        paused = await saved_trigger(session, owner=owner, state="paused")
        revoked = await saved_trigger(session, owner=owner)
        (await session.get(Connection, revoked.connection_id)).status = "revoked"
        # Saved, never enabled: no signing secret.
        draft = await saved_trigger(session, owner=owner, state="pending")
        draft.signing_secret_encrypted = None
        # An enable that recorded why it stopped.
        refused = await saved_trigger(session, owner=owner, state="pending")
        refused.last_error = "Source settings changed during activation. Enable the trigger to retry."
        # An enable still in progress.
        enabling = await saved_trigger(session, owner=owner, state="pending")
        stranger = await saved_trigger(session)
        session.add_all([draft, refused])
        await session.flush()
        request = signed(payload(statuses=[STATUS]))
        for public_id in (paused.public_id, statuses.public_id, stranger.public_id, "unknown-receiver"):
            assert await receiver.shared_ingress(session, request, public_id) is None
        delivery = await receiver.shared_ingress(session, request, holder.public_id)
        routes = {route.trigger_id: route for route in await delivery.routes(session)}
        assert set(routes) == {holder.id, statuses.id, filtered.id, enabling.id}
        assert [item["version"] for item in routes[holder.id].items] == ["message", "delivered:1792700001"]
        assert [item["version"] for item in routes[statuses.id].items] == ["delivered:1792700001"]
        assert {item.get("skip_reason") for item in routes[filtered.id].items} == {"sender_not_allowed"}
        assert routes[statuses.id].expected_config == statuses.config


@pytest.mark.usefixtures("callbacks")
@pytest.mark.parametrize("failure", ["revoked", "background", "owner"])
async def test_receiver_stops_verifying_once_no_member_can_use_it(database, monkeypatch, failure):
    async with AsyncSession(database, expire_on_commit=False) as session:
        trigger = await saved_trigger(session)
        await installed_receiver(session, monkeypatch, trigger)
        conn = await session.get(Connection, trigger.connection_id)
        if failure == "revoked":
            conn.status = "revoked"
        elif failure == "background":
            conn.allow_non_interactive = False
        else:
            conn.owner_id = uuid4()
        session.add(conn)
        await session.flush()
        with pytest.raises(IngressRejected):
            await receiver.shared_ingress(session, handshake(), trigger.public_id)
        delivery = await receiver.shared_ingress(session, signed(payload()), trigger.public_id)
        assert await delivery.routes(session) == []


@pytest.mark.usefixtures("callbacks")
async def test_malformed_requests_are_refused_before_any_receiver_read(database, monkeypatch):
    async with AsyncSession(database, expire_on_commit=False) as session:
        trigger = await saved_trigger(session)
        await installed_receiver(session, monkeypatch, trigger)

        async def no_read(*_args, **_kwargs):
            pytest.fail("The receiver was read for a request that never verified")

        monkeypatch.setattr(receiver, "receiver", no_read)
        bad_get = IngressRequest(
            provider="whatsapp", method="GET", body=b"", headers={}, query={"hub.mode": "subscribe"}
        )
        forged = IngressRequest(provider="whatsapp", body=b"{}", headers={"X-Hub-Signature-256": "forged"}, query={})
        for request in (bad_get, forged):
            with pytest.raises(IngressRejected):
                await receiver.shared_ingress(session, request, trigger.public_id)
