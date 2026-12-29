import json
import re
from datetime import datetime, timezone
from io import BytesIO
from typing import Annotated

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Body, Depends, HTTPException, UploadFile
from lfx.base.agents.utils import safe_cache_get, safe_cache_set
from lfx.base.mcp.util import update_tools
from lfx.services.variable.exceptions import RuntimeVariableError
from pydantic import ValidationError
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from langflow.api.utils import CurrentActiveUser, DbSession
from langflow.api.utils.mcp.discovery import discovery_clients, run_server_checks
from langflow.api.v2.files import (
    MCP_SERVERS_FILE,
    download_file,
    edit_file_name,
    get_file_by_name,
    get_mcp_file,
    upload_user_file,
)
from langflow.api.v2.schemas import MCPServerConfig
from langflow.api.validation_errors import REDACTED, redact_validation_errors
from langflow.logging import logger
from langflow.services.auth.mcp_encryption import (
    MCP_SECRET_CONFIG_MAPS,
    _argv_secret_positions,
    decrypt_mcp_config,
    encrypt_mcp_config,
    redact_mcp_config,
    restore_mcp_config_secrets,
)
from langflow.services.database.models import MCPServer
from langflow.services.database.models.api_key.policy import ensure_api_key_management_allowed
from langflow.services.deps import get_settings_service, get_shared_component_cache_service, get_storage_service
from langflow.services.settings.service import SettingsService
from langflow.services.storage.service import StorageService
from langflow.services.variable.constants import is_oauth_registration_variable

router = APIRouter(tags=["MCP"], prefix="/mcp")

# Retry budget for the version-guarded merge-PATCH path (only same-server merges consume it).
_MAX_UPSERT_RETRIES = 12


def _ensure_mcp_management_allowed() -> None:
    """Keep credential-bearing server management outside restricted-key access."""
    try:
        ensure_api_key_management_allowed()
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


def is_mcp_servers_locked(settings: object) -> bool:
    """Return True only when MCP lock is explicitly enabled.

    Some tests patch settings with MagicMock objects where unknown attributes
    resolve to truthy placeholders. Using ``is True`` ensures lock enforcement
    only when the flag is explicitly set to ``True``.
    """
    return getattr(settings, "mcp_servers_locked", False) is True


def mcp_stdio_restricted_for_user(current_user: CurrentActiveUser, settings: object) -> bool:
    """Whether this caller is restricted from launching a local MCP process."""
    code_execution_restricted = (
        getattr(settings, "allow_custom_components", True) is False
        or getattr(settings, "custom_component_admin_only", False) is True
        or getattr(settings, "block_code_interpreter_components", False) is True
    )

    return code_execution_restricted and getattr(current_user, "is_superuser", False) is not True


def ensure_mcp_stdio_access(server_config: dict, current_user: CurrentActiveUser, settings: object) -> None:
    """Restrict local MCP processes when custom code execution is restricted."""
    mode = server_config.get("mode")
    is_stdio = bool(server_config.get("command")) or (isinstance(mode, str) and mode.lower() == "stdio")
    if is_stdio and mcp_stdio_restricted_for_user(current_user, settings):
        raise HTTPException(
            status_code=403,
            detail="MCP stdio servers are restricted to administrators when custom code execution is restricted.",
        )


def _credential_values(config: dict) -> set[str]:
    """The values redact_mcp_config masks: env and headers values, and ``--headers`` argument values."""
    args = config.get("args")
    # A non-string arg fails field validation, so the model validator never quotes an arg.
    scannable = isinstance(args, list) and all(isinstance(arg, str) for arg in args)
    values = [args[index] for index in _argv_secret_positions(args)] if scannable else []
    for name in MCP_SECRET_CONFIG_MAPS:
        if isinstance(config.get(name), dict):
            values.extend(config[name].values())
    return {value for value in values if isinstance(value, str) and value}


def validate_mcp_server_config(server_config: dict) -> None:
    """Reject a config that the create route would reject, before it is stored.

    A merged config carries stored credentials the caller cannot read back, and the generic
    redaction keeps values shorter than eight characters, so every credential value is cut
    out of the messages whatever its length.
    """
    try:
        MCPServerConfig.model_validate(server_config)
    except ValidationError as exc:
        detail = redact_validation_errors(exc.errors())
    else:
        return
    credentials = _credential_values(server_config)
    if credentials:
        # One pass, longest first, so a value containing a shorter one is replaced whole. The marker
        # is an alternative of its own, so a value that is part of it cannot rewrite one in the message.
        pattern = re.compile("|".join(map(re.escape, sorted({*credentials, REDACTED}, key=len, reverse=True))))
        for error in detail:
            error["msg"] = pattern.sub(REDACTED, error["msg"])
    # Raised outside the handler, so __context__ cannot keep the ValidationError, whose input
    # is the decrypted config.
    raise HTTPException(status_code=422, detail=detail)


def _enforce_immutable_server_name(server_name: str, server_config: dict) -> dict:
    """Enforce that the server name is owned by the URL path, not the request body.

    ``server_name`` is the immutable identifier for an MCP server: it is both the
    storage key and the POST/PATCH URL path segment. Because :class:`MCPServerConfig`
    permits extra fields (``extra="allow"``), a ``name`` in the request body would
    otherwise be silently persisted as stray config data and — on PATCH — echoed back
    in the 200 response, falsely implying that a rename succeeded.

    A body ``name`` that disagrees with the URL is rejected with 422 so the constraint
    is explicit. A redundant but matching ``name`` is dropped so it never pollutes the
    stored config.

    Args:
        server_name: The server name from the URL path (the canonical identifier).
        server_config: The request body dumped to a dict.

    Returns:
        A config dict with any ``name`` key removed.

    Raises:
        HTTPException: 422 when ``name`` is present and differs from ``server_name``.
    """
    if "name" not in server_config:
        return server_config

    body_name = server_config["name"]
    if body_name != server_name:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Server name is immutable and is determined by the URL path "
                f"('{server_name}'); it cannot be set or changed via the request body "
                f"(got '{body_name}'). To rename a server, delete it and create a new one."
            ),
        )
    # Matching name is redundant — drop it so it isn't persisted as stray config.
    return {key: value for key, value in server_config.items() if key != "name"}


async def upload_server_config(
    server_config: dict,
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
):
    _ensure_mcp_management_allowed()
    content_str = json.dumps(server_config)
    content_bytes = content_str.encode("utf-8")  # Convert to bytes
    file_obj = BytesIO(content_bytes)  # Use BytesIO for binary data

    mcp_file = await get_mcp_file(current_user, extension=True)
    upload_file = UploadFile(file=file_obj, filename=mcp_file, size=len(content_str))

    return await upload_user_file(
        file=upload_file,
        session=session,
        current_user=current_user,
        storage_service=storage_service,
        settings_service=settings_service,
    )


async def get_server_list(
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],  # noqa: ARG001
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],  # noqa: ARG001
    *,
    keep_unreadable: bool = False,
):
    """Return the user's MCP servers as ``{"mcpServers": {name: config}}``.

    Backed by the ``mcp_server`` table (one row per server), replacing the per-user
    JSON file. Secret-bearing values are decrypted on the way out so the response
    stays a runnable ``mcpServers`` map. ``storage_service`` / ``settings_service``
    are retained for signature compatibility with every caller.

    A credential that no configured key opens raises ``InvalidToken``. A caller that never
    runs the servers passes ``keep_unreadable=True`` to read past it (see ``decrypt_mcp_config``).
    """
    rows = await _list_server_rows(current_user, session)
    return {
        "mcpServers": {row.name: decrypt_mcp_config(row.config or {}, keep_unreadable=keep_unreadable) for row in rows}
    }


async def _list_server_rows(current_user: CurrentActiveUser, session: DbSession):
    _ensure_mcp_management_allowed()
    # Order by created_at so the list is stable and preserves insertion order, matching
    # the legacy file (a dict) that callers and the UI relied on (e.g. the starter
    # project server stays first).
    result = await session.exec(
        select(MCPServer).where(MCPServer.user_id == current_user.id).order_by(MCPServer.created_at)
    )
    return result.all()


async def _read_legacy_mcp_file(
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
    *,
    create_if_missing: bool = True,
):
    """Read the legacy per-user ``_mcp_servers_<id>.json`` file from storage.

    Preserved for the file→table backfill (and any future file-fallback path); this
    is the pre-DB ``get_server_list`` body. Works against any storage backend (local
    disk or S3) because it goes through the storage service. ``create_if_missing=False``
    (used by the backfill) returns an empty config instead of writing a new empty file
    for users who never configured MCP.
    """
    _ensure_mcp_management_allowed()
    # Backwards compatibility with old format file name
    mcp_file = await get_mcp_file(current_user)
    old_format_config_file = await get_file_by_name(MCP_SERVERS_FILE, current_user, session)
    if old_format_config_file:
        await edit_file_name(old_format_config_file.id, mcp_file, current_user, session)

    # Read the server configuration from a file using the files api
    server_config_file = await get_file_by_name(mcp_file, current_user, session)

    # Attempt to download the configuration file content
    try:
        server_config_bytes = await download_file(
            server_config_file.id if server_config_file else None,
            current_user,
            session,
            storage_service=storage_service,
            return_content=True,
        )
    except (FileNotFoundError, HTTPException):
        if server_config_file:
            # DB record exists but storage file is missing — likely a transient state
            # during a concurrent update_server() write cycle. Return empty config
            # WITHOUT persisting to avoid permanently wiping existing servers.
            logger.warning(
                "MCP config file missing from storage for user %s (transient). "
                "Returning empty config without persisting.",
                current_user.id,
            )
            return {"mcpServers": {}}

        # No DB record and no storage file — genuinely first-time use.
        if not create_if_missing:
            return {"mcpServers": {}}
        await upload_server_config(
            {"mcpServers": {}},
            current_user,
            session,
            storage_service=storage_service,
            settings_service=settings_service,
        )

        # Fetch and download again
        mcp_file = await get_mcp_file(current_user)
        server_config_file = await get_file_by_name(mcp_file, current_user, session)
        if not server_config_file:
            raise HTTPException(status_code=500, detail="Failed to create MCP Servers configuration file") from None

        server_config_bytes = await download_file(
            server_config_file.id,
            current_user,
            session,
            storage_service=storage_service,
            return_content=True,
        )

    # Parse JSON content
    try:
        servers = json.loads(server_config_bytes)
    except json.JSONDecodeError:
        raise HTTPException(status_code=500, detail="Invalid server configuration file format.") from None

    return servers


async def get_server(
    server_name: str,
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],  # noqa: ARG001
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],  # noqa: ARG001
    server_list: dict | None = None,
    *,
    keep_unreadable: bool = False,
):
    """Get a specific server's config (decrypted), or ``None`` if it doesn't exist.

    ``keep_unreadable`` is for responses that mask credentials. See ``decrypt_mcp_config``.
    """
    _ensure_mcp_management_allowed()
    if server_list is not None:
        return server_list["mcpServers"].get(server_name)

    row = await _get_server_row(server_name, current_user, session)
    return decrypt_mcp_config(row.config or {}, keep_unreadable=keep_unreadable) if row is not None else None


async def get_server_for_execution(
    server_name: str, current_user: CurrentActiveUser, session: DbSession
) -> tuple[dict | None, bool]:
    """Return the stored config and whether it may use account variables."""
    _ensure_mcp_management_allowed()
    row = await _get_server_row(server_name, current_user, session)
    if row is None or not row.config:
        return None, False
    return decrypt_mcp_config(row.config), row.allows_variable_resolution


async def _get_server_row(server_name: str, current_user: CurrentActiveUser, session: DbSession) -> MCPServer | None:
    result = await session.exec(
        select(MCPServer).where(MCPServer.user_id == current_user.id, MCPServer.name == server_name)
    )
    return result.first()


# Define a Get servers endpoint
@router.get("/servers")
async def get_servers(
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],  # noqa: ARG001
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
    *,
    action_count: bool | None = None,
):
    """Get the list of available servers."""
    import asyncio

    rows = await _list_server_rows(current_user, session)

    if not action_count:
        return [{"name": row.name, "mode": None, "toolsCount": None} for row in rows]

    configs = {}
    unreadable = []
    for row in rows:
        try:
            configs[row.name] = decrypt_mcp_config(row.config or {})
        except InvalidToken:
            # Report this server and still check the others.
            unreadable.append(
                {
                    "name": row.name,
                    "mode": None,
                    "toolsCount": None,
                    "error": "Unable to decrypt a stored credential. Enter the credential again.",
                }
            )
    managed_names = {row.name for row in rows if row.allows_variable_resolution}
    for server_config in configs.values():
        ensure_mcp_stdio_access(server_config, current_user, settings_service.settings)

    # Load variables once: AsyncSession cannot be used concurrently by discovery workers.
    request_variables = {}
    strict_variables = False
    try:
        from langflow.services.variable.runtime_policy import resolve_runtime_variables

        request_variables = await resolve_runtime_variables(
            user_id=current_user.id, session=session, settings=settings_service
        )
        strict_variables = request_variables is not None
        if request_variables is None:
            from langflow.services.auth import utils as auth_utils
            from langflow.services.database.models.variable.model import Variable

            request_variables = {}
            stmt = select(Variable).where(Variable.user_id == current_user.id)
            variables = list((await session.exec(stmt)).all())
            for variable in variables:
                if variable.name and variable.value and not is_oauth_registration_variable(variable.name):
                    # Legacy Generic rows may still be encrypted. Preserve the
                    # historical discovery behavior for unmanaged accounts.
                    try:
                        request_variables[variable.name] = auth_utils.decrypt_api_key(variable.value)
                    except Exception as e:  # noqa: BLE001
                        await logger.aerror(
                            f"Failed to decrypt credential variable '{variable.name}': {e}. "
                            "This credential will not be available for MCP server."
                        )
    except RuntimeVariableError:
        raise HTTPException(status_code=409, detail="Deployment variable resolution failed") from None
    except Exception as e:  # noqa: BLE001
        await logger.awarning(f"Failed to load global variables for MCP server test: {e}")

    request_variables = {
        name: value for name, value in request_variables.items() if not is_oauth_registration_variable(name)
    }

    async def check_server(server_name: str) -> dict:
        """Discover tools with the variable scope of the saved server.

        A deployment policy limits a bound account to its approved variables, so every
        server of that account resolves from them, as it does when a flow runs.
        """
        server_variables = request_variables if strict_variables or server_name in managed_names else None
        server_info: dict[str, str | int | None] = {"name": server_name, "mode": None, "toolsCount": None}
        async with discovery_clients() as (mcp_stdio_client, mcp_streamable_http_client):
            try:
                mode, tool_list, _ = await update_tools(
                    server_name=server_name,
                    server_config=configs[server_name],
                    mcp_stdio_client=mcp_stdio_client,
                    mcp_streamable_http_client=mcp_streamable_http_client,
                    request_variables=server_variables,
                    url_variables=server_variables,
                    current_user_id=current_user.id,
                    strict_variables=strict_variables,
                )
                server_info["mode"] = mode.lower()
                server_info["toolsCount"] = len(tool_list)
                if len(tool_list) == 0:
                    server_info["error"] = "No tools found"
            except ValueError as e:
                # Configuration validation errors, invalid URLs, etc.
                await logger.aerror(f"Configuration error for server {server_name}: {e}")
                server_info["error"] = f"Configuration error: {e}"
            except ConnectionError as e:
                # Network connection and timeout issues
                await logger.aerror(f"Connection error for server {server_name}: {e}")
                server_info["error"] = f"Connection failed: {e}"
            except (TimeoutError, asyncio.TimeoutError) as e:
                # Timeout errors
                await logger.aerror(f"Timeout error for server {server_name}: {e}")
                server_info["error"] = "Timeout when checking server tools"
            except OSError as e:
                # System-level errors (process execution, file access)
                await logger.aerror(f"System error for server {server_name}: {e}")
                server_info["error"] = f"System error: {e}"
            except (KeyError, TypeError) as e:
                # Data parsing and access errors
                await logger.aerror(f"Data error for server {server_name}: {e}")
                server_info["error"] = f"Configuration data error: {e}"
            except (RuntimeError, ProcessLookupError, PermissionError) as e:
                # Runtime and process-related errors
                await logger.aerror(f"Runtime error for server {server_name}: {e}")
                server_info["error"] = f"Runtime error: {e}"
            except Exception as e:  # noqa: BLE001
                # Generic catch-all for other exceptions (including ExceptionGroup)
                if hasattr(e, "exceptions") and e.exceptions:
                    # Extract the first underlying exception for a more meaningful error message
                    underlying_error = e.exceptions[0]
                    if hasattr(underlying_error, "exceptions"):
                        await logger.aerror(
                            f"Error checking server {server_name}: {underlying_error}, {underlying_error.exceptions}"
                        )
                        underlying_error = underlying_error.exceptions[0]
                    else:
                        await logger.aexception(f"Error checking server {server_name}: {underlying_error}")
                    server_info["error"] = f"Error loading server: {underlying_error}"
                else:
                    await logger.aexception(f"Error checking server {server_name}: {e}")
                    server_info["error"] = f"Error loading server: {e}"
        return server_info

    checked = await run_server_checks(
        list(configs),
        check_server,
        timeout=settings_service.settings.mcp_server_timeout,
    )
    return [*checked, *unreadable]


@router.get("/servers/{server_name}")
async def get_server_endpoint(
    server_name: str,
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
):
    """Get a specific server."""
    server = await get_server(
        server_name, current_user, session, storage_service, settings_service, keep_unreadable=True
    )
    if server is None:
        raise HTTPException(status_code=404, detail="Server not found.")
    return redact_mcp_config(server)


def _derive_transport(config: dict) -> str | None:
    """Label the transport for servers saved through the MCP server manager."""
    if config.get("command"):
        return "stdio"
    return config.get("type") or ("streamable-http" if config.get("url") else None)


def _clear_server_cache(server_name: str) -> None:
    """Drop a server from the shared tool cache after it changes (best-effort).

    Cache keys are ``{server_name}:{hash of headers+timeout}`` (see
    ``MCPComponent._mcp_servers_cache_key``), so a bare-name delete misses the
    hashed variants and leaves servers with custom headers/timeouts serving stale
    config. Clear the bare name and every ``{server_name}:`` variant.
    """
    shared_component_cache_service = get_shared_component_cache_service()
    servers = safe_cache_get(shared_component_cache_service, "servers", {})
    if isinstance(servers, dict):
        stale = [key for key in servers if key == server_name or key.startswith(f"{server_name}:")]
        for key in stale:
            del servers[key]
        safe_cache_set(shared_component_cache_service, "servers", servers)


async def _persist(session, *, owns_transaction: bool) -> None:
    """Commit when we own the transaction, otherwise just flush for the owner."""
    if owns_transaction:
        await session.commit()
    else:
        await session.flush()


def _restore_config_secrets(server_config: dict, existing: dict | None) -> dict:
    """Translate an invalid editor mask into an API validation error."""
    try:
        return restore_mcp_config_secrets(server_config, existing)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


async def update_server(
    server_name: str,
    server_config: dict,
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],  # noqa: ARG001
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
    *,
    check_existing: bool = False,
    delete: bool = False,
    merge_existing: bool = False,
    owns_transaction: bool = True,
):
    """Create, update, or delete one MCP server row for the user.

    Upserts a single row keyed on ``(user_id, name)`` so concurrent edits to different
    servers never contend. A merge PATCH guards its write with the row ``version`` and
    retries on conflict, so two concurrent PATCHes to the same server merge instead of
    last-writer-wins; a full replace updates unconditionally. ``current_user`` is read
    once into ``user_id`` because a later commit/rollback can expire it and re-reading it
    would attempt IO in an async context.

    ``owns_transaction=False`` is for callers that already own the transaction - notably
    the startup reconciliation, which runs inside ``session.begin_nested()``. Committing
    there would end the transaction the caller's context manager owns, so every later
    statement (including this function's own trailing read) raises ``InvalidRequestError:
    Can't operate on closed transaction inside context manager``, and it would also
    escape any rollback the caller relies on for atomicity. Flushing instead keeps the
    write visible to the rest of the caller's transaction while leaving commit/rollback
    to whoever opened it.
    """
    _ensure_mcp_management_allowed()
    user_id = current_user.id
    settings = getattr(settings_service, "settings", None)
    if not delete:
        ensure_mcp_stdio_access(server_config, current_user, settings)

    if delete:
        result = await session.exec(
            select(MCPServer).where(MCPServer.user_id == user_id, MCPServer.name == server_name)
        )
        existing = result.first()
        if existing is None:
            raise HTTPException(status_code=404, detail="Server not found.")
        await session.delete(existing)
        await _persist(session, owns_transaction=owns_transaction)
        _clear_server_cache(server_name)
        return None

    result = await session.exec(select(MCPServer).where(MCPServer.user_id == user_id, MCPServer.name == server_name))
    existing = result.first()
    if merge_existing and existing is None:
        raise HTTPException(status_code=404, detail="Server not found.")

    for _ in range(_MAX_UPSERT_RETRIES):
        if check_existing and existing is not None:
            raise HTTPException(status_code=409, detail="Server already exists.")

        if existing is None:
            resolved_config = _restore_config_secrets(server_config, None)
            session.add(
                MCPServer(
                    user_id=user_id,
                    name=server_name,
                    config=encrypt_mcp_config(resolved_config),
                    transport=_derive_transport(resolved_config),
                )
            )
            try:
                await _persist(session, owns_transaction=owns_transaction)
            except IntegrityError:
                # The expected IntegrityError here is the duplicate-name race: re-read the
                # winner and fall through to the update path. Any other integrity failure
                # (e.g. a bad FK) leaves no winning row, so re-raise it instead of masking
                # it as retries that end in a misleading 409.
                if not owns_transaction:
                    # Recovering here needs a rollback, which on a borrowed transaction would
                    # discard the caller's work too. Let the caller's savepoint unwind instead.
                    raise
                await session.rollback()
                result = await session.exec(
                    select(MCPServer).where(MCPServer.user_id == user_id, MCPServer.name == server_name)
                )
                existing = result.first()
                if existing is None:
                    raise
                continue
            break

        if merge_existing:
            previous = decrypt_mcp_config(existing.config or {}, keep_unreadable=True)
            resolved_config = _restore_config_secrets(server_config, previous)
            merged = {**previous, **resolved_config}
            validate_mcp_server_config(merged)
            ensure_mcp_stdio_access(merged, current_user, settings)
            updated = await session.execute(
                update(MCPServer)
                .where(MCPServer.id == existing.id, MCPServer.version == existing.version)
                .values(
                    config=encrypt_mcp_config(merged),
                    transport=_derive_transport(merged),
                    version=existing.version + 1,
                    updated_at=datetime.now(timezone.utc),
                )
            )
            await _persist(session, owns_transaction=owns_transaction)
            if updated.rowcount == 1:
                break
            # Version moved under us: expire and re-read so a concurrent delete reads as None.
            session.expire(existing)
            result = await session.exec(
                select(MCPServer).where(MCPServer.user_id == user_id, MCPServer.name == server_name)
            )
            existing = result.first()
            if existing is None:
                raise HTTPException(status_code=404, detail="Server not found.")
            continue

        # Full replace: last-writer-wins on config, but bump the version DB-side
        # (version = version + 1) so it stays strictly monotonic even when our ORM copy
        # is stale. An ORM `+= 1` off a stale read could reuse a version a concurrent
        # PATCH already consumed, letting a later guarded PATCH pass its version check.
        resolved_config = _restore_config_secrets(
            server_config, decrypt_mcp_config(existing.config or {}, keep_unreadable=True)
        )
        replaced = await session.execute(
            update(MCPServer)
            .where(MCPServer.id == existing.id)
            .values(
                config=encrypt_mcp_config(resolved_config),
                transport=_derive_transport(resolved_config),
                version=MCPServer.version + 1,
                updated_at=datetime.now(timezone.utc),
            )
        )
        await _persist(session, owns_transaction=owns_transaction)
        if replaced.rowcount == 1:
            break
        # Row deleted under us: re-read, and a still-missing row takes the create path
        # next iteration — the replace converges to a re-create instead of silently
        # returning None with the write lost.
        session.expire(existing)
        result = await session.exec(
            select(MCPServer).where(MCPServer.user_id == user_id, MCPServer.name == server_name)
        )
        existing = result.first()
    else:
        raise HTTPException(status_code=409, detail="MCP server was updated concurrently; please retry.")

    _clear_server_cache(server_name)
    result = await session.exec(select(MCPServer).where(MCPServer.user_id == user_id, MCPServer.name == server_name))
    row = result.first()
    return decrypt_mcp_config(row.config or {}, keep_unreadable=True) if row is not None else None


@router.post("/servers/{server_name}")
async def add_server(
    server_name: str,
    *,
    server_config: Annotated[MCPServerConfig, Body()],
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
):
    """Create a server and return its configuration with credentials masked."""
    if is_mcp_servers_locked(settings_service.settings) and not current_user.is_superuser:
        raise HTTPException(
            status_code=403,
            detail="MCP server configuration is locked. Contact an administrator to manage external MCP servers.",
        )

    updated = await update_server(
        server_name,
        _enforce_immutable_server_name(server_name, server_config.model_dump(exclude_unset=True)),
        current_user,
        session,
        storage_service,
        settings_service,
        check_existing=True,
    )
    return redact_mcp_config(updated)


@router.patch("/servers/{server_name}")
async def update_server_endpoint(
    server_name: str,
    *,
    server_config: Annotated[MCPServerConfig, Body()],
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
):
    """Patch a server and return its configuration with credentials masked."""
    if is_mcp_servers_locked(settings_service.settings) and not current_user.is_superuser:
        raise HTTPException(
            status_code=403,
            detail="MCP server configuration is locked. Contact an administrator to manage external MCP servers.",
        )

    updated = await update_server(
        server_name,
        _enforce_immutable_server_name(server_name, server_config.model_dump(exclude_unset=True)),
        current_user,
        session,
        storage_service,
        settings_service,
        merge_existing=True,
    )
    return redact_mcp_config(updated)


@router.delete("/servers/{server_name}")
async def delete_server(
    server_name: str,
    current_user: CurrentActiveUser,
    session: DbSession,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
    settings_service: Annotated[SettingsService, Depends(get_settings_service)],
):
    if is_mcp_servers_locked(settings_service.settings) and not current_user.is_superuser:
        raise HTTPException(
            status_code=403,
            detail="MCP server configuration is locked. Contact an administrator to manage external MCP servers.",
        )

    return await update_server(
        server_name,
        {},
        current_user,
        session,
        storage_service,
        settings_service,
        delete=True,
    )
