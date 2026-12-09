"""Claim the shared app/WABA callback, install it once, and clean up only that exact override.

Several WhatsApp triggers share one receiver (see ``receiver.py``). The first
trigger to enable claims it and installs Meta's override. Later triggers join
it without calling Meta again, apart from checking their own credential.
"""

from __future__ import annotations

import hmac
from dataclasses import replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from lfx.integrations.errors import ConnectionNotAuthorizedError, InvalidRequestError
from lfx.integrations.models import ConnectionAccount, ConnectionRef
from lfx_whatsapp._client import SERVER_CONFIGURATION_HINT, Settings, WhatsAppClient, settings
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from langflow.services.auth.utils import decrypt_api_key
from langflow.services.database.models.connection.model import Connection
from langflow.services.database.models.trigger.model import Trigger, TriggerCleanup, TriggerSubscription
from langflow.services.triggers.constants import FAMILY_TRIGGER_PUSH
from langflow.services.triggers.ingress.verifiers import state_digest
from langflow.services.triggers.providers.whatsapp.receiver import (
    LIVE_STATES,
    callback_url,
    enabled,
    for_server,
    hand_off,
    receiver,
    receiver_key,
    same_origin,
    token_digest,
    usable_connection,
)
from langflow.services.triggers.source_clients import source_lease
from langflow.services.triggers.source_errors import SourceConfigurationError
from langflow.services.triggers.source_subscription import source_ingress_url
from langflow.services.triggers.subscriptions import audit_subscription_creation

if TYPE_CHECKING:
    from uuid import UUID

    from lfx.integrations.models import CredentialLease, ResolvedCredential
    from sqlmodel.ext.asyncio.session import AsyncSession


MAX_CALLBACK = 200

CLEANUP_PENDING = "WhatsApp receiver cleanup is pending. Retry after it finishes."
OTHER_OWNER = "This app/WABA already has a receiver. One WhatsApp trigger may own it."
CHANGED_BINDING = "Disable the receiver and finish cleanup before changing its connection or phone."
CHANGED_ORIGIN = "Pause all WhatsApp triggers and let receiver cleanup finish before changing the ingress origin."
RESERVATION_CHANGED = "The WhatsApp receiver reservation changed. Disable it and finish cleanup."
SETUP_RUNNING = "Receiver setup is still running. Resume again shortly."


def _server_settings() -> Settings:
    """Read the server's WhatsApp settings, or refuse the enable when they are missing.

    ``settings()`` reports a missing setting as an integration error, which the
    enable routes do not treat as a refusal. Enabling on an unconfigured server
    is a refusal the owner can act on, like every other reason ``prepare`` gives.
    """
    try:
        return settings()
    except InvalidRequestError as exc:
        if exc.safe_message != SERVER_CONFIGURATION_HINT:
            raise
        raise SourceConfigurationError(SERVER_CONFIGURATION_HINT) from None


async def finish_pending_cleanup(trigger_id: UUID) -> None:
    """Retry this owner's pending receiver cleanup before admitting a new claim.

    Any of the owner's WhatsApp triggers, of any kind, may have retired the
    receiver last, and its address may name another member's public id. Only
    the origin and path must still be this deployment's ingress address.
    """
    from langflow.services.deps import session_scope
    from langflow.services.triggers.source_cleanup import run_cleanup_pass

    config = settings()
    identifiers = []
    async with session_scope() as session:
        trigger = await session.get(Trigger, trigger_id)
        connection = await session.get(Connection, trigger.connection_id) if trigger and trigger.connection_id else None
        if trigger is None or connection is None:
            return
        identity = connection.executing_identity or {}
        account = identity.get("account") or {}
        try:
            ref = ConnectionRef.parse((trigger.config or {}).get("connection"))
        except ValueError:
            return
        if (
            trigger.provider != "whatsapp"
            or connection.provider_key != "whatsapp"
            or connection.owner_id != trigger.user_id
            or connection.ownership_mode != "user"
            or connection.status != "ready"
            or not connection.allow_non_interactive
            or identity.get("identity") != "service"
            or not isinstance(account, dict)
            or account.get("id") != config.phone_id
            or account.get("tenant_id") != config.tenant
            or ref.provider != "whatsapp"
            or ref.name != connection.name
        ):
            return
        tasks = (
            await session.exec(
                select(TriggerCleanup)
                .where(
                    TriggerCleanup.provider == "whatsapp",
                    TriggerCleanup.user_id == trigger.user_id,
                    TriggerCleanup.provider_subscription_id == receiver_key(config),
                )
                .limit(25)
            )
        ).all()
        for task in tasks:
            original = await session.get(Trigger, task.trigger_id)
            state = task.provider_state or {}
            if (
                original is None
                or original.user_id != trigger.user_id
                or original.provider != "whatsapp"
                or original.state in LIVE_STATES
                or state.get("app_id") != config.app_id
                or state.get("waba_id") != config.waba_id
                or state.get("phone_id") != config.phone_id
                or not original.public_id
                or not same_origin(state.get("callback_url"), await source_ingress_url(session, original))
                or task.encrypted_credential is not None
            ):
                continue
            task.connection_id = connection.id
            task.available_at = datetime.now(timezone.utc)
            session.add(task)
            identifiers.append(task.id)
    if identifiers:
        await run_cleanup_pass(limit=len(identifiers), task_ids=identifiers)


async def _join(
    session: AsyncSession,
    row: TriggerSubscription,
    trigger: Trigger,
    connection: Connection,
    *,
    address: str,
    config: Settings,
) -> None:
    """Let ``trigger`` use a receiver that is already claimed.

    A trigger of another owner is refused. A receiver whose setup failed,
    because its holder is no longer enabled, is taken over here rather than when
    the override is installed. Meta checks the verify token against the
    committed row while it installs, so the new holder's token must be
    committed before that call.
    """
    state = row.provider_state or {}
    if state.get("phone_id") != config.phone_id:
        raise SourceConfigurationError(CHANGED_BINDING)
    if not same_origin(state.get("callback_url"), address):
        raise SourceConfigurationError(CHANGED_ORIGIN)
    if row.trigger_id == trigger.id:
        if row.connection_id != trigger.connection_id:
            raise SourceConfigurationError(CHANGED_BINDING)
        if row.state != "active":
            # Not installed yet, so this trigger's token is the one Meta checks.
            row.client_state_digest = token_digest(trigger)
            session.add(row)
        return
    holder = await session.get(Trigger, row.trigger_id)
    if holder is None or holder.user_id != trigger.user_id:
        raise SourceConfigurationError(OTHER_OWNER)
    if row.state != "active" and not enabled(holder) and usable_connection(connection, trigger, config):
        await hand_off(session, row, heir=trigger, holder=holder)
        row.client_state_digest = token_digest(trigger)
        session.add(row)
        await session.flush()


async def prepare(session: AsyncSession, trigger: Trigger) -> None:
    """Claim the app/WABA receiver, or join the one already claimed. Database only."""
    config = _server_settings()
    key = receiver_key(config)
    connection = await session.get(Connection, trigger.connection_id) if trigger.connection_id else None
    identity = connection.executing_identity if connection else {}
    account = identity.get("account")
    if (
        connection is None
        or connection.provider_key != "whatsapp"
        or identity.get("identity") != "service"
        or not isinstance(account, dict)
        or account.get("id") != config.phone_id
        or account.get("tenant_id") != config.tenant
    ):
        msg = "Reconnect WhatsApp to verify the configured app, WABA and phone."
        raise SourceConfigurationError(msg)
    address = await source_ingress_url(session, trigger)
    if len(address) > MAX_CALLBACK:
        msg = "WhatsApp callback URLs must contain at most 200 characters."
        raise SourceConfigurationError(msg)
    pending_statement = select(TriggerCleanup.id).where(
        TriggerCleanup.provider == "whatsapp", TriggerCleanup.provider_subscription_id == key
    )
    if (await session.exec(pending_statement)).first() is not None:
        raise SourceConfigurationError(CLEANUP_PENDING)
    row = (
        await session.exec(
            select(TriggerSubscription)
            .where(TriggerSubscription.provider == "whatsapp", TriggerSubscription.provider_subscription_id == key)
            .with_for_update()
        )
    ).first()
    siblings = select(TriggerSubscription.id).where(
        TriggerSubscription.trigger_id == trigger.id, TriggerSubscription.state != "expired"
    )
    if row is not None:
        siblings = siblings.where(TriggerSubscription.id != row.id)
    if (await session.exec(siblings)).first() is not None:
        msg = "Finish cleanup of the previous WhatsApp receiver before changing accounts."
        raise SourceConfigurationError(msg)
    if row is not None and row.state != "expired":
        await _join(session, row, trigger, connection, address=address, config=config)
        return
    try:
        async with session.begin_nested():
            if row is not None:
                await session.delete(row)
                await session.flush()
            row = TriggerSubscription(
                trigger_id=trigger.id,
                connection_id=trigger.connection_id,
                provider="whatsapp",
                provider_subscription_id=key,
                state="pending",
                client_state_digest=token_digest(trigger),
                provider_state={
                    "app_id": config.app_id,
                    "waba_id": config.waba_id,
                    "phone_id": config.phone_id,
                    "callback_url": address,
                },
            )
            session.add(row)
            await session.flush()
            if (await session.exec(pending_statement)).first() is not None:
                raise SourceConfigurationError(CLEANUP_PENDING)
    except IntegrityError:
        msg = "Another WhatsApp trigger is setting up this receiver. Resume again shortly."
        raise SourceConfigurationError(msg) from None
    await audit_subscription_creation(session, trigger_id=trigger.id)


async def current_override(client: WhatsAppClient, *, require_app: bool = True) -> str | None:
    result = await client.request("GET", f"{client.config.waba_id}/subscribed_apps")
    rows = result.get("data")
    paging = result.get("paging", {})
    if not isinstance(rows, list) or not isinstance(paging, dict) or paging.get("next"):
        msg = "WhatsApp returned incomplete app subscription information."
        raise SourceConfigurationError(msg)
    matches = [
        row
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("whatsapp_business_api_data"), dict)
        and row["whatsapp_business_api_data"].get("id") == client.config.app_id
    ]
    if not matches and not require_app:
        return None
    if len(matches) != 1:
        msg = "Subscribe this customer-owned app to the WABA before enabling the trigger."
        raise SourceConfigurationError(msg)
    address = matches[0].get("override_callback_uri")
    if address is not None and not isinstance(address, str):
        msg = "WhatsApp returned invalid callback information."
        raise SourceConfigurationError(msg)
    return address or None


async def _use_installed(session: AsyncSession, row: TriggerSubscription, trigger: Trigger, config: Settings) -> None:
    """Admit a member to a receiver another trigger installed.

    Nothing changes at Meta. The member's own credential is still checked,
    because the member must be able to act on what it receives and may later
    become the holder that resets the override.
    """
    holder = await session.get(Trigger, row.trigger_id)
    if holder is None or holder.user_id != trigger.user_id:
        raise SourceConfigurationError(OTHER_OWNER)
    if row.state != "active":
        raise SourceConfigurationError(SETUP_RUNNING)
    lease = await source_lease(session, trigger, family=FAMILY_TRIGGER_PUSH)
    async with WhatsAppClient(lease) as client:
        await client.verify_account()
    connection = await session.get(Connection, trigger.connection_id) if trigger.connection_id else None
    if not usable_connection(connection, trigger, config):
        msg = "Reconnect WhatsApp to verify the configured app, WABA and phone."
        raise SourceConfigurationError(msg)


async def provision(session: AsyncSession, trigger: Trigger) -> TriggerSubscription | None:
    """Install Meta's override for the holder, or admit a member without touching it.

    Returns the receiver row only to its holder. A member gets ``None``, so code
    that compensates a failed or raced activation never retires a receiver the
    other members still use.
    """
    config = settings()
    address = await source_ingress_url(session, trigger)
    row = await receiver(session, config, lock=False)
    if row is None or not for_server(row, config):
        raise SourceConfigurationError(RESERVATION_CHANGED)
    if not same_origin(callback_url(row), address):
        raise SourceConfigurationError(CHANGED_ORIGIN)
    if row.trigger_id != trigger.id:
        await _use_installed(session, row, trigger, config)
        return None
    row = await receiver(session, config, lock=True)
    stored = callback_url(row) if row is not None else None
    if (
        row is None
        or stored is None
        or row.trigger_id != trigger.id
        or row.connection_id != trigger.connection_id
        or not for_server(row, config)
        or not trigger.signing_secret_encrypted
    ):
        raise SourceConfigurationError(RESERVATION_CHANGED)
    if row.state == "active":
        return row
    secret = decrypt_api_key(trigger.signing_secret_encrypted)
    if row.client_state_digest and not hmac.compare_digest(state_digest(secret), row.client_state_digest):
        # Meta checks the token against the committed digest while it installs.
        raise SourceConfigurationError(RESERVATION_CHANGED)
    lease = await source_lease(session, trigger, family=FAMILY_TRIGGER_PUSH)
    async with WhatsAppClient(lease) as client:
        await client.verify_account()
        previous = await current_override(client)
        if previous not in {None, stored}:
            msg = "This app/WABA has another callback override. It was left unchanged."
            raise SourceConfigurationError(msg)
        result = await client.request(
            "POST", f"{config.waba_id}/subscribed_apps", body={"override_callback_uri": stored, "verify_token": secret}
        )
        if result.get("success") is not True:
            msg = "WhatsApp did not confirm the callback override."
            raise SourceConfigurationError(msg)
    row.state = "active"
    row.expires_at = None
    row.renew_after = None
    row.client_state_digest = row.client_state_digest or state_digest(secret)
    session.add(row)
    await session.flush()
    return row


class _RetainedCleanupLease:
    """Add sealed account metadata after the original lease resolves authority."""

    def __init__(self, lease: CredentialLease, account: ConnectionAccount) -> None:
        self._lease = lease
        self._account = account

    async def get_credential(self) -> ResolvedCredential:
        credential = await self._lease.get_credential()
        if credential.provider != "whatsapp":
            raise ConnectionNotAuthorizedError(provider="whatsapp")
        return replace(credential, identity="service", account=self._account)


async def revoke(task: TriggerCleanup, lease: CredentialLease) -> None:
    config = settings()
    state = task.provider_state or {}
    address = state.get("callback_url")
    if (
        task.provider_subscription_id != f"waba:{config.tenant}"
        or state.get("app_id") != config.app_id
        or state.get("waba_id") != config.waba_id
        or state.get("phone_id") != config.phone_id
        or not isinstance(address, str)
        or not address.startswith("https://")
    ):
        msg = "The original WhatsApp receiver cannot be verified for cleanup."
        raise SourceConfigurationError(msg)
    cleanup_lease = (
        _RetainedCleanupLease(
            lease, ConnectionAccount(id=state["phone_id"], tenant_id=f"{state['app_id']}:{state['waba_id']}")
        )
        if task.encrypted_credential is not None
        else lease
    )
    async with WhatsAppClient(cleanup_lease) as client:
        await client.verify_account()
        if await current_override(client, require_app=False) != address:
            return
        result = await client.request("POST", f"{config.waba_id}/subscribed_apps", body={})
        if result.get("success") is not True:
            msg = "WhatsApp did not confirm callback cleanup."
            raise SourceConfigurationError(msg)
