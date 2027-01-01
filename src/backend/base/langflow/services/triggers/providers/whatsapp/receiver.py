"""One WhatsApp callback receiver, shared by every eligible WhatsApp trigger.

Meta accepts one callback override per app and WABA. Langflow keeps one
``trigger_subscription`` row for it, keyed ``waba:{app_id}:{waba_id}``:

* ``trigger_id`` is the holder: the trigger whose connection installed the
  override and later resets it. The holder is a member like any other.
* ``provider_state["callback_url"]`` is the receiver's address. It does not
  change while the row is live, even when another member becomes the holder.
* ``client_state_digest`` is the digest of the verify token Meta was given, so
  a new holder does not break Meta's verification request. Rows written before
  receivers were shared have none. The holder's signing secret stands in for
  them until a handoff copies its digest onto the row.

Members are not stored. Each delivery, join, and leave reads them: the enabled
WhatsApp triggers on the webhook mechanism that share the holder's owner and
whose own connection is still usable for this server's app, WABA, and phone.
Saving a flow creates a ``pending`` trigger, so ``pending`` alone does not
make a member (see :func:`enabled`).

This module holds the two hooks the core calls for a shared receiver:
:func:`shared_ingress` for every delivery, and :func:`release` before a leaving
trigger's subscription is retired.
"""

from __future__ import annotations

import hmac
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from lfx.integrations.errors import InvalidRequestError
from lfx_whatsapp._client import Settings, settings
from sqlmodel import col, select

from langflow.services.auth.utils import decrypt_api_key
from langflow.services.database.models.connection.model import Connection
from langflow.services.database.models.trigger.model import Trigger, TriggerSubscription
from langflow.services.triggers.ingress.shared import SharedDelivery, SharedRoute
from langflow.services.triggers.ingress.verifiers import (
    REASON_MISSING_SECRET,
    REASON_TRIGGER_NOT_ACCEPTING,
    IngressRejected,
    state_digest,
)
from langflow.services.triggers.providers.whatsapp.events import parse_batch, read_challenge, route, verify_challenge
from langflow.services.triggers.subscriptions import audit_subscription_handoff, retire_subscription

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.services.triggers.ingress.verifiers import IngressRequest

#: Trigger states a member can be in. :func:`enabled` decides membership.
LIVE_STATES = frozenset({"active", "pending"})
MECHANISM = "whatsapp.webhook"


def enabled(trigger: Trigger) -> bool:
    """Whether the owner enabled ``trigger``, so it may receive and hold the receiver.

    An ``active`` trigger is enabled. A ``pending`` one is only while an enable
    is in progress: enabling mints its signing secret before it commits
    ``pending``, and a failed step records ``last_error``. Saving a flow also
    creates a ``pending`` trigger, with no secret, and a save never arms one.
    """
    if trigger.state == "active":
        return True
    return trigger.state == "pending" and bool(trigger.signing_secret_encrypted) and not trigger.last_error


def receiver_key(config: Settings) -> str:
    return f"waba:{config.tenant}"


def callback_url(row: TriggerSubscription) -> str | None:
    value = (row.provider_state or {}).get("callback_url")
    return value if isinstance(value, str) else None


def same_origin(stored: object, address: str) -> bool:
    """Whether a stored receiver address and this trigger's address share an origin and path.

    Only the last path segment, the public id, may differ. A receiver claimed
    under a previous ingress origin no longer reaches this deployment.
    """
    return isinstance(stored, str) and stored.rsplit("/", 1)[0] == address.rsplit("/", 1)[0]


def for_server(row: TriggerSubscription, config: Settings) -> bool:
    """Whether the receiver row was claimed for this server's app, WABA, and phone."""
    state = row.provider_state or {}
    return (
        row.provider_subscription_id == receiver_key(config)
        and state.get("app_id") == config.app_id
        and state.get("waba_id") == config.waba_id
        and state.get("phone_id") == config.phone_id
    )


def addressed(row: TriggerSubscription, public_id: str) -> bool:
    """Whether ``public_id`` is the last segment of the receiver's address, in constant time."""
    address = callback_url(row)
    if address is None:
        return False
    stored = address.rsplit("/", 1)[-1]
    return hmac.compare_digest(stored.encode("utf-8", "surrogatepass"), public_id.encode("utf-8", "surrogatepass"))


def usable_connection(connection: Connection | None, trigger: Trigger, config: Settings) -> bool:
    """Whether ``connection`` lets ``trigger`` receive for this server's app, WABA, and phone."""
    if connection is None:
        return False
    identity = connection.executing_identity or {}
    account = identity.get("account")
    return (
        connection.id == trigger.connection_id
        and connection.provider_key == "whatsapp"
        and connection.status == "ready"
        and bool(connection.allow_non_interactive)
        and connection.owner_id == trigger.user_id
        and connection.ownership_mode == "user"
        and identity.get("identity") == "service"
        and isinstance(account, dict)
        and account.get("id") == config.phone_id
        and account.get("tenant_id") == config.tenant
    )


def token_digest(trigger: Trigger | None) -> str | None:
    """The digest of the verify token ``trigger`` gives Meta: its signing secret."""
    if trigger is None or not trigger.signing_secret_encrypted:
        return None
    return state_digest(decrypt_api_key(trigger.signing_secret_encrypted))


async def receiver(session: AsyncSession, config: Settings, *, lock: bool) -> TriggerSubscription | None:
    """The live receiver row for this server's app and WABA.

    Read without a lock on the ingress path: Meta verifies the callback while
    provisioning still holds the row, and that request must not wait for it.
    """
    statement = select(TriggerSubscription).where(
        TriggerSubscription.provider == "whatsapp",
        TriggerSubscription.provider_subscription_id == receiver_key(config),
        TriggerSubscription.state != "expired",
    )
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return (await session.exec(statement)).first()


async def members(
    session: AsyncSession,
    config: Settings,
    *,
    user_id: UUID,
    exclude: UUID | None = None,
    refresh: bool = False,
) -> list[Trigger]:
    """Enabled member triggers of one owner, oldest first.

    ``refresh`` rereads rows already loaded in the session. A leave reads them
    after it locks the receiver, so it sees a concurrent pause that committed
    while it waited.
    """
    statement = (
        select(Trigger, Connection)
        .join(Connection, col(Connection.id) == col(Trigger.connection_id))
        .where(
            Trigger.provider == "whatsapp",
            Trigger.user_id == user_id,
            col(Trigger.state).in_(sorted(LIVE_STATES)),
        )
        .order_by(col(Trigger.created_at), col(Trigger.id))
    )
    if refresh:
        statement = statement.execution_options(populate_existing=True)
    rows = (await session.exec(statement)).all()
    return [
        trigger
        for trigger, connection in rows
        if trigger.id != exclude
        and enabled(trigger)
        and (trigger.config or {}).get("mechanism_id") == MECHANISM
        and usable_connection(connection, trigger, config)
    ]


async def verify_token_digest(session: AsyncSession, row: TriggerSubscription) -> str | None:
    """The digest Meta's verify token must match: stored on the row, or the holder's for older rows."""
    if row.client_state_digest:
        return row.client_state_digest
    return token_digest(await session.get(Trigger, row.trigger_id))


def _routes_for(config: Settings, holder_id: UUID, batch: Sequence[Any]):
    async def routes(session: AsyncSession) -> list[SharedRoute]:
        holder = await session.get(Trigger, holder_id)
        if holder is None:
            return []
        result: list[SharedRoute] = []
        for member in await members(session, config, user_id=holder.user_id):
            expected = dict(member.config or {})
            picked = (route(member.kind, expected, item) for item in batch)
            items = tuple(item for item in picked if item is not None)
            if items:
                result.append(
                    SharedRoute(
                        trigger_id=member.id,
                        items=items,
                        expected_config=expected,
                        expected_connection_id=member.connection_id,
                    )
                )
        return result

    return routes


async def shared_ingress(session: AsyncSession, request: IngressRequest, public_id: str) -> SharedDelivery | None:
    """Verify one delivery to the receiver and list the members it reaches.

    An event is verified with the server's app secret and parsed before any
    database read. Meta's verification GET carries no signature: its shape is
    checked first, and its token is then compared with the digest stored on
    the receiver row. Either way, a public id that is not the receiver's
    address answers like an unknown address.
    """
    try:
        config = settings()
    except InvalidRequestError:
        raise IngressRejected(REASON_MISSING_SECRET) from None
    if request.method == "GET":
        read_challenge(request)
        row = await receiver(session, config, lock=False)
        if row is None or not for_server(row, config) or not addressed(row, public_id):
            return None
        holder = await session.get(Trigger, row.trigger_id)
        if holder is None or not await members(session, config, user_id=holder.user_id):
            # Nothing could act on what the receiver accepts, as when every
            # member's connection was revoked, so it does not verify either.
            raise IngressRejected(REASON_TRIGGER_NOT_ACCEPTING)
        challenge = verify_challenge(request, await verify_token_digest(session, row))
        return SharedDelivery(receiver=row.provider_subscription_id, handshake=challenge)
    batch = parse_batch(request, app_secret=config.app_secret, waba_id=config.waba_id, phone_id=config.phone_id)
    row = await receiver(session, config, lock=False)
    if row is None or not for_server(row, config) or not addressed(row, public_id):
        return None
    return SharedDelivery(
        receiver=row.provider_subscription_id,
        routes=_routes_for(config, row.trigger_id, batch),
        response_body="",
        response_media_type="text/plain",
        response_status=200,
    )


async def hand_off(session: AsyncSession, row: TriggerSubscription, *, heir: Trigger, holder: Trigger | None) -> None:
    """Make ``heir`` the receiver's holder. Meta's override and verify token stay as installed."""
    if not row.client_state_digest:
        # Rows from before receivers were shared verify Meta with the holder's
        # secret. Keep that token valid once the holder changes.
        row.client_state_digest = token_digest(holder)
    previous = row.trigger_id
    row.trigger_id = heir.id
    row.connection_id = heir.connection_id
    row.updated_at = datetime.now(timezone.utc)
    session.add(row)
    await session.flush()
    await audit_subscription_handoff(session, trigger_id=heir.id, previous_trigger_id=previous)


async def _rebind_cleanup(
    session: AsyncSession, row: TriggerSubscription, *, holder: Trigger | None, leaving: Trigger, config: Settings
) -> None:
    """Clean up with the leaving member's connection when the holder's can no longer be used."""
    if holder is not None and usable_connection(
        await session.get(Connection, row.connection_id) if row.connection_id else None, holder, config
    ):
        return
    if leaving.connection_id is None or leaving.connection_id == row.connection_id:
        return
    if usable_connection(await session.get(Connection, leaving.connection_id), leaving, config):
        row.connection_id = leaving.connection_id
        session.add(row)


async def release(session: AsyncSession, subscription: TriggerSubscription | None, trigger: Trigger) -> bool:
    """Keep the receiver for the other members when ``trigger`` leaves.

    The receiver row is locked first, then the members are read again, so two
    concurrent leaves never hand the receiver to each other.

    * The holder leaving hands the receiver to the oldest other member.
    * A member leaving changes nothing while an enabled holder remains. When
      the holder is no longer enabled, the receiver goes to another member.
    * When no member remains, the receiver is retired: its remote override is
      reset or queued for cleanup. A holder's own row is retired by the core,
      after this returns ``False``.

    Returns ``True`` only when ``subscription`` stays live under another holder.
    """
    if trigger.provider != "whatsapp":
        return False
    try:
        config = settings()
    except InvalidRequestError:
        # Without server settings, membership cannot be read. Retire as before.
        return False
    if subscription is not None:
        row = await session.get(TriggerSubscription, subscription.id, with_for_update=True, populate_existing=True)
    else:
        row = await receiver(session, config, lock=True)
    if row is None or row.provider != "whatsapp" or row.state == "expired" or not for_server(row, config):
        return False
    holder = await session.get(Trigger, row.trigger_id, populate_existing=True)
    if holder is not None and holder.user_id != trigger.user_id:
        # Another owner's receiver. This trigger was never one of its members.
        return False
    if row.trigger_id != trigger.id and holder is not None and enabled(holder):
        # Another enabled member holds the receiver, so this leave changes nothing.
        return subscription is not None
    heirs = await members(session, config, user_id=trigger.user_id, exclude=trigger.id, refresh=True)
    if not heirs:
        if subscription is None:
            # The holder left earlier or failed, and this was the last member.
            await _rebind_cleanup(session, row, holder=holder, leaving=trigger, config=config)
            await retire_subscription(session, row, trigger=None)
            await session.flush()
        return False
    await hand_off(session, row, heir=heirs[0], holder=holder)
    return True


async def receiver_url(session: AsyncSession, trigger: Trigger) -> str | None:
    """The address Meta posts to for ``trigger``, when its owner's receiver is live."""
    try:
        config = settings()
    except InvalidRequestError:
        return None
    row = await receiver(session, config, lock=False)
    if row is None or not for_server(row, config):
        return None
    holder = await session.get(Trigger, row.trigger_id)
    if holder is None or holder.user_id != trigger.user_id:
        return None
    return callback_url(row)
