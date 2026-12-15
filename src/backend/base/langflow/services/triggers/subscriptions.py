"""Provider-side subscriptions, and the leased job that keeps them alive.

A push trigger only works while the provider still has a live subscription
pointing at Langflow, and every wave-1 provider expires them fast: Microsoft
Graph mail and calendar last seven days, rich notifications one day, files
thirty; Google channels and Gmail watches last seven. Nothing renews itself, so
a trigger that is not renewed ahead of expiry simply stops firing, silently.

Three ideas do the work.

**Renewal is leased, not per replica.** Every API replica may run the loop and
exactly one does at a time, held by the same ``trigger_lease`` row idiom the
dispatcher uses, so a provider never sees N renewals of one subscription. Each
row is additionally claimed with its own short lease before it is renewed, so a
slow provider call cannot be started twice inside one pass.

**The lead time follows the provider, not the clock.** ``renew_after`` is
computed from the subscription's own lifetime - half of it, capped at a day - so
a seven-day mail subscription renews a day early and a one-day rich-notification
subscription renews twelve hours early, without either one needing its own knob.

**The provider call is somebody else's.** TRG-4 owns the store, the schedule,
the lease, and the lifecycle transitions; the HTTP call that actually renews a
Graph subscription or re-creates a Google channel belongs to the provider ticket
that created it. Renewers register here, and a subscription whose provider has
no registered renewer is left alone rather than quietly marked broken - which is
the honest OSS behaviour when no provider bundle is installed.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Protocol

from lfx.log.logger import logger
from sqlmodel import col, select

from langflow.services.database.models.connection.model import Connection
from langflow.services.database.models.connection.schemas import PersistedConnectionStatus
from langflow.services.database.models.trigger.model import Trigger, TriggerRenewalObservation, TriggerSubscription
from langflow.services.database.models.trigger.schemas import TriggerState, TriggerSubscriptionState
from langflow.services.deps import get_settings_service, session_scope
from langflow.services.triggers import leases
from langflow.services.triggers.constants import (
    AUDIT_SUBSCRIPTION_CREATE,
    AUDIT_SUBSCRIPTION_HANDOFF,
    AUDIT_SUBSCRIPTION_RENEW,
    AUDIT_SUBSCRIPTION_REVOKE,
    SUBSCRIPTION_LEASE_NAME,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession

#: Graph lifecycle events, as Graph spells them.
LIFECYCLE_REAUTHORIZATION_REQUIRED = "reauthorizationRequired"
LIFECYCLE_SUBSCRIPTION_REMOVED = "subscriptionRemoved"
LIFECYCLE_MISSED = "missed"

#: Connection states that make every subscription behind them dead.
_UNUSABLE_CONNECTION_STATUSES = frozenset(
    {PersistedConnectionStatus.REVOKED.value, PersistedConnectionStatus.EXPIRED.value}
)

#: Renewal failure bookkeeping, kept on ``provider_state`` so no migration is
#: needed and a successful renewal can clear it in one assignment.
_FAILURE_COUNT_KEY = "renew_failures"
_FAILURE_REASON_KEY = "renew_last_error"
_FAILURE_AT_KEY = "renew_last_failed_at"
_FAILURE_KEYS = frozenset({_FAILURE_COUNT_KEY, _FAILURE_REASON_KEY, _FAILURE_AT_KEY})

#: ``session.info`` key for renewal audits waiting on their transaction's commit.
_DEFERRED_AUDITS_KEY = "trigger_subscription_deferred_audits"
#: How many subscriptions this session has retired. A row-less leave reads the
#: change across its ``release`` call to count what the provider retired there.
_RETIRED_COUNT_KEY = "trigger_subscription_retired_count"

_NEEDS_RECONNECT_REASON = "The provider subscription needs to be re-authorized. Reconnect the connection."


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


class SubscriptionRenewer(Protocol):
    """One provider's renewal call.

    Returns the subscription's new expiry. Raising is how a renewer reports
    failure; the caller records it and retries on the next pass.
    """

    async def __call__(self, session: AsyncSession, subscription: TriggerSubscription) -> datetime: ...


class SubscriptionRevoker(Protocol):
    """One provider's "delete this subscription" call.

    Registered alongside the renewer and for the same reason: TRG-4 owns the
    store, the schedule, and the lifecycle transitions, while the HTTP call that
    actually deletes a Graph subscription or stops a Google channel belongs to
    the provider ticket that created it.

    Raising is not fatal. A local row is retired either way - a trigger the
    owner paused must stop accepting deliveries immediately, whatever the
    provider says - and the failure is logged so the remote object can be
    reconciled later rather than blocking the owner's action now.
    """

    async def __call__(self, session: AsyncSession, subscription: TriggerSubscription) -> None: ...


_RENEWERS: dict[str, SubscriptionRenewer] = {}
_REVOKERS: dict[str, SubscriptionRevoker] = {}


class _ProviderUnavailableError(RuntimeError):
    """A catalog reload removed a renewal handler before it was invoked."""


async def _renew_extension(session: AsyncSession, subscription: TriggerSubscription) -> datetime:
    """Resolve the current trusted hook instead of retaining an old descriptor."""
    from langflow.services.triggers.providers.registry import get_provider

    extension = get_provider(subscription.provider)
    if extension is None or extension.renew is None:
        msg = "The trigger provider's subscription renewal handler is unavailable."
        raise _ProviderUnavailableError(msg)
    return await extension.renew(session, subscription)


def _ensure_source_handlers(provider: str) -> None:
    """Install the built-in source handlers after import cycles have settled."""
    from langflow.services.triggers.providers.registry import get_provider

    extension = get_provider(provider)
    if extension is not None:
        from langflow.services.triggers.source_subscription import revoke_source

        if extension.renew is not None:
            _RENEWERS.setdefault(provider, _renew_extension)
        elif _RENEWERS.get(provider) is _renew_extension:
            _RENEWERS.pop(provider)
        _REVOKERS.setdefault(provider, revoke_source)
        return
    if provider not in {"microsoft", "google"}:
        if _RENEWERS.get(provider) is _renew_extension:
            _RENEWERS.pop(provider)
        return
    from langflow.services.triggers.source_subscription import renew_source, revoke_source

    _RENEWERS.setdefault(provider, renew_source)
    _REVOKERS.setdefault(provider, revoke_source)


def register_renewer(provider: str, renewer: SubscriptionRenewer) -> None:
    """Register a provider's renewal call. TRG-6 supplies the wave-1 ones."""
    _RENEWERS[provider] = renewer


def unregister_renewer(provider: str) -> None:
    _RENEWERS.pop(provider, None)


def registered_renewers() -> set[str]:
    return set(_RENEWERS)


def register_revoker(provider: str, revoker: SubscriptionRevoker) -> None:
    """Register a provider's deletion call. TRG-6 supplies the wave-1 ones."""
    _REVOKERS[provider] = revoker


def unregister_revoker(provider: str) -> None:
    _REVOKERS.pop(provider, None)


def registered_revokers() -> set[str]:
    return set(_REVOKERS)


async def _revoke_remote(session: AsyncSession, row: TriggerSubscription) -> None:
    """Ask the provider to delete the subscription, best effort.

    When a provider is temporarily unavailable, retain a durable cleanup
    intent. Local retirement still stops deliveries immediately, and the
    remote operation can finish after its installed handler is available.
    """
    if row.provider in {"microsoft", "google"}:
        from langflow.services.triggers.source_cleanup import enqueue_cleanup

        await enqueue_cleanup(session, row)
        return
    _ensure_source_handlers(row.provider)
    revoker = _REVOKERS.get(row.provider)
    if revoker is None:
        from langflow.services.triggers.source_cleanup import enqueue_cleanup

        await enqueue_cleanup(session, row)
        return
    try:
        await revoker(session, row)
    except Exception:  # noqa: BLE001 - the owner's pause must not depend on the provider answering
        await logger.aexception("Subscription %s could not be deleted at provider %s", row.id, row.provider)


def shares_receivers(provider: str | None) -> bool:
    """Whether this provider's subscriptions can be shared by several triggers."""
    from langflow.services.triggers.providers.registry import get_provider

    extension = get_provider(provider or "")
    return extension is not None and extension.release is not None


def _sharing_providers() -> list[str]:
    """Providers whose subscriptions can be shared by several triggers."""
    from langflow.services.triggers.providers.registry import all_providers

    return sorted(extension.provider_id for extension in all_providers() if extension.release is not None)


async def release_subscription(session: AsyncSession, row: TriggerSubscription | None, *, trigger: Trigger) -> bool:
    """Tell a sharing provider that ``trigger`` is leaving. True when ``row`` stays live.

    A provider whose receiver serves several triggers keeps one subscription
    row for all of them, held by one trigger at a time. Its ``release`` hook
    decides what a leave means: hand the row to another member and keep it
    live (``True``), or let the caller retire it as usual (``False``).

    ``row`` is ``None`` when the leaving trigger holds no live row but may use
    a receiver another trigger holds. The provider can then lock that receiver,
    so concurrent leaves are serialized, and replace a holder that is no longer
    live. Providers without the hook are unaffected: the answer is ``False``.

    ``True`` promises that another member now holds ``row``, so the provider
    must have moved ``row.trigger_id`` off the leaving trigger. A row still
    held by it would be deleted with it, or left with a trigger that no longer
    uses it, so that answer counts as ``False`` and the row is retired.
    """
    from langflow.services.triggers.providers.registry import get_provider

    extension = get_provider((row.provider if row is not None else trigger.provider) or "")
    if extension is None or extension.release is None:
        return False
    kept = await extension.release(session, row, trigger) is True
    if kept and row is not None and row.trigger_id == trigger.id:
        await logger.awarning(
            "Provider %s kept subscription %s on leaving trigger %s; retiring it", row.provider, row.id, trigger.id
        )
        return False
    return kept


async def retire_subscription(session: AsyncSession, row: TriggerSubscription, *, trigger: Trigger | None) -> bool:
    """Retire one live subscription unless its provider hands it on. True when retired.

    Pause, node removal, reconnect, deletion, and lost connections retire
    subscriptions through here, so a receiver shared by several triggers is not
    retired while another member still uses it. ``trigger`` is the trigger that
    is leaving. A provider that decides inside ``release`` to retire a receiver
    itself passes ``None``, which skips the release step.
    """
    if trigger is not None and await release_subscription(session, row, trigger=trigger):
        return False
    await _revoke_remote(session, row)
    row.state = TriggerSubscriptionState.EXPIRED.value
    row.renew_after = None
    row.updated_at = _now()
    session.add(row)
    session.info[_RETIRED_COUNT_KEY] = session.info.get(_RETIRED_COUNT_KEY, 0) + 1
    return True


def renew_after_for(*, created_at: datetime, expires_at: datetime) -> datetime:
    """When a subscription with this lifetime should be renewed.

    Half its lifetime, capped by the configured lead. Both bounds matter: the
    fraction keeps a short-lived subscription from being renewed at the last
    second, and the cap keeps a thirty-day subscription from being renewed
    fifteen days early and wasting fourteen days of validity.
    """
    settings = get_settings_service().settings
    lifetime = (expires_at - created_at).total_seconds()
    lead = min(lifetime * settings.trigger_subscription_renew_fraction, settings.trigger_subscription_renew_lead_cap_s)
    return expires_at - timedelta(seconds=max(lead, 0))


async def upsert_subscription(
    session: AsyncSession,
    *,
    trigger_id: UUID,
    connection_id: UUID | None,
    provider: str,
    provider_subscription_id: str,
    client_state_digest: str | None,
    expires_at: datetime | None,
    provider_state: dict[str, Any] | None = None,
) -> TriggerSubscription:
    """Record (or refresh) the provider-side object backing a push trigger."""
    statement = select(TriggerSubscription).where(
        TriggerSubscription.provider == provider,
        TriggerSubscription.provider_subscription_id == provider_subscription_id,
    )
    row = (await session.exec(statement)).first()
    now = _now()
    created = row is None
    if row is None:
        row = TriggerSubscription(
            trigger_id=trigger_id,
            connection_id=connection_id,
            provider=provider,
            provider_subscription_id=provider_subscription_id,
        )
    row.client_state_digest = client_state_digest
    row.provider_state = provider_state or {}
    row.expires_at = expires_at
    row.renew_after = renew_after_for(created_at=now, expires_at=expires_at) if expires_at is not None else None
    row.state = TriggerSubscriptionState.ACTIVE.value
    row.updated_at = now
    session.add(row)
    await session.flush()
    await session.refresh(row)
    if created:
        await audit_subscription_creation(session, trigger_id=trigger_id)
    return row


async def _set_trigger_state(session: AsyncSession, *, trigger_id: UUID, state: str, reason: str) -> None:
    row = await session.get(Trigger, trigger_id)
    if row is None or row.state == state:
        return
    row.state = state
    row.last_error = reason
    row.updated_at = _now()
    if state == TriggerState.NEEDS_RECONNECT.value:
        from langflow.services.triggers.connection_recovery import record_connection_failure

        record_connection_failure(row, failed_at=row.updated_at)
    session.add(row)
    await session.flush()


async def apply_lifecycle(session: AsyncSession, *, trigger_id: UUID, subscription_id: str, event: str) -> bool:
    """Act on one Graph lifecycle notification. True when something changed.

    Graph sends these instead of - not alongside - the notification you were
    expecting, so ignoring them means a trigger that has stopped firing looks
    healthy. ``reauthorizationRequired`` schedules a renewal, which also
    reauthorizes the subscription with a fresh access token. A removed
    subscription is marked expired and queued for replacement; ``missed``
    requests a source resync.

    ``trigger_id`` is the trigger whose ``clientState`` verified the delivery.
    The subscription id comes from the body, so without that scope a delivery
    verified for one trigger could retire another trigger's subscription.
    """
    statement = select(TriggerSubscription).where(
        TriggerSubscription.trigger_id == trigger_id,
        TriggerSubscription.provider_subscription_id == subscription_id,
    )
    row = (await session.exec(statement)).first()
    if row is None:
        return False

    if event == LIFECYCLE_MISSED:
        row.provider_state = {**(row.provider_state or {}), "missed_at": _now().isoformat()}
        session.add(row)
        await session.flush()
        return True

    if event == LIFECYCLE_REAUTHORIZATION_REQUIRED:
        # Graph can send this when an access token is about to expire. A PATCH
        # renewal reauthorizes the subscription with the refreshed credential;
        # a user reconnect is only needed if the connection actually fails.
        row.renew_after = _now()
        session.add(row)
        await session.flush()
        return True

    if event == LIFECYCLE_SUBSCRIPTION_REMOVED:
        row.state = TriggerSubscriptionState.EXPIRED.value
        row.updated_at = _now()
        session.add(row)
        # A removed subscription is not evidence that consent was revoked.
        # The ingress route enqueues a durable resubscribe hint; leave the
        # trigger active so its dispatcher can process that work.
        return True

    return False


async def _sharing_trigger(
    session: AsyncSession, *, trigger_id: UUID, rows: Sequence[TriggerSubscription]
) -> Trigger | None:
    """The leaving trigger when its provider shares receivers, else None.

    A provider without a ``release`` hook never needs it, so a trigger that
    holds rows only from such providers is not read again.
    """
    if rows:
        if not any(shares_receivers(row.provider) for row in rows):
            return None
        return await session.get(Trigger, trigger_id)
    trigger = await session.get(Trigger, trigger_id)
    return trigger if trigger is not None and shares_receivers(trigger.provider) else None


async def revoke_for_trigger(session: AsyncSession, *, trigger_id: UUID) -> int:
    """Retire every subscription behind one trigger. Returns how many.

    Pause, node removal, reconnect, and deletion all come through here. A
    provider that shares one receiver among several triggers is asked first,
    through ``release``, so the leaving trigger cannot take the receiver away
    from the others. A subscription it hands to another member stays live and
    is not counted. A receiver the provider retires inside a row-less
    ``release``, because the leaving trigger was its last member, is counted
    and audited like one this trigger held.
    """
    statement = select(TriggerSubscription).where(
        TriggerSubscription.trigger_id == trigger_id,
        TriggerSubscription.state != TriggerSubscriptionState.EXPIRED.value,
    )
    rows = (await session.exec(statement)).all()
    trigger = await _sharing_trigger(session, trigger_id=trigger_id, rows=rows)
    retired = 0
    for row in rows:
        retired += int(await retire_subscription(session, row, trigger=trigger))
    if not rows and trigger is not None:
        # The trigger holds no row of its own but may use a receiver another
        # trigger holds. Its provider still hears about the leave, and may
        # retire the receiver through retire_subscription when no member is left.
        before = session.info.get(_RETIRED_COUNT_KEY, 0)
        await release_subscription(session, None, trigger=trigger)
        retired += session.info.get(_RETIRED_COUNT_KEY, 0) - before
    if rows:
        await session.flush()
    if retired:
        await _audit_subscription(AUDIT_SUBSCRIPTION_REVOKE, trigger_id=trigger_id, count=retired, session=session)
    return retired


async def revoke_for_connection(session: AsyncSession, *, connection_id: UUID) -> int:
    """Disarm this connection's receivers in the same transaction as revocation."""
    from langflow.services.triggers.locking import lock_trigger

    identifiers = (
        await session.exec(select(Trigger.id).where(Trigger.connection_id == connection_id).order_by(Trigger.id))
    ).all()
    retired = 0
    for identifier in identifiers:
        row = await lock_trigger(session, identifier)
        if row is None or row.connection_id != connection_id:
            continue
        retired += await revoke_for_trigger(session, trigger_id=identifier)
        if row.state in {TriggerState.ACTIVE.value, TriggerState.PENDING.value}:
            await _set_trigger_state(
                session,
                trigger_id=identifier,
                state=TriggerState.NEEDS_RECONNECT.value,
                reason=_NEEDS_RECONNECT_REASON,
            )
    return retired


async def revoke_unusable_connections(session: AsyncSession) -> int:
    """Retire subscriptions whose connection the owner revoked or let expire.

    A revoked connection cannot be renewed and its deliveries can no longer be
    acted on, so the subscription is retired and the trigger says why - rather
    than the trigger sitting in ``active`` while nothing arrives.

    A trigger that uses a receiver another trigger holds has no row of its own,
    so the subscription join never reaches it. Those triggers are found by
    their own connection instead, for providers that share receivers only.

    Every trigger of a sharing provider that this sweep can make leave is
    locked first, in trigger id order, before any ``release`` runs. A pause
    locks its trigger and then the shared receiver, so a sweep that locked a
    member after a ``release`` had locked the receiver could deadlock with it.
    Each subscription is read again once the locks are held, so a pause that
    committed while the sweep waited is not undone.
    """
    from langflow.services.triggers.locking import lock_trigger

    statement = (
        select(TriggerSubscription, Connection)
        .join(Connection, Connection.id == TriggerSubscription.connection_id)
        .where(
            TriggerSubscription.state != TriggerSubscriptionState.EXPIRED.value,
            col(Connection.status).in_(sorted(_UNUSABLE_CONNECTION_STATUSES)),
        )
    )
    rows = (await session.exec(statement)).all()
    members = await _unusable_member_ids(session)
    leaving = {subscription.trigger_id for subscription, _ in rows if shares_receivers(subscription.provider)}
    for trigger_id in sorted(leaving | set(members)):
        await lock_trigger(session, trigger_id)
    retired = 0
    for read, _connection in rows:
        trigger_id = read.trigger_id
        # The rows were read before the locks. A pause or a rebind that
        # committed in between may already have handed the receiver on,
        # retired it, or given it a usable connection, so decide again from
        # what is stored now. A shared receiver is locked here, after every
        # trigger lock, the order ``release`` takes it in anyway, so a member
        # that leaves without a row cannot retire it under the sweep.
        subscription = await session.get(
            TriggerSubscription,
            read.id,
            populate_existing=True,
            with_for_update=shares_receivers(read.provider),
        )
        if (
            subscription is None
            or subscription.state == TriggerSubscriptionState.EXPIRED.value
            or subscription.trigger_id != trigger_id
            or not await _connection_unusable(session, subscription.connection_id)
        ):
            continue
        # Read before a sharing provider can hand the receiver to another
        # member: the trigger that lost its connection is the current holder.
        trigger = await session.get(Trigger, trigger_id) if shares_receivers(subscription.provider) else None
        # Best effort only: the credential this call would need is the one the
        # owner just revoked, so it will usually fail. The local row is retired
        # regardless, which is what stops Langflow acting on it, unless another
        # trigger sharing the receiver takes it over.
        retired += int(await retire_subscription(session, subscription, trigger=trigger))
        await _set_trigger_state(
            session,
            trigger_id=trigger_id,
            state=TriggerState.NEEDS_RECONNECT.value,
            reason=_NEEDS_RECONNECT_REASON,
        )
    if rows:
        await session.flush()
    retired += await _release_unusable_members(session, members)
    return retired


async def _connection_unusable(session: AsyncSession, connection_id: UUID | None) -> bool:
    """Whether the stored connection is still revoked or expired, read past the session's cache."""
    if connection_id is None:
        return False
    connection = await session.get(Connection, connection_id, populate_existing=True)
    return connection is not None and connection.status in _UNUSABLE_CONNECTION_STATUSES


async def _unusable_member_ids(session: AsyncSession) -> list[UUID]:
    """Live triggers of sharing providers whose own connection is unusable, in id order."""
    providers = _sharing_providers()
    if not providers:
        return []
    return list(
        (
            await session.exec(
                select(Trigger.id)
                .join(Connection, col(Connection.id) == col(Trigger.connection_id))
                .where(
                    col(Trigger.provider).in_(providers),
                    col(Trigger.state).in_([TriggerState.ACTIVE.value, TriggerState.PENDING.value]),
                    col(Connection.status).in_(sorted(_UNUSABLE_CONNECTION_STATUSES)),
                )
                .order_by(col(Trigger.id))
            )
        ).all()
    )


async def _release_unusable_members(session: AsyncSession, identifiers: Sequence[UUID]) -> int:
    """Release live triggers of sharing providers whose own connection is unusable.

    Such a trigger fails the provider's membership checks, so it silently stops
    receiving. It leaves the receiver the way a revoked connection makes it
    leave in ``revoke_for_connection``, and says why. The caller has already
    locked every one of ``identifiers``.
    """
    from langflow.services.triggers.locking import lock_trigger

    live = [TriggerState.ACTIVE.value, TriggerState.PENDING.value]
    retired = 0
    for identifier in identifiers:
        row = await lock_trigger(session, identifier)
        if row is None or row.state not in live or row.connection_id is None:
            continue
        # Decide from the locked row: a rebind that committed after the read
        # above may already have given it a usable connection.
        if not await _connection_unusable(session, row.connection_id):
            continue
        retired += await revoke_for_trigger(session, trigger_id=identifier)
        await _set_trigger_state(
            session,
            trigger_id=identifier,
            state=TriggerState.NEEDS_RECONNECT.value,
            reason=_NEEDS_RECONNECT_REASON,
        )
    return retired


async def claim_due(session: AsyncSession, *, owner: str, limit: int, lease_ttl_s: float) -> list[UUID]:
    """Claim subscriptions that are due for renewal. Returns their ids.

    The claim is a guarded conditional UPDATE per row, exactly like the
    dispatcher's event claim, so a renewal in flight on one replica is invisible
    to another even inside the same pass.
    """
    from sqlmodel import update

    now = _now()
    statement = (
        select(TriggerSubscription.id)
        .where(
            TriggerSubscription.state == TriggerSubscriptionState.ACTIVE.value,
            col(TriggerSubscription.renew_after).is_not(None),
            col(TriggerSubscription.renew_after) <= now,
        )
        .order_by(col(TriggerSubscription.renew_after))
        .limit(limit)
    )
    candidates = list((await session.exec(statement)).all())
    claimed: list[UUID] = []
    for subscription_id in candidates:
        guard = update(TriggerSubscription).where(
            TriggerSubscription.id == subscription_id,
            TriggerSubscription.state == TriggerSubscriptionState.ACTIVE.value,
        )
        # Only take a row whose lease is free or expired.
        guard = guard.where(
            (col(TriggerSubscription.lease_until).is_(None)) | (col(TriggerSubscription.lease_until) <= now)
        )
        result = await session.exec(  # type: ignore[call-overload]
            guard.values(lease_owner=owner, lease_until=now + timedelta(seconds=lease_ttl_s))
        )
        if result.rowcount == 1:
            claimed.append(subscription_id)
    await session.flush()
    return claimed


async def _refresh_claim(session: AsyncSession, *, subscription_id: UUID, owner: str) -> bool:
    """Extend this owner's claim on one row. False when somebody else holds it now.

    Rows are claimed together at the start of a pass but renewed one provider
    call at a time, so a slow pass can outlive the claims on its later rows and
    another replica can reclaim them. Accounting requires a matching owner
    and a live claim; a late response cannot revive an expired claim.
    """
    from sqlmodel import update

    ttl_s = get_settings_service().settings.trigger_lease_ttl_s
    guard = (
        update(TriggerSubscription)
        .where(
            TriggerSubscription.id == subscription_id,
            TriggerSubscription.lease_owner == owner,
            TriggerSubscription.lease_until > _now(),
            TriggerSubscription.state == TriggerSubscriptionState.ACTIVE.value,
        )
        .values(lease_until=_now() + timedelta(seconds=ttl_s))
        .execution_options(synchronize_session=False)
    )
    result = await session.exec(guard)  # type: ignore[call-overload]
    return result.rowcount == 1


async def renew_one(session: AsyncSession, *, subscription_id: UUID, owner: str) -> bool:
    """Renew one subscription this owner has claimed. True when its expiry moved.

    A row whose claim was taken over by another replica is left alone, so a
    provider never sees two renewals of one subscription from one pass each.
    The pass heartbeats claims during provider I/O. Accounting checks that
    this claim is still live before committing any returned metadata.

    A provider with no registered renewer is left exactly as it was - claimed,
    then released - because "no bundle installed" is not the same as "renewal
    failed", and recording it as a failure would fill an operator's audit log
    with a problem they do not have.

    Audits are deferred onto the session and written by :func:`run_renewal_pass`
    once the transaction has committed.
    """
    row = await session.get(TriggerSubscription, subscription_id)
    if row is None or row.lease_owner != owner or row.state != TriggerSubscriptionState.ACTIVE.value:
        return False
    _ensure_source_handlers(row.provider)
    renewer = _RENEWERS.get(row.provider)
    if renewer is None:
        row.lease_owner = None
        row.lease_until = None
        session.add(row)
        await session.flush()
        return False
    previous_expires_at = _as_aware(row.expires_at)
    try:
        expires_at = await renewer(session, row)
    except _ProviderUnavailableError:
        row.lease_owner = None
        row.lease_until = None
        session.add(row)
        await session.flush()
        return False
    except Exception as exc:  # noqa: BLE001 - a provider failure is retried, not raised
        with session.no_autoflush:
            if not await _refresh_claim(session, subscription_id=subscription_id, owner=owner):
                await session.rollback()
                return False
        await _record_renewal_failure(session, row=row, exc=exc)
        _record_renewal_observation(session, row=row, previous_expires_at=previous_expires_at, outcome="failed")
        return False

    # Provider I/O finishes before taking any write lock. Suppress autoflush
    # until the conditional ownership check has accepted the returned changes.
    with session.no_autoflush:
        if not await _refresh_claim(session, subscription_id=subscription_id, owner=owner):
            from langflow.services.triggers.lease_guard import LeaseLostError

            msg = "Subscription ownership changed during renewal."

            raise LeaseLostError(msg)
    expires_at = _as_aware(expires_at) or _now()
    row.expires_at = expires_at
    row.renew_after = (
        _now() + timedelta(days=1)
        if (row.provider_state or {}).get("kind") == "gmail"
        else renew_after_for(created_at=_now(), expires_at=expires_at)
    )
    row.state = TriggerSubscriptionState.ACTIVE.value
    row.provider_state = {key: value for key, value in (row.provider_state or {}).items() if key not in _FAILURE_KEYS}
    row.lease_owner = None
    row.lease_until = None
    row.updated_at = _now()
    session.add(row)
    await session.flush()
    await _clear_renewal_error(session, trigger_id=row.trigger_id)
    _defer_audit(session, AUDIT_SUBSCRIPTION_RENEW, trigger_id=row.trigger_id, count=1)
    _record_renewal_observation(session, row=row, previous_expires_at=previous_expires_at, outcome="renewed")
    return True


def _record_renewal_observation(session, *, row, previous_expires_at: datetime | None, outcome: str) -> None:
    """Stage only a fenced result, in the same commit as its subscription state."""
    if previous_expires_at is None:
        # A nonexpiring mechanism has no renewal-coverage boundary to measure.
        return
    now = _now()
    session.add(
        TriggerRenewalObservation(
            trigger_id=row.trigger_id,
            subscription_id=row.id,
            observed_at=now,
            previous_expires_at=previous_expires_at,
            expires_at=row.expires_at if outcome == "renewed" else None,
            outcome=outcome,
            gap_seconds=max((now - previous_expires_at).total_seconds(), 0) if outcome == "renewed" else 0,
        )
    )


async def _record_renewal_failure(session: AsyncSession, *, row: TriggerSubscription, exc: Exception) -> None:
    """Back off and stay claimable. Retire only once the provider has expired it.

    A transient failure must not be terminal. ``claim_due`` only claims ACTIVE
    rows and ``intake._subscription_secrets`` only reads an ACTIVE row's
    ``client_state_digest``, so moving to ERROR on the first bad renewal would
    do two things at once: stop the subscription ever being retried, and start
    rejecting deliveries that are still perfectly valid - the exact silent stop
    this module exists to prevent, arrived at from the other direction.

    So the row stays ACTIVE with ``renew_after`` pushed out by an exponential
    backoff, and only becomes ERROR once ``expires_at`` has actually passed, at
    which point there is nothing left to renew. Consecutive failures are counted
    on ``provider_state`` and surfaced on the trigger past the threshold, so an
    owner sees a subscription that is struggling before it dies.
    """
    settings = get_settings_service().settings
    failures = int((row.provider_state or {}).get(_FAILURE_COUNT_KEY, 0)) + 1
    delay = min(
        settings.trigger_subscription_retry_backoff_base_s * (2 ** (failures - 1)),
        settings.trigger_subscription_retry_backoff_cap_s,
    )
    now = _now()
    expires_at = _as_aware(row.expires_at)
    expired = expires_at is not None and expires_at <= now

    row.provider_state = {
        **(row.provider_state or {}),
        _FAILURE_COUNT_KEY: failures,
        _FAILURE_REASON_KEY: type(exc).__name__,
        _FAILURE_AT_KEY: now.isoformat(),
    }
    if expired:
        # Nothing left to renew: the provider has already dropped it, and the
        # owner has to re-subscribe. Stop spending renewal attempts on it.
        row.state = TriggerSubscriptionState.ERROR.value
        row.renew_after = None
    else:
        row.renew_after = now + timedelta(seconds=delay)
    row.lease_owner = None
    row.lease_until = None
    row.updated_at = now
    session.add(row)
    await session.flush()

    await logger.aexception(
        "Subscription %s renewal failed for provider %s (attempt %s)", row.id, row.provider, failures
    )
    if expired or failures >= settings.trigger_subscription_failure_threshold:
        await _set_trigger_error(
            session,
            trigger_id=row.trigger_id,
            message=(
                "The provider subscription behind this trigger could not be renewed after "
                f"{failures} attempts. Reconnect the connection if this persists."
            ),
        )
    _defer_audit(session, AUDIT_SUBSCRIPTION_RENEW, trigger_id=row.trigger_id, count=0, result="deny")


async def _set_trigger_error(session: AsyncSession, *, trigger_id: UUID, message: str) -> None:
    """Surface a persistent renewal problem without disarming the trigger.

    The state is left alone for the same reason TRG-3's listener leaves it
    alone: a struggling provider is not an owner misconfiguration, and taking
    the trigger out of ``active`` would stop the retry that is meant to fix it.
    """
    row = await session.get(Trigger, trigger_id)
    if row is None or row.last_error == message:
        return
    row.last_error = message
    row.updated_at = _now()
    session.add(row)
    await session.flush()


async def _clear_renewal_error(session: AsyncSession, *, trigger_id: UUID) -> None:
    """A successful renewal disproves the banner a failing one raised."""
    row = await session.get(Trigger, trigger_id)
    if row is None or not row.last_error or "could not be renewed" not in row.last_error:
        return
    row.last_error = None
    row.updated_at = _now()
    session.add(row)
    await session.flush()


async def run_renewal_pass(*, owner: str) -> int:
    """Take the renewal lease and, when held, renew everything that is due."""
    settings = get_settings_service().settings
    async with session_scope() as session:
        held = await leases.acquire(
            session, name=SUBSCRIPTION_LEASE_NAME, owner=owner, ttl_s=settings.trigger_lease_ttl_s
        )
    if not held:
        return 0

    from sqlmodel import update

    from langflow.services.triggers.lease_guard import LeaseLostError, run_guarded

    async def heartbeat(session, *, now, ttl_s):
        await session.exec(
            update(TriggerSubscription)
            .where(
                TriggerSubscription.state == TriggerSubscriptionState.ACTIVE.value,
                TriggerSubscription.lease_owner == owner,
                TriggerSubscription.lease_until > now,
            )
            .values(lease_until=now + timedelta(seconds=ttl_s))
        )

    try:
        return await run_guarded(
            _renew_claimed(owner=owner),
            name=SUBSCRIPTION_LEASE_NAME,
            owner=owner,
            ttl_s=settings.trigger_lease_ttl_s,
            heartbeat=heartbeat,
        )
    except LeaseLostError:
        await logger.awarning("Subscription renewal stopped after losing its lease")
        return 0


async def _renew_claimed(*, owner: str) -> int:
    settings = get_settings_service().settings
    # The sweep has its own transaction. A sharing provider's release hook
    # that fails rolls back only the sweep, so the members it reached stay
    # eligible for the next pass, and unrelated subscriptions are still renewed.
    try:
        async with session_scope() as session:
            await revoke_unusable_connections(session)
    except Exception as exc:  # noqa: BLE001 - one failing sweep must not stop every renewal
        await logger.awarning("Retiring subscriptions on unusable connections failed (%s)", type(exc).__name__)
    async with session_scope() as session:
        claimed = await claim_due(
            session,
            owner=owner,
            limit=settings.trigger_subscription_max_per_poll,
            lease_ttl_s=settings.trigger_lease_ttl_s,
        )

    renewed = 0
    for subscription_id in claimed:
        # Independent heartbeats maintain the lease; this check never revives
        # an expired lease when a provider returns late.
        async with session_scope() as session:
            held = await leases.holder(session, name=SUBSCRIPTION_LEASE_NAME) == owner
        if not held:
            break
        # One transaction per subscription: a provider that fails on one must
        # not roll back the renewals that already succeeded.
        async with session_scope() as session:
            renewed += int(await renew_one(session, subscription_id=subscription_id, owner=owner))
            deferred = session.info.pop(_DEFERRED_AUDITS_KEY, [])
        # Audited after the commit. A durable audit waits for the writer's own
        # connection to commit, which SQLite cannot do past this open write -
        # the pass would hang and roll the renewal back.
        for action, trigger_id, count, result in deferred:
            await _audit_subscription(action, trigger_id=trigger_id, count=count, result=result)
    return renewed


def _defer_audit(session: AsyncSession, action: str, *, trigger_id: UUID, count: int, result: str = "allow") -> None:
    session.info.setdefault(_DEFERRED_AUDITS_KEY, []).append((action, trigger_id, count, result))


async def audit_subscription_creation(session: AsyncSession, *, trigger_id: UUID) -> None:
    """Keep best-effort creation evidence inside the subscription transaction."""
    settings = get_settings_service().auth_settings
    if not settings.AUTHZ_AUDIT_ENABLED:
        return
    if settings.AUTHZ_AUDIT_DURABLE:
        from langflow.services.authorization.audit import AuditPersistenceError

        try:
            await _audit_subscription(AUDIT_SUBSCRIPTION_CREATE, trigger_id=trigger_id, count=1, session=session)
            await session.flush()
        except Exception:  # noqa: BLE001 - audit storage errors can contain credentials
            raise AuditPersistenceError from None
        return
    try:
        # An independent writer could commit a create audit after this transaction
        # rolls back. The savepoint keeps the row atomic without making an audit
        # failure abort the subscription in best-effort mode.
        async with session.begin_nested():
            await _audit_subscription(
                AUDIT_SUBSCRIPTION_CREATE, trigger_id=trigger_id, count=1, session=session, required=True
            )
            await session.flush()
    except Exception as exc:  # noqa: BLE001 - best-effort audit failure must not abort subscription creation
        await logger.awarning("Subscription creation audit failed for trigger %s (%s)", trigger_id, type(exc).__name__)


async def audit_subscription_handoff(session: AsyncSession, *, trigger_id: UUID, previous_trigger_id: UUID) -> None:
    """Record that a receiver shared by several triggers moved to another member.

    The subscription stays live through a handoff, so neither the leaving
    trigger's revoke audit nor a new creation audit describes it.
    """
    await _audit_subscription(
        AUDIT_SUBSCRIPTION_HANDOFF,
        trigger_id=trigger_id,
        count=1,
        session=session,
        details={"previous_trigger_id": str(previous_trigger_id)},
    )


async def _audit_subscription(
    action: str,
    *,
    trigger_id: UUID,
    count: int,
    result: str = "allow",
    session: AsyncSession | None = None,
    required: bool = False,
    details: dict[str, str] | None = None,
) -> None:
    from langflow.services.authorization.audit import audit_decision, stage_audit_decision

    recorded = {"subscriptions": count, **(details or {})}
    if session is not None and stage_audit_decision(
        session=session,
        required=required,
        user_id=None,
        action=action,
        obj=f"trigger:{trigger_id}",
        result=result,
        details=recorded,
    ):
        return
    await audit_decision(
        user_id=None,
        action=action,
        obj=f"trigger:{trigger_id}",
        result=result,
        details=recorded,
    )
