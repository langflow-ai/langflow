"""Common MCP handler functions shared between mcp.py and mcp_projects.py.

This module serves as the single source of truth for MCP functionality.
"""

import asyncio
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar
from urllib.parse import quote, unquote, urlparse
from uuid import UUID, uuid4

from fastapi import HTTPException, Request, status
from lfx.base.mcp.util import build_mcp_tool_name_map, get_flow_snake_case
from lfx.log.logger import logger
from lfx.observability import execution_protocol
from lfx.utils.file_path_security import user_storage_scope
from lfx.utils.flow_validation import (
    CustomComponentValidationError,
    prepare_public_flow_build,
    validate_public_flow_no_code_execution,
)
from lfx.utils.helpers import build_content_type_from_extension
from mcp import types
from mcp.server.lowlevel.helper_types import ReadResourceContents
from sqlmodel import SQLModel, select

from langflow.api.utils.core import strip_secret_field_values
from langflow.api.utils.execution_principal import FAMILY_LEGACY_MCP, FAMILY_MCP_PROJECTS
from langflow.api.utils.flow_utils import compute_virtual_flow_id, scope_session_to_namespace
from langflow.api.utils.migration_pause import write_admission
from langflow.api.v1.endpoints import simple_run_flow
from langflow.api.v1.files import (
    _get_file_with_legacy_fallback,
    _get_flow_file,
    _legacy_flow_storage_allowed,
    _list_flow_files,
)
from langflow.api.v1.run_validation import HITL_UNSUPPORTED_DETAIL, flow_requires_hitl
from langflow.api.v1.schemas import SimplifiedAPIRequest
from langflow.helpers.flow import get_flow_input_tweaks, json_schema_from_flow
from langflow.schema.message import Message
from langflow.services.auth.context import (
    current_auth_is_restricted_api_key,
    get_current_auth_context,
    set_current_auth_context,
)
from langflow.services.authorization import FileAction, FlowAction, ensure_file_permission, ensure_flow_permission
from langflow.services.authorization.credentials import ensure_mcp_credential_file_access, is_mcp_credential_file
from langflow.services.authorization.fetch import cross_user_fetch_enabled, deny_to_404_unless_readable
from langflow.services.authorization.guards import _resolve_flow_domain
from langflow.services.authorization.listing import filter_visible_resources
from langflow.services.authorization.public_access import public_execution_user
from langflow.services.database.models import Flow, Folder
from langflow.services.database.models.file.model import File as UserFile
from langflow.services.database.models.user.model import User, UserRead
from langflow.services.deps import get_settings_service, get_storage_service, session_scope
from langflow.utils.flow_secrets import restore_request_variable_references

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

T = TypeVar("T")
P = ParamSpec("P")

MCP_SERVERS_FILE = "_mcp_servers"

# Create context variables
current_user_ctx: ContextVar[User | UserRead] = ContextVar("current_user_ctx")

authenticated_caller_ctx: ContextVar[UUID | None] = ContextVar("authenticated_caller_ctx", default=None)
composer_authenticated_project_ctx: ContextVar[UUID | None] = ContextVar(
    "composer_authenticated_project_ctx", default=None
)


def caller_owns_resource(owner_id: UUID | None) -> bool:
    """Whether the credential presented on this request belongs to the resource owner.

    The principal a tool call *executes as* is not always the principal that authenticated:
    a project with ``auth_type="none"`` runs as its owner on behalf of an anonymous caller,
    so comparing the execution principal to the owner answers yes for everyone. The caller
    context defaults to unset, which reads as anonymous, so a path that never establishes a
    caller loses the privilege instead of inheriting the owner's.
    """
    caller_id = authenticated_caller_ctx.get()
    return caller_id is not None and owner_id is not None and caller_id == owner_id


def _has_project_resource_credential(project_id: UUID | str) -> bool:
    """Check the caller credential or a verified OAuth Composer hop for this project."""
    composer_project_id = composer_authenticated_project_ctx.get()
    return authenticated_caller_ctx.get() is not None or (
        composer_project_id is not None and str(composer_project_id) == str(project_id)
    )


def _public_mcp_session_namespace(server: Any, project_id: UUID, flow_id: UUID) -> str:
    """Return a per-MCP-connection namespace for anonymous session IDs."""
    mcp_session = getattr(getattr(server, "request_context", None), "session", None)
    connection_id = getattr(mcp_session, "session_id", None)
    if not connection_id:
        # The SSE session object is stable for the life of a connection even on
        # SDK versions that do not expose a public session identifier.
        connection_id = str(id(mcp_session)) if mcp_session is not None else str(uuid4())
    identifier = f"mcp:{project_id}:{connection_id}"
    return str(compute_virtual_flow_id(identifier, flow_id, principal_type="client"))


async def _prepare_public_mcp_execution_flow(
    flow: Flow,
    request_variables: dict[str, str] | None = None,
) -> Flow:
    """Apply the shared anonymous-flow policy to a detached MCP execution graph."""
    validate_public_flow_no_code_execution(flow.data)
    prepared_data = await prepare_public_flow_build(flow.data)
    source_data = prepared_data if prepared_data is not None else flow.data
    sanitized_data = strip_secret_field_values(source_data)
    if request_variables:
        restore_request_variable_references(source_data, sanitized_data, request_variables)
    return flow.model_copy(update={"data": sanitized_data}, deep=True)


EXCLUDED_FLOWS_META_KEY = "langflow.org/excluded-flows"
# Carries per-request variables injected via HTTP headers (e.g., X-Langflow-Global-Var-*)
current_request_variables_ctx: ContextVar[dict[str, str] | None] = ContextVar(
    "current_request_variables_ctx", default=None
)
# Carries the inbound request's headers into the deep MCP tool dispatch. The MCP SDK invokes
# handle_call_tool through its own machinery, so the live FastAPI request is not on the call
# chain; the streamable/SSE endpoint stashes ``request.headers`` here (same pattern as
# current_request_variables_ctx) so a tool run can scope to the serving end-user identity via
# the same ``resolve_serving_scope`` path /run and /workflows use. None outside a request.
current_request_headers_ctx: ContextVar[Any] = ContextVar("current_request_headers_ctx", default=None)

_MCP_AUTH_SCOPE = "langflow.mcp_authenticated_operation"


def bind_mcp_operation_context(
    request: Request,
    user: User | UserRead,
    *,
    caller_user_id: UUID | None,
    composer_project_id: UUID | None = None,
) -> None:
    """Attach authenticated message identity to the request the SDK carries across tasks."""
    request.scope[_MCP_AUTH_SCOPE] = (user, get_current_auth_context(), caller_user_id, composer_project_id)


async def refresh_mcp_operation_context(server: Any) -> None:
    """Adopt this message's credential and recheck durable keys before each operation."""
    try:
        request = server.request_context.request
    except (LookupError, AttributeError):
        request = None
    if isinstance(request, Request):
        identity = request.scope.get(_MCP_AUTH_SCOPE)
        if identity is None:
            if current_auth_is_restricted_api_key():
                raise HTTPException(status_code=403, detail="MCP message authentication context is unavailable")
        else:
            user, credential, caller_id, composer_project_id = identity
            current_user_ctx.set(user)
            set_current_auth_context(credential)
            authenticated_caller_ctx.set(caller_id)
            composer_authenticated_project_ctx.set(composer_project_id)
            current_request_headers_ctx.set(request.headers)
            from langflow.api.utils import extract_global_variables_from_headers

            current_request_variables_ctx.set(
                extract_global_variables_from_headers(request.headers, include_auth_headers=True) or None
            )
    credential = get_current_auth_context()
    if (
        credential is None
        or credential.method != "api_key"
        or credential.api_key_source == "env"  # pragma: allowlist secret
    ):
        return
    from langflow.services.auth.api_key_context import refresh_database_api_key_user

    current_user_ctx.set(await refresh_database_api_key_user(current_user_ctx.get()))


def protect_mcp_operation_handlers(server: Any) -> None:
    """Refresh message authorization inside the SDK's per-operation dispatch task."""

    def protect(handler):
        @wraps(handler)
        async def checked(request):
            try:
                await refresh_mcp_operation_context(server)
            except HTTPException:
                credential = get_current_auth_context()
                if credential is not None and credential.method == "api_key" and credential.api_key_id is not None:
                    from lfx.services.authorization import AuthorizationPrincipal

                    from langflow.services.authorization.audit import audit_decision

                    user_id = current_user_ctx.get().id
                    async with session_scope() as session:
                        if await session.get(User, user_id) is None:
                            user_id = None
                    await audit_decision(
                        user_id=user_id,
                        principal=AuthorizationPrincipal(
                            actor_type="api_key", actor_id=credential.api_key_id, user_id=user_id
                        ),
                        action="mcp:request",
                        obj=f"api_key:{credential.api_key_id}",
                        result="deny",
                        details={"event": "authorization_decision", "reason": "mcp_credential_authorization_invalid"},
                    )
                raise
            return await handler(request)

        return checked

    for request_type, handler in list(server.request_handlers.items()):
        server.request_handlers[request_type] = protect(handler)


async def filter_mcp_flows(
    user: User | UserRead, flows: list[Flow], *, act: FlowAction = FlowAction.READ
) -> list[Flow]:
    return await filter_visible_resources(
        user,
        resource_type="flow",
        candidates=flows,
        domain_extractor=lambda flow: _resolve_flow_domain(
            getattr(flow, "workspace_id", None), getattr(flow, "folder_id", None)
        ),
        owner_extractor=lambda flow: getattr(flow, "user_id", None),
        act=act,
    )


async def project_flow_owner(session: "AsyncSession", project_id: UUID, caller_id: UUID) -> UUID:
    """Whose flows a project's MCP server lists and runs for this caller.

    The caller's own id unless the project is someone else's and the authorization plugin
    loads resources across owners. On a deployer plane the deployer owns the project and
    holds no API key, so a service account reaches its tools only this way; the per-flow
    ``execute`` check then decides what it may run.
    """
    # Asked first so the pass-through path runs exactly the queries it always ran.
    if not await cross_user_fetch_enabled():
        return caller_id
    owner_id = (await session.exec(select(Folder.user_id).where(Folder.id == project_id))).first()
    return owner_id if owner_id is not None else caller_id


async def ensure_project_reachable(user: User | UserRead, project_id: UUID, project_user_id: UUID | None) -> None:
    """Refuse a caller that neither owns the project nor may run any of its exposed flows.

    Answered 404 either way, so a caller cannot tell a project it may not use from one that
    does not exist. Without a plugin that loads across owners this is the owner check it
    always was.
    """
    not_found = HTTPException(status_code=404, detail="Project not found")
    if project_user_id == user.id:
        return
    if project_user_id is None or not await cross_user_fetch_enabled():
        raise not_found
    async with session_scope() as session:
        # A deactivated owner still closes its projects, as it did when only the owner got in.
        if await get_active_project_owner(session, project_user_id) is None:
            raise not_found
        # Only what the permission filter reads: this runs on every message, and a graph can be large.
        flows = (
            await session.exec(
                select(Flow.id, Flow.user_id, Flow.workspace_id, Flow.folder_id).where(
                    Flow.folder_id == project_id,
                    Flow.user_id == project_user_id,
                    Flow.mcp_enabled == True,  # noqa: E712
                    Flow.is_component == False,  # noqa: E712
                )
            )
        ).all()
    if not await filter_mcp_flows(user, list(flows), act=FlowAction.EXECUTE):
        raise not_found


def snapshot_mcp_metadata(row: T) -> T:
    """Keep loaded metadata independent of the read transaction's lifetime."""
    return row.model_copy(deep=True) if isinstance(row, SQLModel) else row


def handle_mcp_errors(func: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    """Decorator to handle MCP endpoint errors consistently."""

    @wraps(func)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return await func(*args, **kwargs)
        except Exception as e:
            msg = f"Error in {func.__name__}: {e!s}"
            await logger.aexception(msg)
            raise

    return wrapper


async def with_db_session(operation: Callable[[Any], Awaitable[T]]) -> T:
    """Execute an operation within a database session context."""
    async with session_scope() as session:
        return await operation(session)


async def get_active_project_owner(session: "AsyncSession", owner_id: UUID) -> User | None:
    """Resolve the owning principal against current account state."""
    owner = await session.get(User, owner_id)
    return owner if owner is not None and owner.is_active else None


class MCPConfig:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance.enable_progress_notifications = None
        return cls._instance


def get_mcp_config():
    return MCPConfig()


def raise_if_mcp_server_disabled() -> None:
    """Make the MCP server transports look unmounted when the deployment has turned the server off.

    Read per request: the versioned router is assembled at import time, before the
    environment file is loaded, so an include-time check would miss the configured value.
    """
    if not get_settings_service().settings.mcp_server_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")


def raise_if_sse_disabled() -> None:
    """Reject legacy SSE transport requests when the deployment has turned it off."""
    if not get_settings_service().settings.mcp_sse_enabled:
        raise HTTPException(status_code=404, detail="SSE transport is disabled. Use the Streamable HTTP endpoint.")


async def handle_list_resources(project_id=None):
    """Handle listing resources for MCP.

    Args:
        project_id: Optional project ID to filter resources by project
    """
    if project_id is not None and not _has_project_resource_credential(project_id):
        return []

    resources = []
    try:
        storage_service = get_storage_service()
        settings_service = get_settings_service()

        # Build full URL from settings
        host = getattr(settings_service.settings, "host", "localhost")
        port = getattr(settings_service.settings, "port", 3000)

        base_url = f"http://{host}:{port}".rstrip("/")
        try:
            current_user = current_user_ctx.get()
        except Exception as e:  # noqa: BLE001
            msg = f"Error getting current user: {e!s}"
            await logger.aexception(msg)
            current_user = None

        # SECURITY: The current_user context is required to scope resources.
        # Without it we cannot safely list files from any flow because the
        # global server previously leaked every user's flow URIs (PVR0754098).
        if current_user is None:
            await logger.awarning("handle_list_resources called without a current user; returning empty list")
            return resources

        async with session_scope() as session:
            # SECURITY: Always scope to the calling user to prevent cross-user enumeration.
            if project_id:
                # Legacy NULL flags stay excluded, matching project tool visibility.
                flows_query = select(Flow).where(
                    Flow.folder_id == project_id,
                    Flow.user_id == current_user.id,
                    Flow.mcp_enabled == True,  # noqa: E712
                )
            else:
                flows_query = select(Flow).where(Flow.user_id == current_user.id)

            flows = [snapshot_mcp_metadata(flow) for flow in (await session.exec(flows_query)).all()]
            user_files = []
            # User-level files have no project association, so a project server
            # must never include them (PVR0754098).
            if project_id is None:
                user_files_stmt = select(UserFile).where(UserFile.user_id == current_user.id)
                user_files = [snapshot_mcp_metadata(item) for item in (await session.exec(user_files_stmt)).all()]

            legacy_flow_ids = {
                flow.id for flow in flows if flow.id and await _legacy_flow_storage_allowed(session, flow.id)
            }

        flows = await filter_mcp_flows(current_user, flows)
        user_files = await filter_visible_resources(
            current_user,
            resource_type="file",
            candidates=user_files,
            owner_extractor=lambda item: getattr(item, "user_id", None),
        )
        for flow in flows:
            if flow.id:
                try:
                    files = await _list_flow_files(storage_service, flow.id, allow_legacy=flow.id in legacy_flow_ids)
                    for file_name in files:
                        safe_filename = quote(file_name)
                        resources.append(
                            types.Resource(
                                uri=f"{base_url}/api/v1/files/download/{flow.id}/{safe_filename}",
                                name=file_name,
                                description=f"File in flow: {flow.name}",
                                mimeType=build_content_type_from_extension(file_name),
                            )
                        )
                except FileNotFoundError as e:
                    await logger.adebug(f"Error listing files for flow {flow.id}: {e}")
                    continue
        for user_file in user_files:
            stored_path = getattr(user_file, "path", "") or ""
            stored_filename = Path(stored_path).name if stored_path else user_file.name
            safe_filename = quote(stored_filename)
            if stored_filename.startswith(f"{MCP_SERVERS_FILE}_{current_user.id}"):
                # reserved file name for langflow MCP server config file(s)
                continue
            if current_auth_is_restricted_api_key() and is_mcp_credential_file(stored_filename):
                continue
            description = getattr(user_file, "provider", None) or "User file uploaded via File Manager"
            resources.append(
                types.Resource(
                    uri=f"{base_url}/api/v1/files/download/{current_user.id}/{safe_filename}",
                    name=stored_filename,
                    description=description,
                    mimeType=build_content_type_from_extension(stored_filename),
                )
            )
    except Exception as e:
        msg = f"Error in listing resources: {e!s}"
        await logger.aexception(msg)
        raise
    return resources


async def handle_read_resource(uri: str, project_id: UUID | str | None = None) -> list[ReadResourceContents]:
    """Handle resource read requests.

    Args:
        uri: The resource URI; last two path segments are the namespace (flow_id or user_id)
            and filename.
        project_id: When invoked from a project-scoped server, restricts the lookup so a
            caller cannot read resources that live outside the project.
    """
    if project_id is not None and not _has_project_resource_credential(project_id):
        msg = "Resource not found or access denied"
        raise ValueError(msg)

    try:
        # Parse the URI properly
        parsed_uri = urlparse(str(uri))
        # Path will be like /api/v1/files/download/{namespace}/{filename}
        path_parts = parsed_uri.path.split("/")
        # Remove empty strings from split
        path_parts = [p for p in path_parts if p]

        # The flow_id and filename should be the last two parts
        two = 2
        if len(path_parts) < two:
            msg = f"Invalid URI format: {uri}"
            raise ValueError(msg)

        namespace_id = path_parts[-2]
        filename = unquote(path_parts[-1])  # URL decode the filename

        # SECURITY (defense-in-depth): reject obvious traversal attempts before any
        # service call. The storage service validates as well, but failing fast here
        # keeps error logs from the storage layer off the hot path and closes the gap
        # between the MCP decode step and the storage layer for future refactors.
        if not filename or ".." in filename or "/" in filename or "\\" in filename:
            await logger.awarning(f"Rejected MCP resource read with invalid filename: {filename!r}")
            msg = "Invalid filename"
            raise ValueError(msg)

        # SECURITY: authorise the caller before reading. The storage layer alone is
        # not enough because the filesystem doesn't know about Langflow users, and
        # previously any authenticated user could request any flow_id.
        try:
            current_user = current_user_ctx.get()
        except LookupError as exc:
            msg = "Authenticated user context is required to read MCP resources"
            raise ValueError(msg) from exc

        if str(current_user.id) == str(namespace_id):
            await ensure_mcp_credential_file_access(user_id=current_user.id, names=(filename,))
        parsed_project_id = None
        if project_id is not None:
            try:
                parsed_project_id = UUID(str(project_id))
            except ValueError as exc:
                msg = "Resource not found or access denied"
                raise ValueError(msg) from exc

        flow_guard = None
        file_guard = None
        allow_legacy = False
        async with session_scope() as session:
            try:
                flow_id = UUID(namespace_id)
            except ValueError:
                flow = None
            else:
                flow_query = select(Flow).where(Flow.id == flow_id, Flow.user_id == current_user.id)
                if parsed_project_id is not None:
                    # Legacy NULL flags stay excluded, matching project tool visibility.
                    flow_query = flow_query.where(
                        Flow.folder_id == parsed_project_id,
                        Flow.mcp_enabled == True,  # noqa: E712
                    )
                flow = (await session.exec(flow_query)).first()
                if flow is not None:
                    allow_legacy = await _legacy_flow_storage_allowed(session, flow.id)

            if flow is None:
                # The namespace segment may refer to the user's own bucket (user-level
                # files uploaded via /api/v2/files) rather than a flow id.
                if str(current_user.id) != str(namespace_id):
                    msg = "Resource not found or access denied"
                    raise ValueError(msg)
                # User-level access is never in-scope for a project-scoped server.
                if project_id is not None:
                    msg = "Resource not found or access denied"
                    raise ValueError(msg)

                files = (await session.exec(select(UserFile).where(UserFile.user_id == current_user.id))).all()
                user_file = next((item for item in files if Path(item.path or item.name).name == filename), None)
                if user_file is None and current_auth_is_restricted_api_key():
                    raise HTTPException(status_code=403, detail="Resource not found or access denied")
                if user_file is not None:
                    file_guard = {"file_id": user_file.id, "file_user_id": user_file.user_id}
            else:
                flow_guard = {
                    "flow_id": flow.id,
                    "flow_user_id": flow.user_id,
                    "workspace_id": flow.workspace_id,
                    "folder_id": flow.folder_id,
                }

        if flow_guard is not None:
            await ensure_flow_permission(current_user, FlowAction.READ, **flow_guard)
        if file_guard is not None:
            await ensure_file_permission(current_user, FileAction.READ, **file_guard)

        storage_service = get_storage_service()

        # Read the file content from its typed namespace, falling back to the
        # authorized legacy location when the object predates typed storage.
        if flow is not None:
            content = await _get_flow_file(storage_service, flow.id, filename, allow_legacy=allow_legacy)
        else:
            content = await _get_file_with_legacy_fallback(
                storage_service,
                namespace=user_storage_scope(current_user.id),
                legacy_namespace=str(current_user.id),
                file_name=filename,
            )
        if not content:
            msg = f"File {filename} not found in flow {namespace_id}"
            raise ValueError(msg)

        if isinstance(content, str):
            content = content.encode()
        # The MCP SDK base64-encodes bytes for the wire, so return them as stored.
        mime_type = build_content_type_from_extension(Path(filename).suffix.lstrip("."))
        return [ReadResourceContents(content=content, mime_type=mime_type)]
    except Exception as e:
        msg = f"Error reading resource {uri}: {e!s}"
        await logger.aexception(msg)
        raise


async def handle_call_tool(
    name: str, arguments: dict, server, project_id=None, *, is_action=False
) -> list[types.TextContent]:
    """Handle tool execution requests.

    Args:
        name: Tool name
        arguments: Tool arguments
        server: MCP server instance
        project_id: Optional project ID to filter flows by project
        is_action: Whether to use action name for flow lookup
    """
    mcp_config = get_mcp_config()
    if mcp_config.enable_progress_notifications is None:
        settings_service = get_settings_service()
        mcp_config.enable_progress_notifications = settings_service.settings.mcp_server_enable_progress_notifications

    current_user = current_user_ctx.get()
    # Build execution context with request-level variables if present
    request_variables = current_request_variables_ctx.get()
    exec_context = {"request_variables": request_variables} if request_variables else None

    async def execute_tool(session):
        # The transport's user can outlive the account state read during admission.
        flow_owner_id = (
            await project_flow_owner(session, project_id, current_user.id)
            if project_id is not None
            else current_user.id
        )
        # Both the caller and, when a share admitted someone else, the project's owner.
        if project_id is not None and None in [
            await get_active_project_owner(session, account_id) for account_id in {current_user.id, flow_owner_id}
        ]:
            msg = "Project owner not found"
            raise ValueError(msg)

        # Scoping in the query, not after it: post-filtering let an unexposed flow run by
        # name and let one project win a name shared with another, silencing the second.
        flow = await get_flow_snake_case(
            name,
            flow_owner_id,
            session,
            is_action=is_action,
            project_id=project_id,
            mcp_enabled_only=project_id is not None,
        )
        if not flow:
            msg = f"Flow with name '{name}' not found"
            raise ValueError(msg)

        # Defense in depth: the query above already scopes by project.
        if project_id and flow.folder_id != project_id:
            msg = f"Flow '{name}' not found in project {project_id}"
            raise ValueError(msg)

        if current_auth_is_restricted_api_key():
            flow = snapshot_mcp_metadata(flow)
            await session.rollback()

        # Enforce execute permission (owner override + external access ceiling)
        # before running the flow. Without this an external "viewer" could run a
        # flow as a tool, escaping the deny-only access ceiling.
        flow_guard = {
            "flow_id": flow.id,
            "flow_user_id": flow.user_id,
            "workspace_id": flow.workspace_id,
            "folder_id": flow.folder_id,
        }
        try:
            await ensure_flow_permission(current_user, FlowAction.EXECUTE, **flow_guard)
        except HTTPException as exc:
            refusal = await deny_to_404_unless_readable(
                exc,
                lambda: ensure_flow_permission(current_user, FlowAction.READ, **flow_guard),
                denied_detail="You don't have permission to execute this flow.",
            )
            if refusal.status_code == status.HTTP_404_NOT_FOUND:
                # A tool the caller may not see answers exactly like a name that does not exist,
                # so an admitted caller cannot learn the project's other tool names.
                msg = f"Flow with name '{name}' not found"
                raise ValueError(msg) from None
            raise refusal from exc

        if flow_requires_hitl(flow.data or {}):
            raise RuntimeError(HITL_UNSUPPORTED_DETAIL)

        is_public_project_call = project_id is not None and authenticated_caller_ctx.get() is None
        execution_flow = flow
        execution_user = current_user
        if is_public_project_call:
            try:
                execution_flow = await _prepare_public_mcp_execution_flow(flow, request_variables)
            except CustomComponentValidationError as exc:
                await logger.awarning(f"Public MCP tool call blocked for flow {flow.id}: {exc!s}")
                msg = "This flow cannot be executed through a public MCP project."
                raise RuntimeError(msg) from exc
            execution_user = public_execution_user()

        # Process inputs
        processed_inputs = dict(arguments)

        # Initial progress notification
        if mcp_config.enable_progress_notifications and (progress_token := server.request_context.meta.progressToken):
            await server.request_context.session.send_progress_notification(
                progress_token=progress_token, progress=0.0, total=1.0
            )

        session_id = processed_inputs.pop("session_id", None) or str(uuid4())
        if is_public_project_call:
            namespace = _public_mcp_session_namespace(server, project_id, flow.id)
            session_id = scope_session_to_namespace(session_id, namespace) or namespace
        input_value = processed_inputs.pop("input_value", "")
        tweaks = get_flow_input_tweaks(execution_flow, processed_inputs) if processed_inputs else None
        input_request = SimplifiedAPIRequest(
            input_value=input_value,
            session_id=session_id,
            tweaks=tweaks or None,
        )

        async def send_progress_updates(progress_token):
            try:
                progress = 0.0
                while True:
                    await server.request_context.session.send_progress_notification(
                        progress_token=progress_token, progress=min(0.9, progress), total=1.0
                    )
                    progress += 0.1
                    await asyncio.sleep(1.0)
            except asyncio.CancelledError:
                if mcp_config.enable_progress_notifications:
                    await server.request_context.session.send_progress_notification(
                        progress_token=progress_token, progress=1.0, total=1.0
                    )
                raise

        collected_results = []
        try:
            progress_task = None
            if mcp_config.enable_progress_notifications and server.request_context.meta.progressToken:
                progress_task = asyncio.create_task(send_progress_updates(server.request_context.meta.progressToken))

            try:
                # Scope the run to the serving end-user identity exactly as /run and
                # /workflows do: the MCP SDK dispatch has no live request on the call
                # chain, so replay the endpoint-captured headers through a minimal shim
                # (resolve_serving_scope only needs ``headers.get``). None -> feature off
                # / no request -> scoping skipped, byte-for-byte the prior behavior.
                req_headers = current_request_headers_ctx.get()
                http_request_shim = SimpleNamespace(headers=req_headers) if req_headers is not None else None
                try:
                    with execution_protocol("mcp"):
                        result = await simple_run_flow(
                            flow=execution_flow,
                            input_request=input_request,
                            stream=False,
                            api_key_user=execution_user,
                            context=exec_context,
                            expose_error_details=caller_owns_resource(flow.user_id),
                            http_request=http_request_shim,
                            # Both MCP families are owner-only: their admission never
                            # admits a delegated caller, so an explicit connection
                            # share must not resolve either.
                            execution_family=(FAMILY_MCP_PROJECTS if project_id is not None else FAMILY_LEGACY_MCP),
                            # A project transport authenticated with auth_type=none has
                            # nobody at the keyboard: it already executes under the
                            # anonymous principal (which resolves no user connection at
                            # all), and marking it non-interactive keeps that explicit.
                            interactive=not is_public_project_call,
                        )
                    # Process all outputs and messages, ensuring no duplicates
                    processed_texts = set()

                    def add_result(text: str):
                        if text not in processed_texts:
                            processed_texts.add(text)
                            collected_results.append(types.TextContent(type="text", text=text))

                    for run_output in result.outputs:
                        for component_output in run_output.outputs:
                            # Handle messages
                            for msg in component_output.messages or []:
                                add_result(msg.message)
                            # Handle results
                            for value in (component_output.results or {}).values():
                                if isinstance(value, Message):
                                    add_result(value.get_text())
                                else:
                                    add_result(str(value))
                # Raise rather than return the message as content: an MCP client cannot
                # tell a failure from an answer unless the response carries isError.
                except CustomComponentValidationError as exc:
                    logger.warning(f"MCP tool call blocked for flow {flow.id}: {exc!s}")
                    msg = f"Flow build blocked for the {flow.name} tool. Error: {exc!s}"
                    raise RuntimeError(msg) from exc
                except Exception as exc:
                    msg = f"Error Executing the {flow.name} tool. Error: {exc!s}"
                    raise RuntimeError(msg) from exc

                return collected_results
            finally:
                if progress_task:
                    progress_task.cancel()
                    await asyncio.gather(progress_task, return_exceptions=True)

        except Exception:
            if mcp_config.enable_progress_notifications and (
                progress_token := server.request_context.meta.progressToken
            ):
                await server.request_context.session.send_progress_notification(
                    progress_token=progress_token, progress=1.0, total=1.0
                )
            raise

    # Over the SSE transport the POST that carries a call answers before the call runs, in the task
    # of the stream. So the call holds a place of its own among the changes a migration pause waits
    # for, and is refused when the pause came first.
    async with write_admission("task", name="mcp_tool_call", caller_id=authenticated_caller_ctx.get()) as refusal:
        if refusal is not None:
            raise RuntimeError(refusal)
        try:
            return await with_db_session(execute_tool)
        except Exception as e:
            msg = f"Error executing tool {name}: {e!s}"
            await logger.aexception(msg)
            raise


async def _collect_tools(
    project_id: UUID | None = None, *, mcp_enabled_only: bool = False
) -> tuple[list[types.Tool], list[dict[str, str]]]:
    """Build the tool list for MCP, returning the flows that could not be built alongside it.

    Args:
        project_id: Optional project ID to filter tools by project
        mcp_enabled_only: Whether to filter for MCP-enabled flows only

    Returns:
        The tools that built successfully and one entry per flow dropped from the list.
    """
    tools: list[types.Tool] = []
    excluded: list[dict[str, str]] = []
    flow_owner_id: UUID | None = None
    try:
        # SECURITY: tools returned from the global server previously included every
        # user's flows (PVR0754098). Always scope to the authenticated caller.
        try:
            current_user = current_user_ctx.get()
        except LookupError:
            current_user = None

        async with session_scope() as session:
            # Build query based on parameters
            if project_id:
                # SECURITY (defense-in-depth): Filter by both folder_id AND the project owner.
                # verify_project_auth_conditional already admits only the owner, or (with a
                # cross-user authorization plugin) a caller that may run one of its flows;
                # the owner filter keeps another account's rows in the folder out either way.
                if current_user is None:
                    await logger.awarning(
                        "handle_list_tools called with project_id but no current user; returning empty list"
                    )
                    return tools, excluded
                # Ordered for the same reason the call path is: build_mcp_tool_name_map
                # hands the bare name to the first flow it sees and the _1 suffix to the
                # next, so without an order that can flip between a list and a call.
                flow_owner_id = await project_flow_owner(session, project_id, current_user.id)
                flows_query = (
                    select(Flow)
                    .where(
                        Flow.folder_id == project_id,
                        Flow.user_id == flow_owner_id,
                        Flow.is_component == False,  # noqa: E712
                    )
                    .order_by(Flow.id)
                )
                if mcp_enabled_only:
                    flows_query = flows_query.where(Flow.mcp_enabled == True)  # noqa: E712
            elif current_user is not None:
                # Global server: scope to the calling user only.
                flows_query = (
                    select(Flow)
                    .where(Flow.user_id == current_user.id, Flow.is_component == False)  # noqa: E712
                    .order_by(Flow.id)
                )
            else:
                await logger.awarning(
                    "handle_list_tools called without a current user and no project_id; returning empty list"
                )
                return tools, excluded

            flows = [snapshot_mcp_metadata(flow) for flow in (await session.exec(flows_query)).all()]

        # The same map the call path resolves against, so a name cannot be published
        # here and refused there. A flow dropped below still holds its name: the call
        # path cannot know which tools failed to build, and a name that shifted
        # because a neighbour was dropped would put the two halves back out of step.
        name_map = build_mcp_tool_name_map(
            [flow for flow in flows if flow.user_id is not None],
            is_action=bool(project_id),
        )
        # Someone else's project is reached through flows the caller may run, so list those.
        act = FlowAction.EXECUTE if project_id and flow_owner_id != current_user.id else FlowAction.READ
        visible = await filter_mcp_flows(current_user, list(name_map.values()), act=act)
        visible_ids = {flow.id for flow in visible}
        for name, flow in name_map.items():
            if flow.id not in visible_ids:
                continue
            if project_id:
                description = flow.action_description or (
                    flow.description if flow.description else f"Tool generated from flow: {name}"
                )
            else:
                description = (
                    f"{flow.id}: {flow.description}" if flow.description else f"Tool generated from flow: {name}"
                )

            try:
                tool = types.Tool(
                    name=name,
                    description=description,
                    inputSchema=json_schema_from_flow(flow),
                )
                tools.append(tool)
            except Exception as e:  # noqa: BLE001
                # Type only: the project endpoint answers end users on the serving plane, and a raw
                # exception string carries paths, SQL and component internals. The full
                # message stays in the error log below, where only the operator reads it.
                excluded.append({"flow_id": str(flow.id), "tool_name": name, "reason": type(e).__name__})
                await logger.aerror(f"Flow excluded from MCP tool list -- {name} ({flow.id}): {e!s}")
                continue

        # A project that answers 200 with an empty list reads as "no tools configured".
        # If every flow was dropped, say so instead of letting the deploy look healthy.
        # Scoped to the project endpoint: the global server is the editor-plane surface,
        # where an empty list is a normal state and raising would be a UI regression.
        if project_id and excluded and not tools:
            raise RuntimeError(_format_excluded(excluded))
    except Exception as e:
        msg = f"Error in listing tools: {e!s}"
        await logger.aexception(msg)
        raise
    return tools, excluded


def _format_excluded(excluded: list[dict[str, str]]) -> str:
    details = "; ".join(f"{item['tool_name']} ({item['flow_id']}): {item['reason']}" for item in excluded)
    return f"No MCP tools could be built. Excluded flows: {details}"


async def handle_list_tools(project_id: UUID | None = None, *, mcp_enabled_only: bool = False) -> list[types.Tool]:
    """Handle listing tools for MCP.

    Args:
        project_id: Optional project ID to filter tools by project
        mcp_enabled_only: Whether to filter for MCP-enabled flows only
    """
    tools, _ = await _collect_tools(project_id, mcp_enabled_only=mcp_enabled_only)
    return tools


async def handle_list_tools_result(
    project_id: UUID | None = None, *, mcp_enabled_only: bool = False
) -> types.ListToolsResult:
    """Handle listing tools for a project, reporting any flow that had to be dropped.

    Returning only the surviving tools reads as a complete list, so an operator cannot tell
    that a tool went missing and the sole trace is a server-side log line. Partial failures
    ride along in ``_meta`` because the tool array itself must stay callable-only.
    """
    tools, excluded = await _collect_tools(project_id, mcp_enabled_only=mcp_enabled_only)
    result = types.ListToolsResult(tools=tools)
    if excluded:
        # Assigned rather than passed to the constructor: the field is aliased to `_meta`
        # and the model has no populate_by_name, so `meta=` lands as an extra field.
        result.meta = {EXCLUDED_FLOWS_META_KEY: excluded}
    return result
