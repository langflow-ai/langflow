import asyncio
import contextlib
import platform
from asyncio.subprocess import create_subprocess_exec
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException
from lfx.base.mcp.constants import MAX_MCP_SERVER_NAME_LENGTH
from lfx.base.mcp.util import project_mcp_server_name, sanitize_mcp_name
from lfx.base.mcp.uvx import mcp_sdk_constraint_args
from lfx.log import logger
from lfx.services.deps import get_settings_service
from sqlalchemy import or_
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from langflow.api.v1.auth_helpers import get_default_project_auth_settings
from langflow.api.v2.mcp import get_server_list, update_server
from langflow.services.auth.mcp_encryption import decrypt_auth_settings, encrypt_auth_settings
from langflow.services.auth.utils import decrypt_api_key
from langflow.services.database.models import Flow, Folder
from langflow.services.database.models.api_key.crud import _is_expired, create_api_key, hash_api_key
from langflow.services.database.models.api_key.model import ApiKey, ApiKeyCreate
from langflow.services.database.models.folder.constants import DEFAULT_FOLDER_NAME
from langflow.services.database.models.user.model import User
from langflow.services.deps import get_storage_service

ALL_INTERFACES_HOST = "0.0.0.0"  # noqa: S104


def mcp_server_config_uses_current_uvx_constraint(server_config: dict, package: str) -> bool:
    """Return whether a generated uvx config uses the current SDK constraint and package."""
    if server_config.get("command") != "uvx":
        return False

    args = server_config.get("args")
    if not isinstance(args, list):
        return False

    expected_prefix = [*mcp_sdk_constraint_args(), package]
    return args[: len(expected_prefix)] == expected_prefix


def mcp_server_config_has_project_api_key(args: list[str]) -> bool:
    """Return whether the server args include the generated Langflow API key header."""
    return any(
        arg == "--headers" and index + 2 < len(args) and args[index + 1] == "x-api-key"
        for index, arg in enumerate(args)
    )


class MCPServerValidationResult:
    """Represents the result of an MCP server validation check.

    This class encapsulates the outcome of checking whether an MCP server
    configuration can be safely created or updated for a given project. The typical
    sequence is as follows:

    1. Initiation: An operation requiring an MCP server (e.g., creating a
        new project with MCP enabled) triggers a validation check.
    2. Validation: The validate_mcp_server_for_project function is called.
        It generates the expected server name from the project name and checks
        if a server with that name already exists.
    3. Ownership Check: If a server exists, the function verifies if it
        belongs to the current project by checking for the project's UUID in
        the server's configuration.
    4. Result: An instance of this class is returned, summarizing whether
        the server exists and if the project ID matches.
    5. Decision: The calling code uses the properties of this result
        (has_conflict, should_skip, should_proceed) to determine the next
        action, such as aborting on conflict, skipping if already configured,
        or proceeding with the setup.
    """

    def __init__(
        self,
        *,
        server_exists: bool,
        project_id_matches: bool,
        server_name: str = "",
        existing_config: dict | None = None,
        conflict_message: str = "",
    ):
        self.server_exists = server_exists
        self.project_id_matches = project_id_matches
        self.server_name = server_name
        self.existing_config = existing_config
        self.conflict_message = conflict_message

    @property
    def has_conflict(self) -> bool:
        """Returns True when an MCP server name collision occurs.

        This indicates that another project is already using the desired server name.
        """
        return self.server_exists and not self.project_id_matches

    @property
    def should_skip(self) -> bool:
        """Returns True when the MCP server configuration is already correct for this project.

        This indicates that the server exists and is properly configured for the current project.
        """
        return self.server_exists and self.project_id_matches

    @property
    def should_proceed(self) -> bool:
        """Returns True when MCP server setup can proceed safely without conflicts.

        This indicates either no server exists (safe to create) or the existing server
        belongs to the current project (safe to update).
        """
        return not self.server_exists or self.project_id_matches


PROJECT_SERVER_ID_SUFFIX_LENGTH = 8


def project_mcp_server_name_candidates(project_id: UUID, project_name: str) -> list[str]:
    """Return the MCP server names a project may be registered under, most preferred first.

    The base name is truncated, so distinct project names can derive the same one. The
    id-suffixed fallback keeps those projects apart without renaming servers that already exist.
    Sanitized names never contain hyphens, so the fallback cannot equal another project's base name.
    """
    base_name = project_mcp_server_name(project_name)
    id_suffix = UUID(str(project_id)).hex[:PROJECT_SERVER_ID_SUFFIX_LENGTH]
    prefix_length = MAX_MCP_SERVER_NAME_LENGTH - 4 - PROJECT_SERVER_ID_SUFFIX_LENGTH - 1
    stem = base_name.removeprefix("lf-")
    return [base_name, f"lf-{stem[:prefix_length].rstrip('_')}-{id_suffix}"]


async def _server_config_targets_project(server_config: dict, project_id: UUID) -> bool:
    existing_urls = await extract_urls_from_strings(server_config.get("args") or [])
    return any(str(project_id) in url for url in existing_urls)


def _conflict_message(server_name: str, project_name: str, project_id: UUID, operation: str) -> str:
    if operation == "create":
        return (
            f"MCP server name conflict: '{server_name}' already exists "
            f"for a different project. Cannot create MCP server for project "
            f"'{project_name}' (ID: {project_id})"
        )
    if operation == "update":
        return (
            f"MCP server name conflict: '{server_name}' exists for a different project. "
            f"Cannot update MCP server for project '{project_name}' (ID: {project_id})"
        )
    if operation == "delete":
        return (
            f"MCP server '{server_name}' exists for a different project. "
            f"Cannot delete MCP server for project '{project_name}' (ID: {project_id})"
        )
    return ""


async def validate_mcp_server_for_project(
    project_id: UUID,
    project_name: str,
    user,
    session,
    storage_service,
    settings_service,
    operation: str = "create",
) -> MCPServerValidationResult:
    """Validate MCP server for a project operation.

    A server already registered for this project under any candidate name wins; otherwise the
    first unused candidate is returned. A conflict is reported only when every candidate is taken
    by a different project.

    Args:
        project_id: The project UUID
        project_name: The project name
        user: The user performing the operation
        session: Database session
        storage_service: Storage service
        settings_service: Settings service
        operation: Operation type ("create", "update", "delete")

    Returns:
        MCPServerValidationResult with validation details
    """
    candidate_names = project_mcp_server_name_candidates(project_id, project_name)
    server_name = candidate_names[0]

    try:
        existing_servers = (await get_server_list(user, session, storage_service, settings_service)).get(
            "mcpServers", {}
        )

        for candidate_name in candidate_names:
            candidate_config = existing_servers.get(candidate_name)
            if candidate_config is not None and await _server_config_targets_project(candidate_config, project_id):
                return MCPServerValidationResult(
                    server_exists=True,
                    project_id_matches=True,
                    server_name=candidate_name,
                    existing_config=candidate_config,
                )

        # A row stored under an older naming scheme (every CJK name used to collapse to
        # lf-unnamed) matches no candidate. Registration and deletion adopt it so they neither
        # duplicate nor orphan it; a rename keeps deriving from names so the row still moves.
        if operation in {"create", "delete"}:
            for stored_name, stored_config in existing_servers.items():
                if stored_name.startswith("lf-") and await _server_config_targets_project(stored_config, project_id):
                    return MCPServerValidationResult(
                        server_exists=True,
                        project_id_matches=True,
                        server_name=stored_name,
                        existing_config=stored_config,
                    )

        free_name = next((name for name in candidate_names if name not in existing_servers), None)
        if free_name is not None:
            return MCPServerValidationResult(
                project_id_matches=False,
                server_exists=False,
                server_name=free_name,
            )

        return MCPServerValidationResult(
            server_exists=True,
            project_id_matches=False,
            server_name=server_name,
            existing_config=existing_servers[server_name],
            conflict_message=_conflict_message(server_name, project_name, project_id, operation),
        )

    except Exception as e:
        if operation == "delete" and isinstance(e, SQLAlchemyError):
            raise
        await logger.awarning(f"Could not validate MCP server for project {project_id}: {e}")
        # Return result allowing operation to proceed on validation failure
        return MCPServerValidationResult(
            project_id_matches=False,
            server_exists=False,
            server_name=server_name,
        )


async def communicate_or_kill(proc: asyncio.subprocess.Process) -> tuple[bytes, bytes]:
    """Wait for a subprocess, killing and reaping it if the wait is interrupted.

    ``proc.communicate()`` raises ``asyncio.CancelledError`` when the request is
    cancelled or times out. That is a ``BaseException``, so ``except OSError``
    blocks do not see it and the child would keep running with open pipes.
    """
    try:
        return await proc.communicate()
    except BaseException:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            # Keep waiting through further cancellations so the caller never
            # returns before the child is reaped.
            reap = asyncio.ensure_future(proc.wait())
            while not reap.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.shield(reap)
        raise


async def get_url_by_os(host: str, port: int, url: str) -> str:
    """Get the URL by operating system."""
    os_type = platform.system()
    is_wsl = os_type == "Linux" and "microsoft" in platform.uname().release.lower()

    if is_wsl and host in {"localhost", "127.0.0.1"}:
        try:
            proc = await create_subprocess_exec(
                "/usr/bin/hostname",
                "-I",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await communicate_or_kill(proc)

            if proc.returncode == 0 and stdout.strip():
                wsl_ip = stdout.decode().strip().split()[0]  # Get first IP address
                await logger.adebug("Using WSL IP for external access: %s", wsl_ip)
                # Replace the localhost with the WSL IP in the URL
                url = url.replace(f"http://{host}:{port}", f"http://{wsl_ip}:{port}")
        except OSError as e:
            await logger.awarning("Failed to get WSL IP address: %s. Using default URL.", str(e))

    return url


async def _get_project_base_url_components() -> tuple[str, int]:
    """Return normalized host and port for building MCP URLs."""
    # Get settings service to build the SSE URL
    settings_service = get_settings_service()
    server_host = getattr(settings_service.settings, "host", "localhost")
    # Use the runtime-detected port if available, otherwise fall back to configured port
    server_port = (
        getattr(settings_service.settings, "runtime_port", None)
        or getattr(settings_service.settings, "port", None)
        or 7860
    )

    # For MCP clients, always use localhost instead of 0.0.0.0
    # 0.0.0.0 is a bind address, not a connect address
    host = "localhost" if server_host == ALL_INTERFACES_HOST else server_host
    return host, server_port


async def _get_project_base_url() -> tuple[str, str | None, int | None]:
    """Return ``(base_url, host, port)`` for building MCP project URLs.

    When ``LANGFLOW_MCP_BASE_URL`` is set it is the authoritative externally-reachable origin
    (scheme + host + optional path) and is used verbatim; ``host``/``port`` come back ``None`` so
    callers skip OS/WSL rewriting of an operator-supplied URL. This is what lets a pod bind to
    ``0.0.0.0`` while advertising a routable gateway/service address — ``host`` alone cannot do both
    (it is also the uvicorn bind address, and the builder rewrites ``0.0.0.0`` to ``localhost``).

    With the setting empty (the default) behaviour is unchanged: build ``http://{host}:{port}`` from
    ``host``/``port`` and keep WSL handling. Backwards compatible.
    """
    settings_service = get_settings_service()
    configured = (getattr(settings_service.settings, "mcp_base_url", "") or "").strip().rstrip("/")
    if configured:
        return configured, None, None
    host, port = await _get_project_base_url_components()
    return f"http://{host}:{port}".rstrip("/"), host, port


async def _build_project_url(project_id: UUID, suffix: str) -> str:
    """Build the client-facing project URL, honouring an operator-supplied base URL."""
    base_url, host, port = await _get_project_base_url()
    project_url = f"{base_url}/api/v1/mcp/project/{project_id}/{suffix}"
    # An explicit LANGFLOW_MCP_BASE_URL is used as-is; only host/port-derived URLs get WSL rewriting.
    if host is None or port is None:
        return project_url
    return await get_url_by_os(host, port, project_url)


async def _build_local_project_url(project_id: UUID, suffix: str) -> str:
    """Build the pod-local project URL, always from the bind host/port."""
    host, port = await _get_project_base_url_components()
    project_url = f"http://{host}:{port}/api/v1/mcp/project/{project_id}/{suffix}"
    return await get_url_by_os(host, port, project_url)


async def get_project_streamable_http_url(project_id: UUID) -> str:
    """Generate the Streamable HTTP endpoint for a project (no /sse suffix)."""
    return await _build_project_url(project_id, "streamable")


async def get_project_sse_url(project_id: UUID) -> str:
    """Generate the legacy SSE URL for a project, including WSL handling."""
    return await _build_project_url(project_id, "sse")


async def get_project_local_streamable_http_url(project_id: UUID) -> str:
    """Streamable HTTP endpoint as reachable from inside this process.

    MCP Composer runs as a subprocess here and dials the project endpoint as an upstream
    member server, so it needs the address that resolves locally. ``LANGFLOW_MCP_BASE_URL``
    names where *clients* should connect; routing pod-local traffic through that gateway
    would leave the pod and, behind a load balancer, come back to a different one.
    """
    return await _build_local_project_url(project_id, "streamable")


async def get_project_local_sse_url(project_id: UUID) -> str:
    """Legacy SSE endpoint as reachable from inside this process. See the streamable variant."""
    return await _build_local_project_url(project_id, "sse")


async def _get_mcp_composer_auth_config(project: Folder) -> dict:
    """Decrypt and return MCP Composer auth configuration for a project."""
    auth_config = None
    if project.auth_settings:
        decrypted_settings = decrypt_auth_settings(project.auth_settings)
        if decrypted_settings:
            auth_config = decrypted_settings

    if not auth_config:
        error_message = "Auth config is missing. Please check your settings and try again."
        raise ValueError(error_message)

    return auth_config


async def get_composer_streamable_http_url(project: Folder) -> str:
    """Generate Streamable HTTP URL for the MCP Composer instance."""
    auth_config = await _get_mcp_composer_auth_config(project)
    composer_host = auth_config.get("oauth_host")
    composer_port = auth_config.get("oauth_port")
    if not composer_host or not composer_port:
        error_msg = "OAuth host and port are required to get the MCP Composer URL"
        raise ValueError(error_msg)
    composer_url = f"http://{composer_host}:{composer_port}"
    return await get_url_by_os(composer_host, int(composer_port), composer_url)  # type: ignore[arg-type]


async def _get_starter_project_api_key(
    session: AsyncSession, user_id: UUID, api_key_name: str, configured_key: str | None
) -> str | None:
    """Reuse a valid owner credential before creating another starter-project key."""
    configured_hash = hash_api_key(configured_key) if configured_key else None
    keys = (
        await session.exec(
            select(ApiKey)
            .where(
                ApiKey.user_id == user_id,
                ApiKey.is_active.is_(True),
                or_(ApiKey.name == api_key_name, ApiKey.api_key_hash == configured_hash),
            )
            .order_by(ApiKey.created_at.desc(), ApiKey.id)
        )
    ).all()
    valid_keys = [key for key in keys if not _is_expired(key.expires_at)]
    for key in valid_keys:
        if configured_key and key.api_key_hash == configured_hash:
            return configured_key
    for key in valid_keys:
        if key.name != api_key_name:
            continue
        candidate = decrypt_api_key(key.api_key)
        if not candidate and key.api_key.startswith("sk-"):
            candidate = key.api_key
        if candidate and (key.api_key_hash is None or hash_api_key(candidate) == key.api_key_hash):
            return candidate
    return None


async def auto_configure_starter_projects_mcp(session):
    """Auto-configure MCP servers for starter projects for all users at startup."""
    # Check if auto-configure is enabled
    settings_service = get_settings_service()
    await logger.adebug("Starting auto-configure starter projects MCP")
    if not settings_service.settings.add_projects_to_mcp_servers:
        await logger.adebug("Auto-Configure MCP servers disabled, skipping starter project MCP configuration")
        return
    await logger.adebug(
        f"Auto-configure settings: add_projects_to_mcp_servers="
        f"{settings_service.settings.add_projects_to_mcp_servers}, "
        f"create_starter_projects={settings_service.settings.create_starter_projects}, "
        f"update_starter_projects={settings_service.settings.update_starter_projects}"
    )

    try:
        # Get all users in the system
        users = (await session.exec(select(User))).all()
        await logger.adebug(f"Found {len(users)} users in the system")
        if not users:
            await logger.adebug("No users found, skipping starter project MCP configuration")
            return

        # Add starter projects to each user's MCP server configuration
        total_servers_added = 0
        for user in users:
            await logger.adebug(f"Processing user: {user.username} (ID: {user.id})")
            try:
                # First, let's see what folders this user has
                all_user_folders = (await session.exec(select(Folder).where(Folder.user_id == user.id))).all()
                folder_names = [f.name for f in all_user_folders]
                await logger.adebug(f"User {user.username} has folders: {folder_names}")

                # Find THIS USER'S own starter projects folder
                # Each user has their own "Starter Projects" folder with unique ID
                user_starter_folder = (
                    await session.exec(
                        select(Folder).where(
                            Folder.name == DEFAULT_FOLDER_NAME,
                            Folder.user_id == user.id,  # Each user has their own!
                        )
                    )
                ).first()
                if not user_starter_folder:
                    await logger.adebug(
                        f"No starter projects folder ('{DEFAULT_FOLDER_NAME}') found for user {user.username}, skipping"
                    )
                    # Log what folders this user does have for debugging
                    await logger.adebug(f"User {user.username} available folders: {folder_names}")
                    continue

                await logger.adebug(
                    f"Found starter folder '{user_starter_folder.name}' for {user.username}: "
                    f"ID={user_starter_folder.id}"
                )

                # Configure MCP settings for flows in THIS USER'S starter folder
                flows_query = select(Flow).where(
                    Flow.folder_id == user_starter_folder.id,
                    Flow.is_component == False,  # noqa: E712
                )
                user_starter_flows = (await session.exec(flows_query)).all()

                # Enable MCP for starter flows if not already configured
                flows_configured = 0
                for flow in user_starter_flows:
                    if flow.mcp_enabled is None:
                        flow.mcp_enabled = True
                        if not flow.action_name:
                            flow.action_name = sanitize_mcp_name(flow.name)
                        if not flow.action_description:
                            flow.action_description = flow.description or f"Starter project: {flow.name}"
                        flow.updated_at = datetime.now(timezone.utc)
                        session.add(flow)
                        flows_configured += 1

                if flows_configured > 0:
                    await logger.adebug(f"Enabled MCP for {flows_configured} starter flows for user {user.username}")

                default_auth = user_starter_folder.auth_settings or get_default_project_auth_settings(
                    settings_service.auth_settings, user
                )
                if not user_starter_folder.auth_settings and default_auth["auth_type"] == "apikey":
                    user_starter_folder.auth_settings = encrypt_auth_settings(default_auth)
                requires_api_key = default_auth.get("auth_type") == "apikey"

                # Validate MCP server for this starter projects folder
                validation_result = await validate_mcp_server_for_project(
                    user_starter_folder.id,
                    DEFAULT_FOLDER_NAME,
                    user,
                    session,
                    get_storage_service(),
                    settings_service,
                    operation="create",
                )

                existing_config = validation_result.existing_config or {}
                existing_args = existing_config.get("args", [])
                configured_key = next(
                    (
                        existing_args[index + 2]
                        for index, arg in enumerate(existing_args)
                        if arg == "--headers"
                        and existing_args[index + 1 : index + 2] == ["x-api-key"]
                        and index + 2 < len(existing_args)
                    ),
                    None,
                )
                api_key_name = f"MCP Project {DEFAULT_FOLDER_NAME} - {user.username}"
                reusable_key = (
                    await _get_starter_project_api_key(session, user.id, api_key_name, configured_key)
                    if requires_api_key
                    else None
                )

                # Reconcile credentials before accepting an existing generated config.
                if validation_result.should_skip:
                    expected_url = await get_project_streamable_http_url(user_starter_folder.id)
                    existing_urls = await extract_urls_from_strings(existing_args)

                    if (
                        mcp_server_config_uses_current_uvx_constraint(existing_config, "mcp-proxy")
                        and any(expected_url == url for url in existing_urls)
                        and mcp_server_config_has_project_api_key(existing_args) == requires_api_key
                        and (not requires_api_key or (configured_key == reusable_key and reusable_key is not None))
                    ):
                        await logger.adebug(
                            f"MCP server '{validation_result.server_name}' already exists and is correctly "
                            f"configured for user {user.username}'s starter projects (project ID: "
                            f"{user_starter_folder.id}), skipping"
                        )
                        continue  # Skip this user since server already exists for the same project

                    await logger.adebug(
                        f"MCP server '{validation_result.server_name}' exists for user {user.username}'s "
                        f"starter projects but its generated configuration is stale "
                        f"(URLs: {existing_urls}, expected URL: {expected_url}), updating"
                    )

                server_name = validation_result.server_name

                # Build connection URLs for THIS USER'S starter folder (unique ID per user)
                streamable_http_url = await get_project_streamable_http_url(user_starter_folder.id)

                # Prepare server config (similar to new project creation)
                if requires_api_key:
                    if reusable_key is None:
                        unmasked_api_key = await create_api_key(session, ApiKeyCreate(name=api_key_name), user.id)
                        reusable_key = unmasked_api_key.api_key
                    command = "uvx"
                    args = [
                        *mcp_sdk_constraint_args(),
                        "mcp-proxy",
                        "--transport",
                        "streamablehttp",
                        "--headers",
                        "x-api-key",
                        reusable_key,
                        streamable_http_url,
                    ]
                elif default_auth.get("auth_type", "none") == "oauth":
                    msg = "OAuth authentication is not yet implemented for MCP server creation during project creation."
                    logger.warning(msg)
                    raise HTTPException(status_code=501, detail=msg)
                else:  # default_auth_type == "none"
                    # No authentication - direct connection
                    command = "uvx"
                    args = [
                        *mcp_sdk_constraint_args(),
                        "mcp-proxy",
                        "--transport",
                        "streamablehttp",
                        streamable_http_url,
                    ]
                server_config = {"command": command, "args": args}

                # Add to user's MCP servers configuration
                await logger.adebug(f"Adding MCP server '{server_name}' for user {user.username}")
                await update_server(
                    server_name,
                    server_config,
                    user,
                    session,
                    get_storage_service(),
                    settings_service,
                )

                total_servers_added += 1
                await logger.adebug(f"Added starter projects MCP server for user: {user.username}")

            except Exception as e:  # noqa: BLE001
                # If server already exists or other issues, just log and continue
                await logger.aerror(f"Could not add starter projects MCP server for user {user.username}: {e}")
                continue

        await session.commit()

        if total_servers_added > 0:
            await logger.adebug(f"Added starter projects MCP servers for {total_servers_added} users")
        else:
            await logger.adebug("No new starter project MCP servers were added")

    except Exception as e:  # noqa: BLE001
        await logger.aerror(f"Failed to auto-configure starter projects MCP servers: {e}")


async def extract_urls_from_strings(strings: list[str]) -> list[str]:
    """Extract URLs from a list of strings.

    Args:
        strings: List of strings to search for URLs

    Returns:
        List of URLs found in the input strings
    """
    import re

    # URL pattern to match http/https URLs
    url_pattern = r'https?://[^\s<>"{}|\\^`\[\]]+[^\s<>"{}|\\^`\[\].,;:!?]'

    urls = []
    for string in strings:
        if isinstance(string, str):
            found_urls = re.findall(url_pattern, string)
            urls.extend(found_urls)

    return urls
