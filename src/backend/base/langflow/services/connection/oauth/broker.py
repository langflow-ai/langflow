"""One-time consent and worker-local OAuth exchanges under database locks."""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from cryptography.fernet import InvalidToken
from lfx.integrations.capabilities import ScopeSet
from sqlalchemy import update
from sqlmodel import col

from langflow.services.auth import utils as auth_utils
from langflow.services.authorization import ConnectionAction, ensure_connection_permission
from langflow.services.authorization.guards import audit_guard_in_transaction
from langflow.services.connection.oauth import providers
from langflow.services.connection.oauth.adapter import provider_adapter
from langflow.services.connection.oauth.config import OAuthError, get_oauth_settings
from langflow.services.connection.oauth.locking import lock_connection
from langflow.services.database.models.connection import Connection, ConnectionSecret
from langflow.services.database.models.connection.oauth import ConnectionOAuth
from langflow.services.database.models.connection.schemas import ConnectionOwnershipMode, ConnectionStatusReason
from langflow.services.database.models.user.model import User
from langflow.services.deps import session_scope

if TYPE_CHECKING:
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession


def _read_verifier(encrypted: str) -> str:
    try:
        verifier = auth_utils.decrypt_api_key(encrypted)
    except InvalidToken:
        verifier = None
    if not verifier:
        msg = "OAuth verifier is unavailable. Start again."
        raise OAuthError(msg)
    return verifier


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _handoff_digest(value: str) -> str:
    # A handoff nonce must never work as a callback cookie before redemption.
    return digest("desktop-handoff:" + value)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _consented_scopes(provider: str, returned: list[str], consented: list[str]) -> list[str]:
    """Keep approved provider scope aliases without adding new authority."""
    return sorted(set(returned) - ScopeSet.missing(provider=provider, required=set(returned), granted=set(consented)))


def _ensure_consent_owner(row: Connection, user_id: UUID) -> None:
    if row.provider_key in {"servicenow", "salesforce"} and (
        row.ownership_mode != ConnectionOwnershipMode.USER.value or row.owner_id != user_id
    ):
        provider = "ServiceNow" if row.provider_key == "servicenow" else "Salesforce"
        msg = f"Only the owner may authorize a personal {provider} connection."
        raise OAuthError(msg)


async def start(
    session: AsyncSession, *, row: Connection, user_id: UUID, registration_id: str, scopes: list[str]
) -> tuple[str, str, str]:
    _ensure_consent_owner(row, user_id)
    registration = get_oauth_settings().registration(registration_id)
    if registration.provider != row.provider_key:
        msg = "OAuth registration does not match this connection's provider."
        raise OAuthError(msg)
    expected_identity = "bot" if registration.profile == "bot" else "user_delegated"
    if row.executing_identity.get("identity") != expected_identity:
        msg = "OAuth registration does not match this connection's identity type."
        raise OAuthError(msg)
    if not scopes or not set(scopes) <= set(registration.scopes):
        msg = "Requested scopes are outside the configured registration."
        raise OAuthError(msg)
    adapter = provider_adapter(registration.provider)
    if adapter and (missing := set(adapter.required_scopes) - set(scopes)):
        msg = f"Requested scopes must include {', '.join(sorted(missing))} for this connection."
        raise OAuthError(msg)
    if registration.provider == "google" and registration.allowed_tenants and not {"openid", "email"} <= set(scopes):
        msg = "Google tenant restrictions require openid and email scopes."
        raise OAuthError(msg)
    state, browser, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    binding = await session.get(ConnectionOAuth, row.id)
    if binding is None:
        binding = ConnectionOAuth(
            connection_id=row.id,
            user_id=user_id,
            registration_id=registration_id,
            config_digest=registration.fingerprint(),
            expires_at=datetime.now(timezone.utc),
        )
    binding.generation = uuid4()
    binding.user_id = user_id
    binding.registration_id = registration_id
    binding.config_digest = registration.fingerprint()
    binding.state_digest = digest(state)
    binding.browser_digest = _handoff_digest(browser) if registration.context == "desktop" else digest(browser)
    binding.encrypted_verifier = auth_utils.encrypt_api_key(verifier)
    binding.scopes = scopes
    binding.expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
    session.add(binding)
    await session.flush()
    if registration.context == "desktop":
        # Use the configured loopback origin, never a browser-supplied Host or
        # redirect target. Desktop opens this URL in its separate cookie store.
        url = (
            urlsplit(registration.redirect_uri)
            ._replace(
                path=f"/api/v1/connections/oauth/{registration.provider}/browser",
                query=urlencode({"state": state, "handoff": browser}),
            )
            .geturl()
        )
    else:
        url = providers.authorization_url(registration, state=state, verifier=verifier, scopes=scopes)
    return url, state, browser


async def bind_desktop_browser(*, provider: str, state: str, handoff: str) -> tuple[str, str, bool]:
    """Redeem a Desktop handoff once and bind consent to the system browser."""
    browser = secrets.token_urlsafe(32)
    async with session_scope() as session:
        # An atomic rotation both reserves the SQLite write transaction and
        # prevents a second worker or replay from obtaining a binding cookie.
        consumed = await session.execute(
            update(ConnectionOAuth)
            .where(
                col(ConnectionOAuth.state_digest) == digest(state),
                col(ConnectionOAuth.browser_digest) == _handoff_digest(handoff),
                col(ConnectionOAuth.expires_at) > datetime.now(timezone.utc),
            )
            .values(browser_digest=digest(browser))
            .returning(ConnectionOAuth)
        )
        binding = consumed.scalar_one_or_none()
        if binding is None:
            msg = "OAuth browser handoff is invalid, expired, or already used."
            raise OAuthError(msg)
        registration = get_oauth_settings().registration(binding.registration_id)
        if (
            registration.context != "desktop"
            or registration.provider != provider
            or registration.fingerprint() != binding.config_digest
        ):
            msg = "OAuth registration changed or is not configured for this handoff."
            raise OAuthError(msg)
        # The callback rechecks and locks this row before storing credentials.
        # Do not invert revoke's connection-then-binding lock order here.
        row = await session.get(Connection, binding.connection_id)
        user = await session.get(User, binding.user_id)
        if row is None or user is None or not user.is_active:
            msg = "OAuth initiating connection or user is no longer available."
            raise OAuthError(msg)
        _ensure_consent_owner(row, user.id)
        async with audit_guard_in_transaction(session):
            await ensure_connection_permission(
                user, ConnectionAction.WRITE, connection_id=row.id, connection_owner_id=row.owner_id
            )
        verifier = _read_verifier(binding.encrypted_verifier)
        url = providers.authorization_url(registration, state=state, verifier=verifier, scopes=binding.scopes)
    return url, browser, registration.redirect_uri.startswith("https:")


async def complete(*, provider: str, state: str, browser: str, code: str | None, denied: bool) -> None:
    # Commit consumption separately, including when the provider rejects an expired
    # code or PKCE verifier. No request failure can roll the state back into use.
    async with session_scope() as session:
        consumed = await session.execute(
            update(ConnectionOAuth)
            .where(
                col(ConnectionOAuth.state_digest) == digest(state),
                col(ConnectionOAuth.browser_digest) == digest(browser),
            )
            .values(state_digest=None, browser_digest=None)
            .returning(ConnectionOAuth)
        )
        binding = consumed.scalar_one_or_none()
        if binding is None:
            msg = "OAuth callback is invalid, expired, or already used."
            raise OAuthError(msg)
        values = binding.model_dump()
        binding.encrypted_verifier = None
        session.add(binding)
    reason = ConnectionStatusReason.OAUTH_FAILED
    try:
        if denied:
            reason = ConnectionStatusReason.OAUTH_DENIED
            msg = "OAuth authorization was denied. Start again."
            raise OAuthError(msg)
        if not code or _aware(values["expires_at"]) <= datetime.now(timezone.utc):
            reason = ConnectionStatusReason.OAUTH_EXPIRED
            msg = "OAuth authorization expired. Start again."
            raise OAuthError(msg)
        registration = get_oauth_settings().registration(values["registration_id"])
        if registration.provider != provider or registration.fingerprint() != values["config_digest"]:
            msg = "OAuth registration changed or is not configured for this provider."
            raise OAuthError(msg)
        async with session_scope() as session:
            row = await lock_connection(session, values["connection_id"])
            binding = await session.get(ConnectionOAuth, values["connection_id"])
            if row is None or binding is None or binding.generation != values["generation"]:
                msg = "OAuth authorization was superseded or revoked. Start again."
                raise OAuthError(msg)
            user = await session.get(User, values["user_id"])
            if user is None or not user.is_active:
                msg = "OAuth initiating user is no longer active."
                raise OAuthError(msg)
            _ensure_consent_owner(row, user.id)
            await ensure_connection_permission(
                user, ConnectionAction.WRITE, connection_id=row.id, connection_owner_id=row.owner_id
            )
            verifier = _read_verifier(values["encrypted_verifier"])
            payload, scopes, account = await providers.exchange(
                registration, code=code, verifier=verifier, previous_scopes=values["scopes"]
            )
            # Some providers return every scope configured on the OAuth app,
            # including permissions the owner declined in this consent flow.
            # Provider credentials cannot widen the connection's local authority.
            scopes = _consented_scopes(registration.provider, scopes, values["scopes"])
            payload["oauth"] = {
                "registration_id": binding.registration_id,
                "config_digest": binding.config_digest,
                "generation": str(binding.generation),
            }
            await store_tokens(session, row, payload, scopes)
            # A new consent may belong to a different account. Clear stale
            # metadata when this authorization does not provide identity.
            row.executing_identity = {**row.executing_identity, "account": account}
            binding.completed_registration_id = binding.registration_id
            session.add(binding)
            session.add(row)
    except OAuthError as exc:
        if exc.code == "oauth-refresh-token-missing":
            reason = ConnectionStatusReason.OAUTH_REFRESH_TOKEN_MISSING
        await _record_failed_authorization(values["connection_id"], values["generation"], reason)
        raise


async def _record_failed_authorization(connection_id: UUID, generation: UUID, reason: ConnectionStatusReason) -> None:
    """Report a consumed attempt without clobbering a newer one or old tokens."""
    async with session_scope() as session:
        row = await lock_connection(session, connection_id)
        binding = await session.get(ConnectionOAuth, connection_id)
        if row is None or binding is None or binding.generation != generation:
            return
        if await session.get(ConnectionSecret, connection_id) is None:
            row.status = "error"
        row.status_reason = reason.value
        now = datetime.now(timezone.utc)
        row.updated_at = max(now, _aware(row.updated_at) + timedelta(microseconds=1)) if row.updated_at else now
        session.add(row)


async def store_tokens(session: AsyncSession, row: Connection, payload: dict, scopes: list[str]) -> None:
    from langflow.services.connection.service import _encrypt_credential_payload

    secret = await session.get(ConnectionSecret, row.id)
    if secret is None:
        secret = ConnectionSecret(connection_id=row.id, encrypted_payload="")
    secret.encrypted_payload = _encrypt_credential_payload(json.dumps(payload))
    # Reauthorization and refresh replace credentials, preserving the owner's
    # separate allow_non_interactive setting, including a withdrawn opt-in.
    row.granted_scopes = scopes
    row.status = "ready"
    # Fresh tokens resolve whatever put the connection in error.
    row.status_reason = None
    row.health = "healthy"
    row.health_checked_at = datetime.now(timezone.utc)
    row.updated_at = row.health_checked_at
    secret.updated_at = row.health_checked_at
    session.add(secret)
    session.add(row)
    await session.flush()


async def refresh_if_needed(
    session: AsyncSession, row: Connection, payload: dict, *, rejected_token_digest: str | None = None
) -> dict:
    from langflow.services.connection.service import _parse_expiry

    oauth = payload.get("oauth")
    if not oauth:
        return payload
    binding = await session.get(ConnectionOAuth, row.id)
    # The binding generation identifies the latest consent attempt, which may
    # never complete. The caller reads the current saved credential under the
    # connection lock, so only a successful callback replaces that grant.
    # Revocation still removes both the binding and the stored credential.
    if binding is None:
        msg = "OAuth authorization was revoked. Reconnect."
        raise OAuthError(msg)
    registration = get_oauth_settings().registration(oauth["registration_id"])
    if registration.provider != row.provider_key or registration.fingerprint() != oauth["config_digest"]:
        msg = "OAuth registration changed. Reconnect the connection."
        raise OAuthError(msg)
    if str(binding.generation) == oauth.get("generation"):
        # Repair older grants that recorded the provider's app-wide scopes.
        # A matching generation proves these are the saved grant's consent
        # bounds; a pending reconnect has different bounds and must not alter it.
        consented = _consented_scopes(row.provider_key, row.granted_scopes, binding.scopes)
        if set(consented) != set(row.granted_scopes):
            row.granted_scopes = consented
            row.updated_at = datetime.now(timezone.utc)
            session.add(row)
    expiry = _parse_expiry(payload.get("expires_at"))
    rejected = rejected_token_digest is not None and secrets.compare_digest(
        rejected_token_digest, digest(payload["access_token"])
    )
    if not rejected and (expiry is None or expiry > datetime.now(timezone.utc) + timedelta(seconds=60)):
        return payload
    if not payload.get("refresh_token"):
        msg = "OAuth authorization expired. Reconnect the connection."
        raise OAuthError(msg)
    refreshed, scopes, _ = await providers.exchange(
        registration, refresh_token=payload["refresh_token"], previous_scopes=row.granted_scopes
    )
    # Refresh is not new consent. Preserve scope reductions and require a new
    # authorization flow before this connection can acquire more permissions.
    scopes = _consented_scopes(registration.provider, scopes, row.granted_scopes)
    refreshed["oauth"] = oauth
    await store_tokens(session, row, refreshed, scopes)
    return refreshed


async def revoke(
    session: AsyncSession, row: Connection
) -> Literal["revoked", "unsupported", "failed", "not_applicable"]:
    from langflow.services.connection.service import _decrypt_credential_payload

    binding = await session.get(ConnectionOAuth, row.id)
    if binding is not None:
        await session.delete(binding)
    secret = await session.get(ConnectionSecret, row.id)
    if secret is None:
        return "not_applicable"
    try:
        payload = _decrypt_credential_payload(secret.encrypted_payload)
        oauth = payload.get("oauth")
        if not oauth and row.provider_key == "slack":
            # Pasted Slack tokens have no registration binding. auth.revoke
            # needs only the token, including for Desktop bot connections.
            return "revoked" if await providers.revoke("slack", payload) else "unsupported"
        if not oauth:
            return "not_applicable"
        registration = get_oauth_settings().registration(oauth["registration_id"])
        if registration.fingerprint() != oauth["config_digest"]:
            return "failed"
        return "revoked" if await providers.revoke(registration.provider, payload) else "unsupported"
    except (OAuthError, ValueError, KeyError, TypeError, RuntimeError):
        # Local revocation must commit even if a provider is unavailable, a
        # registration was removed, or the old envelope cannot be decrypted.
        return "failed"
