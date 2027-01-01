"""Explicit trigger cascades for databases without foreign-key enforcement."""

from __future__ import annotations

from typing import TYPE_CHECKING

from lfx.log.logger import logger
from sqlmodel import col, delete, select, update

from langflow.services.database.models.trigger.model import (
    Trigger,
    TriggerCapture,
    TriggerEvent,
    TriggerRenewalObservation,
    TriggerSourceVersion,
    TriggerSubscription,
)
from langflow.services.database.models.trigger.schemas import TriggerState, TriggerSubscriptionState

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession


async def delete_triggers(session: AsyncSession, *, trigger_ids: Sequence[UUID]) -> None:
    """Delete triggers and their children within the caller's transaction.

    SQLite does not enable foreign-key cascades by default. Remove payloads,
    captures, and subscriptions explicitly before their triggers so deletion
    works on both SQLite and PostgreSQL. Connection-level listener leases are
    independent.

    A provider can share one receiver among several triggers and hand it from a
    leaving trigger to another member. Every trigger in the batch is therefore
    taken out of service before any of them leaves, so none can be handed a
    receiver it is about to lose. Any live subscription still held by the batch
    afterwards is retired the way a pause retires it, never deleted outright,
    so its remote callback is reset or queued for cleanup.

    Every trigger in the batch is locked first, in trigger id order, whatever
    its state and whatever order the caller listed it in. Paused members are
    locked too, so a concurrent enable waits for the delete instead of making a
    batch member eligible to inherit a receiver. The order matches the one a
    shared delivery locks members in, so the two cannot deadlock.
    Ledger rows go before captures, the order the dispatcher locks them in: it
    holds an event's row lock when it fills the open capture. Locking the
    capture first could deadlock with that dispatch on PostgreSQL. A capture's
    ``event_id`` is ``ON DELETE SET NULL``, so the ledger rows can go first.
    """
    if not trigger_ids:
        return
    from langflow.services.triggers.locking import lock_trigger
    from langflow.services.triggers.subscriptions import retire_subscription, revoke_for_trigger

    for trigger_id in sorted(set(trigger_ids)):
        await lock_trigger(session, trigger_id)
    await session.exec(
        update(Trigger)
        .where(
            col(Trigger.id).in_(trigger_ids),
            col(Trigger.state).in_([TriggerState.ACTIVE.value, TriggerState.PENDING.value]),
        )
        .values(state=TriggerState.PAUSED.value)
    )
    await session.flush()
    for trigger_id in trigger_ids:
        await revoke_for_trigger(session, trigger_id=trigger_id)
    stranded = (
        await session.exec(
            select(TriggerSubscription).where(
                col(TriggerSubscription.trigger_id).in_(trigger_ids),
                TriggerSubscription.state != TriggerSubscriptionState.EXPIRED.value,
            )
        )
    ).all()
    for subscription in stranded:
        await logger.awarning(
            "Subscription %s stayed with deleted trigger %s; retiring it", subscription.id, subscription.trigger_id
        )
        await retire_subscription(session, subscription, trigger=None)
    if stranded:
        await session.flush()
    await session.exec(
        delete(TriggerRenewalObservation).where(col(TriggerRenewalObservation.trigger_id).in_(trigger_ids))
    )
    await session.exec(delete(TriggerSubscription).where(col(TriggerSubscription.trigger_id).in_(trigger_ids)))
    await session.exec(delete(TriggerSourceVersion).where(col(TriggerSourceVersion.trigger_id).in_(trigger_ids)))
    await session.exec(delete(TriggerEvent).where(col(TriggerEvent.trigger_id).in_(trigger_ids)))
    await session.exec(delete(TriggerCapture).where(col(TriggerCapture.trigger_id).in_(trigger_ids)))
    await session.exec(delete(Trigger).where(col(Trigger.id).in_(trigger_ids)))
