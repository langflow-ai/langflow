"""Leaving a shared receiver on real PostgreSQL, with every foreign key in place.

A receiver handoff writes ``trigger_subscription.trigger_id``, and the foreign
key check on that write takes a key-share lock on the new holder's trigger row.
A trigger's own lifecycle lock must not block that check, or two members that
leave at once deadlock: each holds its own trigger row, and one waits for the
receiver the other holds.
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.trigger.model import Trigger, TriggerSubscription
from langflow.services.database.models.user.model import User
from langflow.services.triggers.locking import lock_trigger

from tests.integration.triggers.test_listener_connection_deletion import listener_database  # noqa: F401

pytestmark = [pytest.mark.no_blockbuster, pytest.mark.integration]


async def _members(database, count: int):
    async with database.scope() as session:
        user = User(username=f"shared-receiver-{uuid4().hex}", password=str(uuid4()), is_active=True)
        session.add(user)
        await session.flush()
        flow = Flow(name="Shared receiver", user_id=user.id, data={"nodes": [], "edges": []})
        session.add(flow)
        await session.flush()
        triggers = []
        for index in range(count):
            trigger = Trigger(
                flow_id=flow.id,
                user_id=user.id,
                name=f"Member {index}",
                kind="pilot.item",
                provider="pilot",
                state="active",
                config={"mechanism_id": "pilot.webhook"},
            )
            session.add(trigger)
            await session.flush()
            triggers.append(trigger.id)
        receiver = TriggerSubscription(
            trigger_id=triggers[0],
            provider="pilot",
            provider_subscription_id=f"account:{uuid4().hex[:12]}",
            state="active",
        )
        session.add(receiver)
        await session.flush()
        return triggers, receiver.id


async def test_a_handoff_to_a_member_that_is_leaving_too_does_not_deadlock(listener_database):  # noqa: F811
    (holder, member), receiver_id = await _members(listener_database, 2)
    holder_locked = asyncio.Event()
    member_locked = asyncio.Event()

    async def holder_leaves():
        async with listener_database.scope() as session:
            # The core pause locks the leaving trigger, then release locks the receiver.
            await lock_trigger(session, holder)
            row = await session.get(TriggerSubscription, receiver_id, with_for_update=True, populate_existing=True)
            holder_locked.set()
            await member_locked.wait()
            # Let the member's leave queue behind the receiver lock first.
            await asyncio.sleep(0.5)
            # The member's pause has not committed, so it still looks live and inherits.
            row.trigger_id = member
            session.add(row)
            await session.flush()

    async def member_leaves():
        await holder_locked.wait()
        async with listener_database.scope() as session:
            await lock_trigger(session, member)
            member_locked.set()
            row = await session.get(TriggerSubscription, receiver_id, with_for_update=True, populate_existing=True)
            return row.trigger_id

    _, inherited = await asyncio.wait_for(asyncio.gather(holder_leaves(), member_leaves()), timeout=30)

    # The member's leave sees the handoff once it gets the receiver, and can hand it on or retire it.
    assert inherited == member
