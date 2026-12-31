"""Explicit trigger cascades for databases without foreign-key enforcement."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlmodel import col, delete

from langflow.services.database.models.trigger.model import (
    Trigger,
    TriggerCapture,
    TriggerEvent,
    TriggerRenewalObservation,
    TriggerSourceVersion,
    TriggerSubscription,
)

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

    Ledger rows go before captures, the order the dispatcher locks them in: it
    holds an event's row lock when it fills the open capture. Locking the
    capture first could deadlock with that dispatch on PostgreSQL. A capture's
    ``event_id`` is ``ON DELETE SET NULL``, so the ledger rows can go first.
    """
    if not trigger_ids:
        return
    from langflow.services.triggers.subscriptions import revoke_for_trigger

    for trigger_id in trigger_ids:
        await revoke_for_trigger(session, trigger_id=trigger_id)
    await session.exec(
        delete(TriggerRenewalObservation).where(col(TriggerRenewalObservation.trigger_id).in_(trigger_ids))
    )
    await session.exec(delete(TriggerSubscription).where(col(TriggerSubscription.trigger_id).in_(trigger_ids)))
    await session.exec(delete(TriggerSourceVersion).where(col(TriggerSourceVersion.trigger_id).in_(trigger_ids)))
    await session.exec(delete(TriggerEvent).where(col(TriggerEvent.trigger_id).in_(trigger_ids)))
    await session.exec(delete(TriggerCapture).where(col(TriggerCapture.trigger_id).in_(trigger_ids)))
    await session.exec(delete(Trigger).where(col(Trigger.id).in_(trigger_ids)))
