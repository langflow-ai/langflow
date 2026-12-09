"""Meta callback verification must finish while provisioning holds the shared receiver."""

import asyncio
import os
from uuid import uuid4

import pytest
from langflow.services.database.models.connection.model import Connection
from langflow.services.database.models.trigger.model import Trigger, TriggerSubscription
from langflow.services.triggers.ingress.verifiers import IngressRequest, state_digest
from langflow.services.triggers.providers.whatsapp import receiver
from lfx_whatsapp._client import settings
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.schema import CreateTable
from sqlmodel.ext.asyncio.session import AsyncSession

pytestmark = pytest.mark.no_blockbuster
TOKEN = "synthetic-verification-value"  # noqa: S105  # pragma: allowlist secret


async def test_callback_reads_committed_receiver_during_provisioning(monkeypatch):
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
    schema = "whatsapp_callback_" + uuid4().hex
    base = create_async_engine(url)
    engine = base.execution_options(schema_translate_map={None: schema})
    owner = uuid4()
    public_id = uuid4().hex
    try:
        async with base.begin() as connection:
            await connection.execute(text(f"CREATE SCHEMA {schema}"))
        async with engine.begin() as connection:
            # Only the tables the verification reads are needed to prove its lock behavior.
            for table in (Connection.__table__, Trigger.__table__, TriggerSubscription.__table__):
                await connection.run_sync(
                    lambda sync, table=table: sync.execute(CreateTable(table, include_foreign_key_constraints=[]))
                )
        async with AsyncSession(engine) as session:
            saved = Connection(
                owner_id=owner,
                ownership_mode="user",
                provider_key="whatsapp",
                name="business",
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
                public_id=public_id,
                state="pending",
            )
            session.add(trigger)
            await session.flush()
            session.add(
                TriggerSubscription(
                    trigger_id=trigger.id,
                    connection_id=saved.id,
                    provider="whatsapp",
                    provider_subscription_id="waba:111:222",
                    state="pending",
                    client_state_digest=state_digest(TOKEN),
                    provider_state={
                        "app_id": "111",
                        "waba_id": "222",
                        "phone_id": "333",
                        "callback_url": f"https://receiver.example/api/v1/triggers/ingress/whatsapp/{public_id}",
                    },
                )
            )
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
    finally:
        async with base.begin() as connection:
            await connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await base.dispose()
