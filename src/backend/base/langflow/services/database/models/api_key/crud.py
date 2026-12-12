import binascii
import datetime
import hashlib
import os
import secrets
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import UUID

from cryptography.fernet import InvalidToken
from lfx.log.logger import logger
from sqlalchemy import case, update
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from langflow.services.auth import utils as auth_utils
from langflow.services.database.models.api_key.model import ApiKey, ApiKeyCreate, ApiKeyRead, UnmaskedApiKeyRead
from langflow.services.database.models.api_key.permissions import validate_permission_policy
from langflow.services.database.models.api_key.policy import check_api_key_issuance, ensure_api_key_management_allowed
from langflow.services.database.models.user.model import User
from langflow.services.deps import get_authorization_service, get_settings_service, session_scope
from langflow.services.flow_multiplayer import admission_checkout, bench
from langflow.services.maintenance.state import maintenance_enabled

if TYPE_CHECKING:
    from sqlmodel.sql.expression import SelectOfScalar


@dataclass(frozen=True)
class ApiKeyAuthResult:
    """Authenticated API-key metadata."""

    user: User
    api_key_source: str
    api_key_id: UUID | None = None
    api_key_fingerprint: str | None = field(default=None, repr=False)
    api_key_restricted: bool = False
    api_key_permissions: dict[str, Any] | None = None


SessionScopeFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


def hash_api_key(api_key: str) -> str:
    """One-way SHA-256 hash of a plaintext API key for indexed lookup."""
    return hashlib.sha256(api_key.encode()).hexdigest()


def _api_keys_match(provided: str, expected: str) -> bool:
    """Compare API keys without content-dependent short-circuiting."""
    return secrets.compare_digest(provided.encode(), expected.encode())


def _is_expired(expires_at: datetime.datetime | None) -> bool:
    if expires_at is None:
        return False
    # Rows written before the expires_at column became tz-aware come back naive.
    # All historical writes used datetime.now(timezone.utc), so interpret naive as UTC.
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=datetime.timezone.utc)
    return datetime.datetime.now(datetime.timezone.utc) > expires_at


async def get_api_keys(session: AsyncSession, user_id: UUID) -> list[ApiKeyRead]:
    """Get all API keys for a user with decrypted values."""
    ensure_api_key_management_allowed()
    query: SelectOfScalar = select(ApiKey).where(ApiKey.user_id == user_id)
    api_key_objects = (await session.exec(query)).all()

    api_keys = []
    for api_key_obj in api_key_objects:
        data = api_key_obj.model_dump()

        api_key = data.get("api_key")
        if api_key:
            try:
                actual_key = auth_utils.decrypt_api_key(api_key)
            except (ValueError, TypeError, InvalidToken, UnicodeDecodeError, AttributeError, binascii.Error):
                actual_key = api_key
            # decrypt_api_key returns "" on failure; fall back to stored value
            if not actual_key:
                actual_key = api_key
        else:
            actual_key = api_key

        data["api_key"] = actual_key
        api_keys.append(ApiKeyRead.model_validate(data))

    return api_keys


async def create_api_key(session: AsyncSession, api_key_create: ApiKeyCreate, user_id: UUID) -> UnmaskedApiKeyRead:
    """Create a new API key, storing an encrypted value and a SHA-256 hash for fast lookup."""
    ensure_api_key_management_allowed()
    settings_service = get_settings_service()
    auth_settings = settings_service.auth_settings
    if (
        auth_settings.EXTERNAL_AUTH_ACCESS_CEILING_ENABLED
        and auth_settings.EXTERNAL_AUTH_DISABLE_API_KEYS_FOR_EXTERNAL_USERS
    ):
        from langflow.services.authorization.access_ceiling import get_current_external_access_context

        if get_current_external_access_context() is not None:
            msg = "API key creation is disabled for externally authenticated users"
            raise PermissionError(msg)

    # Every route that mints a key reaches this function, including the MCP
    # ones that mint implicitly, so a deployment's sign-in policy is asked here
    # rather than route by route.
    await check_api_key_issuance(session, user_id)
    permissions = validate_permission_policy(api_key_create.permissions)
    if permissions is not None:
        await validate_api_key_permissions(session, user_id=user_id, permissions=permissions)

    # Generate a random API key with 32 bytes of randomness
    generated_api_key = f"sk-{secrets.token_urlsafe(32)}"

    stored_api_key = auth_utils.encrypt_api_key(generated_api_key)

    api_key = ApiKey(
        api_key=stored_api_key,
        api_key_hash=hash_api_key(generated_api_key),
        name=api_key_create.name,
        user_id=user_id,
        created_at=api_key_create.created_at or datetime.datetime.now(datetime.timezone.utc),
        expires_at=api_key_create.expires_at,
        permissions=permissions,
    )

    session.add(api_key)
    await session.flush()
    await session.refresh(api_key)
    unmasked = UnmaskedApiKeyRead.model_validate(api_key, from_attributes=True)
    unmasked.api_key = generated_api_key
    return unmasked


async def delete_api_key(session: AsyncSession, api_key_id: UUID, user_id: UUID) -> None:
    """Delete an API key, raising ValueError if not found or not owned by user_id."""
    ensure_api_key_management_allowed()
    api_key = await session.get(ApiKey, api_key_id)
    if api_key is None:
        msg = "API Key not found"
        raise ValueError(msg)
    if api_key.user_id != user_id:
        msg = "API Key not found"
        raise ValueError(msg)
    await session.delete(api_key)


async def validate_api_key_permissions(session: AsyncSession, *, user_id: UUID, permissions: dict[str, Any]) -> None:
    """Ask an enabled supporting plugin to validate references and owner visibility."""
    auth_settings = get_settings_service().auth_settings
    if not auth_settings.AUTHZ_ENABLED:
        msg = "Scoped API keys require enabled authorization"
        raise PermissionError(msg)
    if not auth_settings.API_KEY_SCOPES_ENABLED:
        msg = "Scoped API key issuance is disabled"
        raise PermissionError(msg)
    authorization = get_authorization_service()
    if not await authorization.supports_api_key_scopes():
        msg = "Scoped API keys require a supporting authorization service"
        raise PermissionError(msg)
    await authorization.validate_api_key_permissions(session=session, user_id=user_id, permissions=permissions)


async def update_api_key_permissions(
    session: AsyncSession, *, api_key_id: UUID, user_id: UUID, permissions: dict[str, Any] | None
) -> ApiKeyRead:
    """Replace an owned key's ceiling without disclosing or rotating its secret."""
    ensure_api_key_management_allowed()
    query = select(ApiKey).where(ApiKey.id == api_key_id, ApiKey.user_id == user_id).with_for_update()
    api_key = (await session.exec(query)).first()
    if api_key is None:
        msg = "API Key not found"
        raise ValueError(msg)
    permissions = validate_permission_policy(permissions)
    if permissions is not None:
        await validate_api_key_permissions(session, user_id=user_id, permissions=permissions)
    api_key.permissions = permissions
    session.add(api_key)
    await session.flush()
    data = api_key.model_dump()
    data["api_key"] = "********"
    return ApiKeyRead.model_validate(data)


async def _scoped_key_can_authenticate(api_key: ApiKey, settings_service) -> bool:
    if api_key.permissions is None:
        return True
    try:
        validate_permission_policy(api_key.permissions)
        if not settings_service.auth_settings.AUTHZ_ENABLED:
            return False
        return bool(await get_authorization_service().supports_api_key_scopes())
    except Exception:  # noqa: BLE001 - malformed policies and failed capability probes deny
        logger.warning("Scoped API key authentication refused because scope enforcement is unavailable")
        return False


async def _audit_scoped_authentication_refusal(session: AsyncSession, api_key: ApiKey) -> None:
    from lfx.services.authorization import AuthorizationPrincipal

    from langflow.services.authorization.audit import audit_decision, stage_audit_decision

    event: dict[str, Any] = {
        "user_id": api_key.user_id,
        "principal": AuthorizationPrincipal(actor_type="api_key", actor_id=api_key.id, user_id=api_key.user_id),
        "action": "api_key:authenticate",
        "obj": f"api_key:{api_key.id}",
        "result": "deny",
        "details": {"event": "authorization_decision", "reason": "api_key_scope_enforcement_unavailable"},
    }
    # Durable audit shares this owned authentication transaction, so a small
    # connection pool never waits on an audit writer needing its own connection.
    if not stage_audit_decision(session=session, **event):
        await audit_decision(**event)


def _api_key_auth_result(user: User, api_key: ApiKey, *, fingerprint: str) -> ApiKeyAuthResult:
    return ApiKeyAuthResult(
        user=user,
        api_key_source="db",  # pragma: allowlist secret
        api_key_id=api_key.id,
        api_key_fingerprint=fingerprint,
        api_key_restricted=api_key.permissions is not None,
        api_key_permissions=api_key.permissions,
    )


async def check_key(api_key: str) -> User | None:
    """Check if the API key is valid.

    Validates API keys based on the LANGFLOW_API_KEY_SOURCE setting:
    - 'db': Validates against database-stored API keys (default)
    - 'env': Validates against the LANGFLOW_API_KEY environment variable,
             falls back to database if env validation fails
    """
    result = await authenticate_api_key(api_key)
    return result.user if result is not None else None


async def authenticate_api_key(api_key: str) -> ApiKeyAuthResult | None:
    """Validate an API key in an owned transaction and return non-secret metadata."""
    scope = admission_checkout.session if admission_checkout.active() else session_scope
    bench.put("admission_db_phase", "api_key")
    with bench.timed("api_key_auth_ms"):
        try:
            return await _authenticate_api_key_in_owned_scope(api_key, scope)
        except admission_checkout.SeparateAuthenticationRequiredError:
            await admission_checkout.use_separate_transactions()
            return await _authenticate_api_key_in_owned_scope(api_key, scope)


async def _authenticate_api_key_in_owned_scope(
    api_key: str,
    scope_factory: SessionScopeFactory,
) -> ApiKeyAuthResult | None:
    """Authenticate and durably persist bookkeeping in a top-level transaction."""
    settings_service = get_settings_service()
    async with scope_factory() as auth_session:
        result = await _authenticate_api_key_with_session(auth_session, api_key, settings_service)
        if result is not None and result.user in auth_session:
            # Keep scalar user fields available after the owned scope commits and
            # closes, independent of the session maker's expire_on_commit value.
            auth_session.expunge(result.user)
        return result


async def _authenticate_api_key_with_session(
    session: AsyncSession,
    api_key: str,
    settings_service,
) -> ApiKeyAuthResult | None:
    """Transaction-local API-key authentication implementation."""
    api_key_source = settings_service.auth_settings.API_KEY_SOURCE

    if api_key_source == "env":
        user = await _check_key_from_env(session, api_key, settings_service)
        if user is not None:
            return ApiKeyAuthResult(user=user, api_key_source="env")
        # Fallback to database if env validation fails
    return await _check_key_from_db_with_context(session, api_key, settings_service)


async def _external_access_ceiling_blocks_user(session: AsyncSession, user: User, settings_service) -> bool:
    """Return True when API-key auth must be denied for an externally-managed user.

    Single chokepoint for the EXTERNAL_AUTH access ceiling: every DB-path API-key
    authentication flows through ``_check_key_from_db_with_context``, so enforcing
    here covers ``_api_key_security_impl`` (/run, v2 workflow, openai_responses),
    ``ws_api_key_security``, ``get_webhook_user``, ``get_current_user_mcp`` and the
    auth service. When the feature is OFF (ceiling disabled OR disable-keys
    disabled) this is a no-op.
    """
    auth_settings = settings_service.auth_settings
    if (
        not auth_settings.EXTERNAL_AUTH_ACCESS_CEILING_ENABLED
        or not auth_settings.EXTERNAL_AUTH_DISABLE_API_KEYS_FOR_EXTERNAL_USERS
    ):
        return False

    from langflow.services.database.models.auth import SSOUserProfile

    profile_stmt = select(SSOUserProfile).where(
        SSOUserProfile.user_id == user.id,
        SSOUserProfile.sso_provider == auth_settings.EXTERNAL_AUTH_PROVIDER,
    )
    return (await session.exec(profile_stmt)).first() is not None


async def _check_key_from_db(session: AsyncSession, api_key: str, settings_service) -> User | None:
    """Validate API key against the database and return only the user."""
    result = await _check_key_from_db_with_context(session, api_key, settings_service)
    return result.user if result is not None else None


async def _record_api_key_authentication(
    session: AsyncSession,
    api_key: ApiKey,
    *,
    track_usage: bool,
    backfill_hash: str | None = None,
) -> None:
    """Persist successful-authentication bookkeeping with one UPDATE in the caller's transaction.

    ``total_uses`` is incremented against the stored value, so overlapping
    authentications that read the same row cannot overwrite each other's uses.
    ``last_used_at`` only moves forward, even when requests reach the UPDATE out
    of order. A legacy key's hash backfill shares the same statement.
    """
    values: dict[str, Any] = {}
    if backfill_hash is not None:
        values["api_key_hash"] = backfill_hash
    if track_usage:
        now = datetime.datetime.now(datetime.timezone.utc)
        last_used_at = col(ApiKey.last_used_at)
        values["total_uses"] = col(ApiKey.total_uses) + 1
        values["last_used_at"] = case(
            (last_used_at.is_(None), now),
            (last_used_at < now, now),
            else_=last_used_at,
        )
    if not values:
        return
    await session.execute(
        update(ApiKey).where(col(ApiKey.id) == api_key.id).values(**values).execution_options(synchronize_session=False)
    )
    # The loaded instance may predate other transactions' increments; reload these on next access.
    session.expire(api_key, list(values))


async def _check_key_from_db_with_context(
    session: AsyncSession,
    api_key: str,
    settings_service,
) -> ApiKeyAuthResult | None:
    """Validate API key against the database.

    Uses hash-based O(1) lookup first. Falls back to decrypt-and-compare
    for legacy keys that don't have a hash yet, and backfills the hash on match.
    """
    if not api_key:
        return None

    incoming_hash = hash_api_key(api_key)

    # Fast path: O(1) indexed lookup by hash
    prefetched = admission_checkout.prefetched_auth(session, incoming_hash)
    if prefetched is None:
        query = select(ApiKey).where(ApiKey.api_key_hash == incoming_hash, ApiKey.is_active.is_(True))
        with bench.timed("api_key_select_ms"):
            matches = (await session.exec(query)).all()
    else:
        matches = [prefetched[0]]

    if len(matches) == 1:
        api_key_obj = matches[0]
        if _is_expired(api_key_obj.expires_at):
            return None
        if api_key_obj.permissions is not None and admission_checkout.single_transaction_active():
            raise admission_checkout.SeparateAuthenticationRequiredError
        if not await _scoped_key_can_authenticate(api_key_obj, settings_service):
            await _audit_scoped_authentication_refusal(session, api_key_obj)
            return None
        # Resolve + authorize the user BEFORE the usage counters, so a denied authentication
        # (missing user, blocked external user) does not bump total_uses / last_used_at.
        if prefetched is None:
            with bench.timed("api_key_user_select_ms"):
                user = await session.get(User, api_key_obj.user_id)
        else:
            user = prefetched[1]
        if user is None or not user.is_active:
            return None
        if await _external_access_ceiling_blocks_user(session, user, settings_service):
            logger.info("API key rejected for externally managed user while external access ceiling is enabled")
            return None
        if settings_service.settings.disable_track_apikey_usage is not True and not await maintenance_enabled(session):
            await _record_api_key_authentication(session, api_key_obj, track_usage=True)
        return _api_key_auth_result(user, api_key_obj, fingerprint=incoming_hash)

    if len(matches) > 1:
        key_ids = [str(m.id) for m in matches]
        logger.error(
            "Data integrity violation: %d API keys share hash %s (key IDs: %s). Refusing to authenticate.",
            len(matches),
            incoming_hash[:12] + "...",
            ", ".join(key_ids),
        )
        return None

    # Slow path: legacy keys without hash (plaintext from 1.6.x or encrypted without hash)
    if admission_checkout.single_transaction_active():
        raise admission_checkout.SeparateAuthenticationRequiredError
    query = select(ApiKey).where(ApiKey.api_key_hash.is_(None), ApiKey.is_active.is_(True))  # type: ignore[union-attr]
    legacy_keys = (await session.exec(query)).all()

    for api_key_obj in legacy_keys:
        stored_value = api_key_obj.api_key
        if stored_value is None:
            continue

        # decrypt_api_key returns "" on failure (never raises for decryption errors)
        if _api_keys_match(api_key, stored_value):
            matched = True
        else:
            candidate = auth_utils.decrypt_api_key(stored_value)
            matched = _api_keys_match(api_key, candidate)

        if matched:
            if _is_expired(api_key_obj.expires_at):
                return None
            if not await _scoped_key_can_authenticate(api_key_obj, settings_service):
                await _audit_scoped_authentication_refusal(session, api_key_obj)
                return None
            # Resolve + authorize the user BEFORE the usage counters / hash backfill, so a denied
            # authentication (missing user, blocked external user) does not bump total_uses.
            user = await session.get(User, api_key_obj.user_id)
            if user is None or not user.is_active:
                return None
            if await _external_access_ceiling_blocks_user(session, user, settings_service):
                logger.info("API key rejected for externally managed user while external access ceiling is enabled")
                return None
            # Authentication stays available without changing the frozen database.
            # The hash backfill is a one-time index write, independent of usage
            # tracking, so later requests take the O(1) path above.
            if not await maintenance_enabled(session):
                await _record_api_key_authentication(
                    session,
                    api_key_obj,
                    track_usage=settings_service.settings.disable_track_apikey_usage is not True,
                    backfill_hash=incoming_hash,
                )
            return _api_key_auth_result(user, api_key_obj, fingerprint=incoming_hash)

    return None


async def _check_key_from_env(session: AsyncSession, api_key: str, settings_service) -> User | None:
    """Validate API key against the environment variable.

    When API_KEY_SOURCE='env', the x-api-key header is validated against
    LANGFLOW_API_KEY environment variable. If valid, returns the superuser for authorization.
    """
    from langflow.services.database.models.user.crud import get_user_by_username

    env_api_key = os.getenv("LANGFLOW_API_KEY")
    if not env_api_key:
        return None

    if not _api_keys_match(api_key, env_api_key):
        return None

    # Return the superuser for authorization purposes
    superuser_username = settings_service.auth_settings.SUPERUSER
    user = await get_user_by_username(session, superuser_username)
    if user and user.is_active:
        return user
    return None
