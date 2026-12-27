"""Resolve canvas source connections and choose a supported delivery track."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from lfx.integrations.models import ConnectionRef
from sqlmodel import select

from langflow.services.connection.oauth.config import deployment_context, get_oauth_settings
from langflow.services.database.models.connection.model import Connection, ConnectionSecret
from langflow.services.database.models.connection.oauth import ConnectionOAuth
from langflow.services.database.models.connection.schemas import ConnectionOwnershipMode
from langflow.services.deps import get_settings_service
from langflow.services.triggers.constants import (
    MECHANISM_GRAPH_DELTA,
    MECHANISM_GRAPH_NOTIFICATIONS,
    MICROSOFT_SOURCE_KINDS,
)
from langflow.services.triggers.error_codes import CodedTriggerError, TriggerErrorCode
from langflow.services.triggers.ownership import UNUSABLE_CONNECTION_STATUSES
from langflow.services.triggers.providers.registry import get_kind, source_kinds
from langflow.services.triggers.source_errors import SourceConfigurationError

if TYPE_CHECKING:
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession


_SCOPES = {
    "microsoft.mail": {"Mail.Read"},
    "microsoft.calendar": {"Calendars.Read"},
    "microsoft.file": {"Files.Read"},
    "google.calendar": {"https://www.googleapis.com/auth/calendar.events.readonly"},
    "google.drive": {"https://www.googleapis.com/auth/drive.file"},
    "google.gmail": {"https://www.googleapis.com/auth/gmail.readonly"},
}
_SCOPE_ALTERNATIVES = {
    "Calendars.Read": {"Calendars.ReadWrite"},
    "https://www.googleapis.com/auth/calendar.events.readonly": {"https://www.googleapis.com/auth/calendar.events"},
}
_PUBSUB_TOPIC = re.compile(r"^projects/[A-Za-z0-9_.~+%-]+/topics/[A-Za-z0-9_.~+%-]+$")
_SERVICE_ACCOUNT = re.compile(r"^[A-Za-z0-9_.-]+@[A-Za-z0-9.-]+\.iam\.gserviceaccount\.com$")


def public_ingress_origin(redirect_uri: str) -> str | None:
    """Validate an advertised ingress origin without probing arbitrary hosts."""
    try:
        uri = urlsplit(redirect_uri)
        host = (uri.hostname or "").lower()
        if uri.scheme != "https" or not host or uri.username or uri.password:
            return None
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            pass  # DNS names are configured by the operator, not reachability-probed.
    except ValueError:
        return None
    else:
        return f"https://{uri.netloc}"


@dataclass(frozen=True)
class SourceArming:
    connection_id: UUID
    mechanism_id: str


def normalize_source_config(kind: str, raw: dict[str, Any]) -> dict[str, Any]:
    if kind not in source_kinds():
        msg = f"Unsupported source kind: {kind}"
        raise ValueError(msg)
    extension = get_kind(kind)
    if extension is not None:
        from langflow.services.triggers.providers.registry import get_provider

        provider = get_provider(kind.split(".", 1)[0])
        if provider is None:
            msg = "The trigger provider is not installed."
            raise ValueError(msg)
        allowed = {field: raw.get(field) for field in extension.config_fields}
        try:
            config = provider.normalize_config(kind, allowed)
        except ValueError:
            raise
        except Exception:  # noqa: BLE001 - one provider failure must stay inside its node's configuration boundary
            msg = "The trigger provider could not validate this source configuration."
            raise ValueError(msg) from None
        if not isinstance(config, dict) or set(config) - set(extension.config_fields):
            msg = "The trigger provider returned unsupported configuration fields."
            raise ValueError(msg)
        delivery = config.get("delivery_mode") or "auto"
        if delivery not in {"auto", "push", "poll"}:
            msg = "Delivery mode must be auto, push, or poll."
            raise ValueError(msg)
        return config
    config = {
        key: raw.get(key)
        for key in ("connection", "calendar_id", "site_id", "pubsub_topic", "pubsub_service_account")
        if raw.get(key)
    }
    delivery = raw.get("delivery_mode") or "auto"
    if delivery not in {"auto", "push", "poll"}:
        msg = "Delivery mode must be auto, push, or poll."
        raise ValueError(msg)
    if delivery != "auto":
        config["delivery_mode"] = delivery
    config["share_session"] = bool(raw.get("share_session"))
    return config


async def resolve_arming(session: AsyncSession, *, kind: str, owner_id: UUID, config: dict[str, Any]) -> SourceArming:
    handle = config.get("connection")
    if not isinstance(handle, str) or not handle:
        msg = "Choose a connection owned by the flow owner for this source."
        raise ValueError(msg)
    try:
        ref = ConnectionRef.parse(handle)
    except ValueError as exc:
        msg = "The source connection handle is invalid."
        raise ValueError(msg) from exc
    provider = kind.split(".", 1)[0]
    if ref.provider != provider:
        msg = f"Choose a {provider} connection for this source."
        raise ValueError(msg)
    row = (
        await session.exec(
            select(Connection).where(
                Connection.ownership_mode == ConnectionOwnershipMode.USER.value,
                Connection.owner_id == owner_id,
                Connection.provider_key == ref.provider,
                Connection.name == ref.name,
            )
        )
    ).first()
    if row is None:
        msg = "The flow owner does not own this connection. Shared and instance connections cannot back a source."
        raise ValueError(msg)
    context = deployment_context()
    extension = get_kind(kind)
    if extension is not None:
        from langflow.services.triggers.source_subscription import configured_ingress_origin

        available = (
            get_settings_service().settings.trigger_ingress_enabled
            and context != "desktop"
            and await configured_ingress_origin(session, row.id) is not None
        )
        delivery = config.get("delivery_mode") or "auto"
        if delivery == "push" and (not available or extension.push_mechanism is None):
            msg = "Push delivery requires a supported public HTTPS ingress on this deployment."
            raise ValueError(msg)
        mechanism = extension.push_mechanism if available and delivery != "poll" else None
        if mechanism is None:
            mechanism = extension.poll_mechanism or extension.listener_mechanism
        if context == "hosted" and mechanism != extension.push_mechanism:
            msg = extension.hosted_unsupported_message or (
                "This source has no supported delivery mechanism on this deployment."
            )
            raise ValueError(msg)
        if mechanism is None:
            msg = "This source has no supported delivery mechanism on this deployment."
            raise ValueError(msg)
        return SourceArming(connection_id=row.id, mechanism_id=mechanism)
    if kind == "google.gmail":
        if context == "hosted":
            msg = "Gmail triggers are unavailable on hosted Langflow pending restricted-scope verification."
            raise ValueError(msg)
        binding = await session.get(ConnectionOAuth, row.id)
        if binding is None:
            msg = "Gmail requires a customer-owned OAuth registration."
            raise ValueError(msg)
        registration = get_oauth_settings().registration(binding.registration_id)
        if registration.owner != "customer":
            msg = "Gmail triggers require a customer-owned OAuth registration."
            raise ValueError(msg)
        if not config.get("pubsub_topic"):
            msg = "Configure a customer Pub/Sub topic before enabling a Gmail trigger."
            raise ValueError(msg)
        if not config.get("pubsub_service_account"):
            msg = "Configure the authenticated Pub/Sub push service account for this Gmail trigger."
            raise ValueError(msg)
        if not _PUBSUB_TOPIC.fullmatch(str(config["pubsub_topic"])):
            msg = "Use a fully qualified customer Pub/Sub topic name."
            raise ValueError(msg)
        if not _SERVICE_ACCOUNT.fullmatch(str(config["pubsub_service_account"])):
            msg = "Use the customer service account email configured for authenticated Pub/Sub push."
            raise ValueError(msg)
    ingress = get_settings_service().settings.trigger_ingress_enabled and context != "desktop"
    if ingress:
        binding = await session.get(ConnectionOAuth, row.id)
        ingress = (
            binding is not None
            and public_ingress_origin(get_oauth_settings().registration(binding.registration_id).redirect_uri)
            is not None
        )
    delivery = config.get("delivery_mode", "auto")
    if delivery == "push" and not ingress:
        msg = "Push delivery requires a public HTTPS callback and enabled ingress."
        raise ValueError(msg)
    if delivery == "poll":
        if kind == "google.gmail" or context == "hosted":
            msg = "Polling is not supported for Gmail or hosted source triggers."
            raise ValueError(msg)
        ingress = False
    if kind in MICROSOFT_SOURCE_KINDS:
        mechanism = MECHANISM_GRAPH_NOTIFICATIONS if ingress else MECHANISM_GRAPH_DELTA
    elif kind == "google.calendar":
        mechanism = "google.calendar_push" if ingress else "google.calendar_sync_poll"
    elif kind == "google.drive":
        mechanism = "google.drive_push" if ingress else "google.drive_changes_poll"
    else:
        if not ingress:
            msg = "Gmail Pub/Sub push requires a public HTTPS ingress on this deployment."
            raise ValueError(msg)
        mechanism = "google.gmail_watch_pubsub_push"
    if context == "hosted" and not ingress:
        msg = "Hosted source triggers require provider ingress to be enabled."
        raise ValueError(msg)
    return SourceArming(connection_id=row.id, mechanism_id=mechanism)


async def require_stored_credential(session: AsyncSession, *, kind: str, arming: SourceArming) -> None:
    """Refuse to arm an installed provider's source on a connection that holds no credential.

    A connection created without credentials keeps the account and scopes its
    client sent. Storing a credential is what replaces them with the provider's
    answer: a manual token is checked before it is saved, and OAuth consent
    overwrites both. Provider admission trusts that account to reserve a
    receiver for the whole deployment, so this runs before it.

    Built-in Microsoft and Google sources reserve nothing by account, so their
    admission is unchanged. Reads the envelope's key only. Nothing is decrypted.
    """
    if get_kind(kind) is None:
        return
    stored = (
        await session.exec(
            select(ConnectionSecret.connection_id).where(ConnectionSecret.connection_id == arming.connection_id)
        )
    ).first()
    if stored is None:
        msg = "This source connection has no verified credential. Reconnect it before enabling the trigger."
        raise SourceConfigurationError(msg)


async def check_ready(
    session: AsyncSession, *, kind: str, arming: SourceArming, config: dict[str, Any] | None = None
) -> None:
    row = await session.get(Connection, arming.connection_id)
    if row is None or row.status in UNUSABLE_CONNECTION_STATUSES:
        msg = "This source connection was revoked or expired. Reconnect it before enabling the trigger."
        raise CodedTriggerError(TriggerErrorCode.CONNECTION_UNUSABLE, msg)
    if not row.allow_non_interactive:
        msg = "Turn on Allow background runs for this source connection."
        raise CodedTriggerError(TriggerErrorCode.BACKGROUND_RUNS_NOT_ALLOWED, msg)
    extension = get_kind(kind)
    if extension is not None:
        from lfx.integrations.capabilities import ScopeSet

        from langflow.services.connection.service import enforce_integration_policy_for_provider
        from langflow.services.triggers.providers.registry import capability_ids

        await enforce_integration_policy_for_provider(
            row.provider_key, user_id=row.owner_id, capability_ids=capability_ids(kind)
        )

        identity = (row.executing_identity or {}).get("identity")
        if identity != extension.identity:
            msg = "The source connection has the wrong executing identity."
            raise ValueError(msg)
        if arming.mechanism_id not in {
            extension.poll_mechanism,
            extension.push_mechanism,
            extension.listener_mechanism,
        }:
            msg = "The source delivery mechanism is unavailable."
            raise ValueError(msg)
        missing = ScopeSet.missing(
            provider=row.provider_key, required=extension.required_scopes, granted=row.granted_scopes or []
        )
        if missing:
            msg = f"The source connection is missing required scopes: {', '.join(sorted(missing))}."
            raise ValueError(msg)
        return
    needed = set(_SCOPES[kind])
    if kind == "microsoft.file" and (config or {}).get("site_id"):
        needed.update({"Files.Read.All", "Sites.Read.All"})
    granted = set(row.granted_scopes or [])
    if kind in MICROSOFT_SOURCE_KINDS:
        granted |= {scope.removeprefix("https://graph.microsoft.com/") for scope in granted}
    missing = {
        scope for scope in needed if scope not in granted and not (_SCOPE_ALTERNATIVES.get(scope, set()) & granted)
    }
    if missing:
        msg = f"The source connection is missing required scopes: {', '.join(sorted(missing))}."
        raise ValueError(msg)
