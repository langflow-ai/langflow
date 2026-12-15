"""The shared WhatsApp receiver's row locks, on PostgreSQL.

Meta's callback verification must finish while provisioning holds the
receiver, and concurrent leaves must never strand the receiver with a trigger
that left.
"""

import asyncio
import os
from uuid import uuid4

import pytest
from langflow.services.database.models.connection.model import Connection
from langflow.services.database.models.trigger.model import Trigger, TriggerCleanup, TriggerSubscription
from langflow.services.triggers.ingress.verifiers import IngressRequest, state_digest
from langflow.services.triggers.providers.whatsapp import receiver
from langflow.services.triggers.subscriptions import retire_subscription
from lfx_whatsapp._client import settings
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.schema import CreateTable
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

pytestmark = pytest.mark.no_blockbuster
TOKEN = "synthetic-verification-value"  # noqa: S105  # pragma: allowlist secret


@pytest.fixture
async def engine(monkeypatch):
    url = os.environ.get("LANGFLOW_TEST_DATABASE_URI")
    if not url or not url.startswith("postgresql+psycopg://"):
        pytest.skip("LANGFLOW_TEST_DATABASE_URI must point to a PostgreSQL test cluster")
    for key, value in {
        "APP_ID": "111",
        "WABA_ID": "222",
        "PHONE_ID": "333",
        "GRAPH_VERSION": "v25.0",
        "APP_SECRET": "a" * 32,
    }.items():
        monkeypatch.setenv("LANGFLOW_WHATSAPP_" + key, value)
    schema = "whatsapp_receiver_" + uuid4().hex
    base = create_async_engine(url)
    scoped = base.execution_options(schema_translate_map={None: schema})
    try:
        async with base.begin() as connection:
            await connection.execute(text(f"CREATE SCHEMA {schema}"))
        async with scoped.begin() as connection:
            # Only the tables the receiver reads and writes are needed to prove its locks.
            for table in (Connection, Trigger, TriggerSubscription, TriggerCleanup):
                await connection.run_sync(
                    lambda sync, table=table: sync.execute(
                        CreateTable(table.__table__, include_foreign_key_constraints=[])
                    )
                )
        yield scoped
    finally:
        async with base.begin() as connection:
            await connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await base.dispose()


async def member(session, owner, *, state="active"):
    saved = Connection(
        owner_id=owner,
        ownership_mode="user",
        provider_key="whatsapp",
        name=f"business-{uuid4().hex[:8]}",
        display_name="Business",
        status="ready",
        allow_non_interactive=True,
        executing_identity={"identity": "service", "account": {"id": "333", "tenant_id": "111:222"}},
    )
    session.add(saved)
    await session.flush()
    trigger = Trigger(
        flow_id=uuid4(),
        user_id=owner,
        name="WhatsApp",
        kind="whatsapp.event",
        provider="whatsapp",
        config={"mechanism_id": "whatsapp.webhook"},
        connection_id=saved.id,
        public_id=uuid4().hex,
        # Enabling mints the signing secret, so a pending member is mid-enable, not only saved.
        signing_secret_encrypted=f"synthetic-envelope-{uuid4().hex}",  # pragma: allowlist secret
        state=state,
    )
    session.add(trigger)
    await session.flush()
    return trigger


def claimed(holder, *, state):
    return TriggerSubscription(
        trigger_id=holder.id,
        connection_id=holder.connection_id,
        provider="whatsapp",
        provider_subscription_id="waba:111:222",
        state=state,
        client_state_digest=state_digest(TOKEN),
        provider_state={
            "app_id": "111",
            "waba_id": "222",
            "phone_id": "333",
            "callback_url": f"https://receiver.example/api/v1/triggers/ingress/whatsapp/{holder.public_id}",
        },
    )


async def test_callback_reads_committed_receiver_during_provisioning(engine):
    async with AsyncSession(engine) as session:
        holder = await member(session, uuid4(), state="pending")
        public_id = holder.public_id
        session.add(claimed(holder, state="pending"))
        await session.commit()
    challenge = IngressRequest(
        provider="whatsapp",
        method="GET",
        body=b"",
        headers={},
        query={"hub.mode": "subscribe", "hub.verify_token": TOKEN, "hub.challenge": "1234"},
    )
    async with AsyncSession(engine) as provisioning, AsyncSession(engine) as callback:
        assert await receiver.receiver(provisioning, settings(), lock=True) is not None
        # A blocking callback deadlocks Meta's synchronous verification of the install.
        delivery = await asyncio.wait_for(receiver.shared_ingress(callback, challenge, public_id), timeout=2)
        assert delivery.receiver == "waba:111:222"
        assert delivery.handshake == "1234"
        assert provisioning.in_transaction()


@pytest.mark.parametrize("attempt", range(5))
async def test_concurrent_leaves_never_hand_the_receiver_to_a_leaving_trigger(engine, attempt):
    del attempt
    owner = uuid4()
    async with AsyncSession(engine) as session:
        holder = await member(session, owner)
        other = await member(session, owner)
        session.add(claimed(holder, state="active"))
        holder_id, other_id = holder.id, other.id
        await session.commit()

    async def leave(trigger_id, *, holds):
        """Pause one trigger and run its leave in one transaction, as the core does."""
        async with AsyncSession(engine, expire_on_commit=False) as session:
            trigger = await session.get(Trigger, trigger_id)
            trigger.state = "paused"
            session.add(trigger)
            await session.flush()
            row = None
            if holds:
                row = (
                    await session.exec(select(TriggerSubscription).where(TriggerSubscription.trigger_id == trigger_id))
                ).first()
            if not await receiver.release(session, row, trigger) and row is not None:
                await retire_subscription(session, row, trigger=None)
            await session.commit()

    await asyncio.gather(leave(holder_id, holds=True), leave(other_id, holds=False))
    async with AsyncSession(engine) as session:
        live = (await session.exec(select(TriggerSubscription).where(TriggerSubscription.state != "expired"))).all()
        cleanups = (await session.exec(select(TriggerCleanup))).all()
        # Both members left, so the receiver is retired exactly once and nobody holds it.
        assert live == []
        assert len(cleanups) == 1
        assert cleanups[0].provider_subscription_id == "waba:111:222"
