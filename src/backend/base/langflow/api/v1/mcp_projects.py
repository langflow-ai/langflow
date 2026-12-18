import asyncio
import json
import os
import platform
import re
from asyncio.subprocess import create_subprocess_exec
from collections.abc import Awaitable, Callable, Sequence
from contextvars import ContextVar
from datetime import datetime, timezone
from ipaddress import ip_address
from pathlib import Path
from subprocess import CalledProcessError
from typing import Annotated, Any, cast
from uuid import UUID

import anyio
from anyio import BrokenResourceError
from anyio.abc import TaskGroup, TaskStatus
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse
from lfx.base.mcp.util import project_mcp_server_name, sanitize_mcp_name
from lfx.base.mcp.uvx import mcp_sdk_constraint_args
from lfx.log import logger
from lfx.services.deps import get_settings_service, session_scope
from lfx.services.mcp_composer.service import (
    COMPOSER_BACKEND_AUTH_HEADER,
    MCPComposerError,
    MCPComposerService,
)
from lfx.services.schema import ServiceType
from mcp import types
from mcp.server import NotificationOptions, Server
from mcp.server.sse import SseServerTransport
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from sqlalchemy.orm import selectinload
from sqlmodel import select

from langflow.api.utils import (
    CurrentActiveMCPUser,
    extract_global_variables_from_headers,
    raise_error_if_astra_cloud_env,
)
from langflow.api.utils.mcp import (
    auto_configure_starter_projects_mcp,
    communicate_or_kill,
    get_composer_streamable_http_url,
    get_project_local_sse_url,
    get_project_local_streamable_http_url,
    get_project_sse_url,
    get_project_streamable_http_url,
    get_url_by_os,
    project_mcp_server_name_candidates,
)
from langflow.api.v1.auth_helpers import get_default_project_auth_settings, handle_auth_settings_update
from langflow.api.v1.mcp import ResponseNoOp, _bind_mcp_transport_user
from langflow.api.v1.mcp_utils import (
    authenticated_caller_ctx,
    bind_mcp_operation_context,
    composer_authenticated_project_ctx,
    current_request_headers_ctx,
    current_request_variables_ctx,
    current_user_ctx,
    ensure_project_reachable,
    filter_mcp_flows,
    get_active_project_owner,
    handle_call_tool,
    handle_list_resources,
    handle_list_tools_result,
    handle_mcp_errors,
    handle_read_resource,
    project_flow_owner,
    protect_mcp_operation_handlers,
    raise_if_mcp_server_disabled,
    raise_if_sse_disabled,
    snapshot_mcp_metadata,
)
from langflow.api.v1.schemas import (
    AuthSettings,
    ComposerUrlResponse,
    MCPInstallRequest,
    MCPProjectResponse,
    MCPProjectUpdateRequest,
    MCPSettings,
)
from langflow.schema.project_auth import stored_project_auth_type
from langflow.services.audit import vocabulary as audit_vocab
from langflow.services.audit.operations import (
    audited_permission,
    audited_route,
    stage_flow_succeeded,
    stage_project_succeeded,
)
from langflow.services.audit.represented import bind_represented_identity
from langflow.services.auth.constants import AUTO_LOGIN_ERROR, AUTO_LOGIN_WARNING
from langflow.services.auth.context import (
    AUTH_METHOD_AUTO_LOGIN,
    AuthCredentialContext,
    clear_current_auth_context,
    get_current_auth_context,
    set_current_auth_context,
)
from langflow.services.auth.mcp_encryption import decrypt_auth_settings, encrypt_auth_settings
from langflow.services.auth.utils import set_authenticated_telemetry_user
from langflow.services.authorization import ProjectAction, ensure_project_permission
from langflow.services.authorization.access_ceiling import clear_current_external_access_context
from langflow.services.database.models import Flow, Folder
from langflow.services.database.models.api_key.crud import authenticate_api_key, create_api_key
from langflow.services.database.models.api_key.model import ApiKeyCreate
from langflow.services.database.models.api_key.policy import ApiKeyIssuanceDeniedError
from langflow.services.database.models.user.crud import get_user_by_username
from langflow.services.database.models.user.model import User
from langflow.services.deps import get_service
from langflow.services.rate_limit.service import get_last_forwarded_for_hop

# Constants
ALL_INTERFACES_HOST = "0.0.0.0"  # noqa: S104
_PROJECT_URL_ID_PATTERN = re.compile(r"/api/v1/mcp/project/([0-9a-fA-F-]{36})")

router = APIRouter(prefix="/mcp/project", tags=["mcp_projects"])


def _transport_auth_type(project: Folder) -> str | None:
    auth_type = stored_project_auth_type(project.auth_settings)
    if auth_type not in {None, "none", "apikey", "oauth"}:
        raise HTTPException(status_code=403, detail="Unsupported project authentication mode")
    return auth_type


async def verify_project_auth(
    project_id: UUID,
    query_param: str | None,
    header_param: str | None,
    composer_backend_token: str | None = None,
) -> User:
    """MCP-specific user authentication that allows fallback to username lookup when not using API key auth.

    This function provides authentication for MCP endpoints when using MCP Composer and no API key is provided,
    or checks if the API key is valid.
    """
    # Mirror the service.py auth entrypoints: reset request-local credential metadata at entry so a
    # later branch (e.g. the composer-token fast path) never inherits stale context from a prior call.
    clear_current_auth_context()
    authenticated_caller_ctx.set(None)
    composer_authenticated_project_ctx.set(None)
    # Defensive invariant: drop any stale external access ceiling so it can't carry into MCP project auth.
    clear_current_external_access_context()

    settings_service = get_settings_service()

    # Resolve project authentication policy before API-key authentication opens
    # its owned transaction. Keep only scalar values after this scope exits.
    async with session_scope() as db:
        project = (await db.exec(select(Folder).where(Folder.id == project_id))).first()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        project_user_id = project.user_id
        project_auth_type = _transport_auth_type(project)

    if project_auth_type == "oauth" and composer_backend_token:
        mcp_composer_service: MCPComposerService = cast(
            MCPComposerService, get_service(ServiceType.MCP_COMPOSER_SERVICE)
        )
        if mcp_composer_service.validate_backend_auth_token(str(project_id), composer_backend_token):
            if project_user_id:
                async with session_scope() as db:
                    project_user = await get_active_project_owner(db, project_user_id)
                    if project_user:
                        # Composer authenticates the OAuth hop without establishing the owner's identity.
                        composer_authenticated_project_ctx.set(project_id)
                        return project_user
            raise HTTPException(status_code=404, detail="Project owner not found")

    api_key = query_param or header_param
    # A public project uses its owner as the execution principal for a keyless request.
    if project_auth_type == "none" and not api_key:
        if project_user_id:
            async with session_scope() as db:
                project_user = await get_active_project_owner(db, project_user_id)
                if project_user:
                    return project_user
        raise HTTPException(status_code=404, detail="Project owner not found")

    # OAuth projects must present a valid API key at the Langflow transport endpoint: network-level
    # trust (loopback / same-host proxy) is unsafe because it cannot distinguish the local MCP
    # Composer subprocess from another loopback peer behind a reverse proxy or sidecar. The
    # composer-to-Langflow hop should be authenticated explicitly once mcp-composer can forward
    # a project-scoped backend credential; until then, direct backend access requires a key.
    requires_api_key = (project_auth_type is None and not settings_service.auth_settings.AUTO_LOGIN) or (
        project_auth_type in {"apikey", "oauth"}
    )

    # A presented API key is always honoured, even when policy would not have demanded one.
    # Under MCP Composer with a default project and AUTO_LOGIN=true, ``requires_api_key`` is
    # False; without this, a key minted by ``/install`` would be ignored and the caller would
    # fall through to the (now-rejecting) superuser fallback. Callers presenting NO credential
    # still reach ``_superuser_fallback`` and get 403 AUTO_LOGIN_ERROR.
    if requires_api_key or api_key:
        if not api_key:
            if project_auth_type == "oauth":
                detail = (
                    "This project is configured for OAuth authentication, but the MCP transport endpoint "
                    "currently requires a valid x-api-key header or query parameter for backend access. "
                    "Credential forwarding from MCP Composer is not yet available; use an API key in the "
                    "meantime."
                )
            else:
                detail = "API key required for this project. Provide x-api-key header or query parameter."
            raise HTTPException(
                status_code=401,
                detail=detail,
            )

        # Validate the API key
        api_key_result = await authenticate_api_key(api_key)
        if not api_key_result:
            raise HTTPException(status_code=401, detail="Invalid API key")
        user = api_key_result.user

        # The credential context goes first: the reachability check below may consult the
        # authorization plugin, which reads it for API-key scopes.
        set_current_auth_context(AuthCredentialContext.from_api_key_result(api_key_result))
        await ensure_project_reachable(user, project_id, project_user_id)

        set_authenticated_telemetry_user(user)
        authenticated_caller_ctx.set(user.id)
        return user

    return await _superuser_fallback(settings_service)


async def _superuser_fallback(settings_service) -> User:
    """Resolve the configured superuser for unauthenticated MCP paths that allow fallback."""
    # AUTO_LOGIN parity with the non-MCP entrypoints (``_api_key_security_impl``,
    # ``ws_api_key_security``, ``authenticate_with_credentials``): AUTO_LOGIN alone is not
    # a credential. Only an explicit ``skip_auth_auto_login`` opt-in may resolve a caller
    # that presented no API key and no token to the instance superuser.
    if not settings_service.auth_settings.skip_auth_auto_login:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=AUTO_LOGIN_ERROR,
        )
    if not settings_service.auth_settings.SUPERUSER:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing superuser username in auth settings",
        )
    async with session_scope() as db:
        result = await get_user_by_username(db, settings_service.auth_settings.SUPERUSER)
    if result:
        logger.warning(AUTO_LOGIN_WARNING)
        set_current_auth_context(AuthCredentialContext(method=AUTH_METHOD_AUTO_LOGIN))
        # Auto-login means the deployment has no authentication boundary at all, so the
        # caller is this principal by the instance's own definition. A project that opted
        # into auth_type="none" is a different case and returns above without a caller.
        authenticated_caller_ctx.set(result.id)
        return result
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Invalid user",
    )


# Smart authentication dependency that chooses method based on project settings
async def verify_project_auth_conditional(
    project_id: UUID,
    request: Request,
) -> User:
    """Choose authentication method based on project settings.

    - MCP Composer enabled + API key auth: Only allow API keys
    - All other cases: Use standard MCP auth (JWT + API keys)
    """
    # Extract token
    token: str | None = None
    auth_header = request.headers.get("authorization")
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header[7:]

    # Extract API keys
    api_key_query_value = request.query_params.get("x-api-key")
    api_key_header_value = request.headers.get("x-api-key")
    composer_backend_token = request.headers.get(COMPOSER_BACKEND_AUTH_HEADER)

    # The composer path performs its own short project-policy read before auth.
    if get_settings_service().settings.mcp_composer_enabled:
        user = await verify_project_auth(
            project_id,
            api_key_query_value,
            api_key_header_value,
            composer_backend_token,
        )
        bind_represented_identity(request)
        return user

    # Preserve the existing not-found-before-auth behavior, but close this read
    # scope before API-key authentication opens its owned transaction.
    async with session_scope() as session:
        project = (await session.exec(select(Folder).where(Folder.id == project_id))).first()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        project_user_id = project.user_id
        project_auth_type = _transport_auth_type(project)

    # For all other cases, use standard MCP authentication (allows JWT + API keys).
    # This session has not executed a query before API-key authentication.
    from langflow.services.auth.utils import get_current_user_mcp

    clear_current_auth_context()
    async with session_scope() as session:
        user = await get_current_user_mcp(
            request=request,
            token=token or "",
            query_param=api_key_query_value,
            header_param=api_key_header_value,
            db=session,
        )

    await ensure_project_reachable(user, project_id, project_user_id)

    if project_auth_type == "apikey":
        credential = get_current_auth_context()
        if credential is None or credential.method == AUTH_METHOD_AUTO_LOGIN:
            raise HTTPException(status_code=401, detail="Credentials required for this project")

    authenticated_caller_ctx.set(user.id)
    return user


# Create project-specific context variable
current_project_ctx: ContextVar[UUID | None] = ContextVar("current_project_ctx", default=None)

# Mapping of project-specific SSE transports
project_sse_transports: dict[str, SseServerTransport] = {}


def get_project_sse(project_id: UUID | None) -> SseServerTransport:
    """Get or create an SSE transport for a specific project."""
    if not project_id:
        raise HTTPException(status_code=400, detail="Project ID is required to start MCP server")

    project_id_str = str(project_id)
    if project_id_str not in project_sse_transports:
        project_sse_transports[project_id_str] = SseServerTransport(f"/api/v1/mcp/project/{project_id_str}/")
    return project_sse_transports[project_id_str]


async def _build_project_tools_response(
    project_id: UUID,
    current_user: CurrentActiveMCPUser,
    *,
    mcp_enabled: bool,
) -> MCPProjectResponse:
    """Return tool metadata for a project."""
    tools: list[MCPSettings] = []
    server_name: str | None = None
    try:
        async with session_scope() as session:
            # Fetch the project first to verify it exists and belongs to the current user
            project = (
                await session.exec(select(Folder).where(Folder.id == project_id, Folder.user_id == current_user.id))
            ).first()

            if not project:
                raise HTTPException(status_code=404, detail="Project not found")

            # Sent to clients so they show the backend's name, instead of each client
            # deriving its own and disagreeing about non-Latin names.
            server_name = project_mcp_server_name(project.name)

            # Query flows in the project
            flows_query = select(Flow).where(Flow.folder_id == project_id, Flow.is_component == False)  # noqa: E712

            # Optionally filter for MCP-enabled flows only
            if mcp_enabled:
                flows_query = flows_query.where(Flow.mcp_enabled == True)  # noqa: E712

            project = snapshot_mcp_metadata(project)
            flows = [snapshot_mcp_metadata(flow) for flow in (await session.exec(flows_query)).all()]

        await ensure_project_permission(
            current_user,
            ProjectAction.READ,
            project_id=project.id,
            project_user_id=project.user_id,
            workspace_id=project.workspace_id,
        )

        flows = await filter_mcp_flows(current_user, flows)

        for flow in flows:
            if flow.user_id is None:
                continue

            # Format the flow name according to MCP conventions (snake_case)
            flow_name = sanitize_mcp_name(flow.name)

            # Use action_name and action_description if available, otherwise use defaults
            name = sanitize_mcp_name(flow.action_name) if flow.action_name else flow_name
            description = flow.action_description or (
                flow.description if flow.description else f"Tool generated from flow: {flow_name}"
            )
            try:
                tool = MCPSettings(
                    id=flow.id,
                    action_name=name,
                    action_description=description,
                    mcp_enabled=flow.mcp_enabled,
                    # inputSchema=json_schema_from_flow(flow),
                    name=flow.name,
                    description=flow.description,
                )
                tools.append(tool)
            except Exception as e:  # noqa: BLE001
                msg = f"Error in listing project tools: {e!s} from flow: {name}"
                await logger.awarning(msg)
                continue

        # Get project-level auth settings but mask sensitive fields for security
        auth_settings = None
        if project.auth_settings is not None:
            # Decrypt to get the settings structure
            decrypted_settings = decrypt_auth_settings(project.auth_settings)
            if decrypted_settings is not None:
                # Mask sensitive fields before sending to frontend
                masked_settings = decrypted_settings.copy()
                masked_settings["auth_type"] = stored_project_auth_type(decrypted_settings)
                if masked_settings.get("oauth_client_secret"):
                    masked_settings["oauth_client_secret"] = "*******"  # noqa: S105
                if masked_settings.get("api_key"):
                    masked_settings["api_key"] = "*******"
                auth_settings = AuthSettings(**masked_settings)

    except HTTPException:
        # A missing project is a 404, not a 500
        raise
    except Exception as e:
        msg = f"Error listing project tools: {e!s}"
        await logger.aexception(msg)
        raise HTTPException(status_code=500, detail=str(e)) from e

    return MCPProjectResponse(tools=tools, auth_settings=auth_settings, server_name=server_name)


@router.get("/{project_id}")
async def list_project_tools(
    project_id: UUID,
    current_user: CurrentActiveMCPUser,
    *,
    mcp_enabled: bool = True,
) -> Response:
    """List project MCP tools."""
    metadata = await _build_project_tools_response(project_id, current_user, mcp_enabled=mcp_enabled)
    return JSONResponse(content=metadata.model_dump(mode="json"))


# The transport routes below list the server flag guard first. Route dependencies run before
# project lookup and authentication, so with the MCP server off every transport path answers
# 404 to any caller, whether or not the project exists. The project settings routes in this
# router are plain REST endpoints for the UI and are not governed by the flag.

########################################################
# legacy SSE transport routes
########################################################


@router.head(
    "/{project_id}/sse",
    response_class=HTMLResponse,
    dependencies=[
        Depends(raise_if_mcp_server_disabled),
        Depends(raise_error_if_astra_cloud_env),
        Depends(raise_if_sse_disabled),
    ],
    include_in_schema=False,
)
async def im_alive(project_id: str):  # noqa: ARG001
    return Response()


@router.get(
    "/{project_id}/sse",
    response_class=HTMLResponse,
    dependencies=[
        Depends(raise_if_mcp_server_disabled),
        Depends(raise_error_if_astra_cloud_env),
        Depends(raise_if_sse_disabled),
    ],
    include_in_schema=False,
)
async def handle_project_sse(
    project_id: UUID,
    request: Request,
    current_user: Annotated[User, Depends(verify_project_auth_conditional)],
):
    """Handle SSE connections for a specific project."""
    async with session_scope() as session:
        # The same owner scope tools/list uses: the caller's own, or the project owner's
        # when auth admitted a non-owner through a cross-user authorization plugin.
        owner_id = await project_flow_owner(session, project_id, current_user.id)
        project = (
            await session.exec(select(Folder).where(Folder.id == project_id, Folder.user_id == owner_id))
        ).first()

    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    sse = get_project_sse(project_id)
    project_server = get_project_mcp_server(project_id)
    await logger.adebug("Project MCP server name: %s", project_server.server.name)

    user_token = current_user_ctx.set(current_user)
    project_token = current_project_ctx.set(project_id)
    variables = extract_global_variables_from_headers(request.headers, include_auth_headers=True)
    req_vars_token = current_request_variables_ctx.set(variables or None)
    _bind_mcp_transport_user(request, current_user)
    bind_mcp_operation_context(
        request,
        current_user,
        caller_user_id=authenticated_caller_ctx.get(),
        composer_project_id=composer_authenticated_project_ctx.get(),
    )

    try:
        async with sse.connect_sse(request.scope, request.receive, request._send) as streams:  # noqa: SLF001
            try:
                await logger.adebug("Starting SSE connection for project %s", project_id)

                notification_options = NotificationOptions(
                    prompts_changed=True, resources_changed=True, tools_changed=True
                )
                init_options = project_server.server.create_initialization_options(notification_options)

                try:
                    await project_server.server.run(streams[0], streams[1], init_options)
                except Exception:  # noqa: BLE001
                    await logger.aexception("Error in project MCP")
            except BrokenResourceError:
                await logger.ainfo("Client disconnected from project SSE connection")
            except asyncio.CancelledError:
                await logger.ainfo("Project SSE connection was cancelled")
                raise
            except Exception:
                await logger.aexception("Error in project MCP")
                raise
    finally:
        current_user_ctx.reset(user_token)
        current_project_ctx.reset(project_token)
        current_request_variables_ctx.reset(req_vars_token)

    return ResponseNoOp(status_code=200)


async def _handle_project_sse_messages(
    project_id: UUID,
    request: Request,
    current_user: User,
):
    """Handle POST messages for a project-specific MCP server using SSE transport."""
    user_token = current_user_ctx.set(current_user)
    project_token = current_project_ctx.set(project_id)
    variables = extract_global_variables_from_headers(request.headers, include_auth_headers=True)
    req_vars_token = current_request_variables_ctx.set(variables or None)
    _bind_mcp_transport_user(request, current_user)
    bind_mcp_operation_context(
        request,
        current_user,
        caller_user_id=authenticated_caller_ctx.get(),
        composer_project_id=composer_authenticated_project_ctx.get(),
    )

    try:
        sse = get_project_sse(project_id)
        await sse.handle_post_message(request.scope, request.receive, request._send)  # noqa: SLF001
    except BrokenResourceError as e:
        await logger.ainfo("Project MCP Server disconnected for project %s", project_id)
        raise HTTPException(status_code=404, detail=f"Project MCP Server disconnected, error: {e}") from e
    finally:
        current_user_ctx.reset(user_token)
        current_project_ctx.reset(project_token)
        current_request_variables_ctx.reset(req_vars_token)


@router.post(
    "/{project_id}",
    dependencies=[
        Depends(raise_if_mcp_server_disabled),
        Depends(raise_error_if_astra_cloud_env),
        Depends(raise_if_sse_disabled),
    ],
    include_in_schema=False,
)
@router.post(
    "/{project_id}/",
    dependencies=[
        Depends(raise_if_mcp_server_disabled),
        Depends(raise_error_if_astra_cloud_env),
        Depends(raise_if_sse_disabled),
    ],
    include_in_schema=False,
)
async def handle_project_messages(
    project_id: UUID,
    request: Request,
    current_user: Annotated[User, Depends(verify_project_auth_conditional)],
):
    """Handle POST messages for a project-specific MCP server."""
    return await _handle_project_sse_messages(project_id, request, current_user)


########################################################
# Streamable HTTP transport routes
########################################################


@router.head(
    "/{project_id}/streamable",
    dependencies=[Depends(raise_if_mcp_server_disabled)],
    include_in_schema=False,
)
async def streamable_health(project_id: UUID):  # noqa: ARG001
    return Response()


async def _dispatch_project_streamable_http(
    project_id: UUID,
    request: Request,
    current_user: User,
) -> Response:
    """Common handler for project-specific Streamable HTTP requests."""
    # Lazily initialize the project's Streamable HTTP manager
    # to pick up new projects as they are created.
    project_server = get_project_mcp_server(project_id)
    await project_server.ensure_session_manager_running()

    user_token = current_user_ctx.set(current_user)
    project_token = current_project_ctx.set(project_id)
    variables = extract_global_variables_from_headers(request.headers, include_auth_headers=True)
    request_vars_token = current_request_variables_ctx.set(variables or None)
    # Carry the raw request headers into the deep tool dispatch so an MCP-triggered run
    # scopes to the serving end-user identity (resolve_serving_scope) like /run does.
    request_headers_token = current_request_headers_ctx.set(request.headers)
    _bind_mcp_transport_user(request, current_user)
    bind_mcp_operation_context(
        request,
        current_user,
        caller_user_id=authenticated_caller_ctx.get(),
        composer_project_id=composer_authenticated_project_ctx.get(),
    )

    try:
        await project_server.session_manager.handle_request(request.scope, request.receive, request._send)  # noqa: SLF001
    except HTTPException:
        raise
    except Exception as exc:
        await logger.aexception(f"Error handling Streamable HTTP request for project {project_id}: {exc!s}")
        raise HTTPException(status_code=500, detail="Internal server error in project MCP transport") from exc
    finally:
        current_request_headers_ctx.reset(request_headers_token)
        current_request_variables_ctx.reset(request_vars_token)
        current_project_ctx.reset(project_token)
        current_user_ctx.reset(user_token)

    return ResponseNoOp(status_code=200)


streamable_http_route_config: dict[str, Any] = {
    "methods": ["GET", "POST", "DELETE"],
    "response_class": ResponseNoOp,
    "dependencies": [Depends(raise_if_mcp_server_disabled)],
    "include_in_schema": False,
}


@router.api_route("/{project_id}/streamable", **streamable_http_route_config)
@router.api_route("/{project_id}/streamable/", **streamable_http_route_config)
async def handle_project_streamable_http(
    project_id: UUID,
    request: Request,
    current_user: Annotated[User, Depends(verify_project_auth_conditional)],
):
    """Handle Streamable HTTP connections for a specific project."""
    return await _dispatch_project_streamable_http(project_id, request, current_user)


@router.patch("/{project_id}", status_code=200)
@audited_route(
    resource_type=audit_vocab.AuditResourceType.PROJECT,
    action=audit_vocab.PROJECT_WRITE,
    operation=audit_vocab.AuditOperation.PATCH,
    resource_id_param="project_id",
    session_param=None,
    user_param="current_user",
    authorized=False,
)
async def update_project_mcp_settings(
    project_id: UUID,
    request: MCPProjectUpdateRequest,
    current_user: CurrentActiveMCPUser,
):
    """Update the MCP settings of all flows in a project and project-level auth settings.

    On MCP Composer failure, this endpoint should return with a 200 status code and an error message in
    the body of the response to display to the user.
    """
    try:
        async with session_scope() as session:
            # Fetch the project first to verify it exists and belongs to the current user
            project = (
                await session.exec(
                    select(Folder)
                    .options(selectinload(Folder.flows))
                    .where(Folder.id == project_id, Folder.user_id == current_user.id)
                )
            ).first()

            if not project:
                raise HTTPException(status_code=404, detail="Project not found")

            # Mutating flow MCP exposure + project MCP auth settings is a project
            # WRITE: enforce so the external access ceiling (e.g. a "viewer")
            # cannot change MCP settings. The owner with no ceiling fast-paths via
            # owner-override; behavior is unchanged when the feature is off.
            await audited_permission(
                ensure_project_permission(
                    current_user,
                    ProjectAction.WRITE,
                    project_id=project_id,
                    project_user_id=project.user_id,
                    workspace_id=project.workspace_id,
                ),
                resource_name=project.name,
            )

            # Track if MCP Composer needs to be started or stopped
            should_handle_mcp_composer = False
            should_start_composer = False
            should_stop_composer = False
            new_auth_type: str | None = None
            auth_settings_updated = False

            # Store original auth settings in case we need to rollback
            original_auth_settings = project.auth_settings

            # Update project-level auth settings with encryption
            if "auth_settings" in request.model_fields_set and request.auth_settings is not None:
                auth_result = handle_auth_settings_update(
                    existing_project=project,
                    new_auth_settings=request.auth_settings,
                )

                should_handle_mcp_composer = auth_result["should_handle_composer"]
                should_start_composer = auth_result["should_start_composer"]
                should_stop_composer = auth_result["should_stop_composer"]
                new_auth_type = auth_result["new_auth_type"]
                auth_settings_updated = True

            # Query flows in the project
            flows = (await session.exec(select(Flow).where(Flow.folder_id == project_id))).all()
            flows_to_update = {x.id: x for x in request.settings}

            updated_flows = []
            for flow in flows:
                if flow.user_id is None or flow.user_id != current_user.id:
                    continue

                if flow.id in flows_to_update:
                    settings_to_update = flows_to_update[flow.id]
                    flow.mcp_enabled = settings_to_update.mcp_enabled
                    flow.action_name = settings_to_update.action_name
                    flow.action_description = settings_to_update.action_description
                    flow.updated_at = datetime.now(timezone.utc)
                    session.add(flow)
                    updated_flows.append(flow)

            await session.flush()

            for flow in updated_flows:
                await stage_flow_succeeded(
                    session,
                    action=audit_vocab.FLOW_WRITE,
                    operation=audit_vocab.AuditOperation.PATCH,
                    flow_id=flow.id,
                    flow_name=flow.name,
                    written_fields=["mcp_enabled", "action_name", "action_description"],
                )
            if auth_settings_updated:
                # The Project details contract has no field for auth settings, so the
                # event records the write itself: who changed this project, and when.
                await stage_project_succeeded(
                    session,
                    action=audit_vocab.PROJECT_WRITE,
                    operation=audit_vocab.AuditOperation.PATCH,
                    project_id=project.id,
                    project_name=project.name,
                )

            response: dict[str, Any] = {
                "message": f"Updated MCP settings for {len(updated_flows)} flows and project auth settings"
            }

            # Handle MCP Composer start/stop before committing auth settings
            if should_handle_mcp_composer:
                # Get MCP Composer service once for all branches
                mcp_composer_service: MCPComposerService = cast(
                    MCPComposerService, get_service(ServiceType.MCP_COMPOSER_SERVICE)
                )

                if should_start_composer:
                    await logger.adebug(
                        f"Auth settings changed to OAuth for project {project.name} ({project_id}), "
                        "starting MCP Composer"
                    )

                    if should_use_mcp_composer(project):
                        try:
                            auth_config = await _get_mcp_composer_auth_config(project)
                            await get_or_start_mcp_composer(auth_config, project.name, project_id)
                            composer_streamable_http_url = await get_composer_streamable_http_url(project)
                            composer_sse_url = await get_composer_sse_url(project)
                            # Clear any previous error on success
                            mcp_composer_service.clear_last_error(str(project_id))
                            response["result"] = {
                                "project_id": str(project_id),
                                "streamable_http_url": composer_streamable_http_url,
                                "legacy_sse_url": composer_sse_url,
                                "sse_url": composer_sse_url,
                                "uses_composer": True,
                            }
                        except MCPComposerError as e:
                            # Don't rollback auth settings - persist them so UI can show the error
                            await logger.awarning(f"MCP Composer failed to start for project {project_id}: {e.message}")
                            # Store the error message so it can be retrieved via composer-url endpoint
                            mcp_composer_service.set_last_error(str(project_id), e.message)
                            response["result"] = {
                                "project_id": str(project_id),
                                "uses_composer": True,
                                "error_message": e.message,
                            }
                        except Exception as e:
                            # Rollback auth settings on unexpected errors
                            await logger.aerror(
                                f"Unexpected error starting MCP Composer for project {project_id}, "
                                f"rolling back auth settings: {e}"
                            )
                            project.auth_settings = original_auth_settings
                            raise HTTPException(status_code=500, detail=str(e)) from e
                    else:
                        # OAuth is set but MCP Composer is disabled - save settings but return error
                        # Don't rollback - keep the auth settings so they can be used when composer is enabled
                        await logger.aerror(
                            f"PATCH: OAuth set but MCP Composer is disabled in settings for project {project_id}"
                        )
                        response["result"] = {
                            "project_id": str(project_id),
                            "uses_composer": False,
                            "error_message": "OAuth authentication is set but MCP Composer is disabled in settings",
                        }
                elif should_stop_composer:
                    await logger.adebug(
                        f"Auth settings changed from OAuth for project {project.name} ({project_id}), "
                        "stopping MCP Composer"
                    )
                    await mcp_composer_service.stop_project_composer(str(project_id))
                    # Clear any error when user explicitly disables OAuth
                    mcp_composer_service.clear_last_error(str(project_id))

                    # Provide direct connection URLs since we're no longer using composer
                    streamable_http_url = await get_project_streamable_http_url(project_id)
                    legacy_sse_url = await get_project_sse_url(project_id)
                    if not streamable_http_url:
                        raise HTTPException(status_code=500, detail="Failed to get direct Streamable HTTP URL")

                    response["result"] = {
                        "project_id": str(project_id),
                        "streamable_http_url": streamable_http_url,
                        "legacy_sse_url": legacy_sse_url,
                        "sse_url": legacy_sse_url,
                        "uses_composer": False,
                    }

            # Sync MCP server config for apikey/none auth; OAuth is handled by MCP Composer above.
            if auth_settings_updated and new_auth_type in {"apikey", "none"}:
                from langflow.api.v1.projects_mcp_helpers import reconcile_mcp_server_for_auth_update

                try:
                    await reconcile_mcp_server_for_auth_update(
                        project,
                        new_auth_type,
                        current_user,
                        session,
                    )
                except HTTPException:
                    raise
                except ApiKeyIssuanceDeniedError as denial:
                    # The caller asked for apikey auth explicitly. Reporting
                    # success here would leave the project on its old auth with
                    # nothing to say so.
                    raise HTTPException(status_code=403, detail=str(denial)) from denial
                except Exception as e:  # noqa: BLE001
                    await logger.awarning(
                        "Failed to reconcile MCP server config for project %s after auth update: %s",
                        project_id,
                        e,
                    )

            # Only commit if composer started successfully (or wasn't needed)
            session.add(project)
            await session.commit()

            return response

    except HTTPException:
        raise
    except Exception as e:
        msg = f"Error updating project MCP settings: {e!s}"
        await logger.aexception(msg)
        raise HTTPException(status_code=500, detail=str(e)) from e


def is_local_ip(ip_str: str) -> bool:
    """Check if an IP address is a loopback address (same machine).

    Args:
        ip_str: String representation of an IP address

    Returns:
        bool: True if the IP is a loopback address, False otherwise
    """
    # Check if it's exactly "localhost"
    if ip_str == "localhost":
        return True

    # Check if it's exactly "0.0.0.0" (which binds to all interfaces)
    if ip_str == ALL_INTERFACES_HOST:
        return True

    try:
        # Convert string to IP address object
        ip = ip_address(ip_str)

        # Check if it's a loopback address (127.0.0.0/8 for IPv4, ::1 for IPv6)
        return bool(ip.is_loopback)
    except ValueError:
        # If the IP address is invalid, default to False
        return False


def get_client_ip(request: Request) -> str:
    """Resolve the client IP for the local-only install locality check.

    ``X-Forwarded-For`` is client-controlled and must NOT be trusted by default:
    trusting it lets a remote caller spoof a loopback address and defeat the
    local-only restriction on :func:`install_mcp_config` (which writes MCP client
    config to the host filesystem). By default we use the real TCP peer
    (``request.client.host``), so a spoofed header has no effect.

    Only when the operator has explicitly opted into a trusted proxy
    (``rate_limit_trust_proxy``) do we consult ``X-Forwarded-For``, and then we
    take the rightmost entry — the last hop added by the trusted proxy, which a
    client cannot forge — mirroring ``langflow.services.rate_limit.service.get_client_ip``.
    Every occurrence of the header is joined first, so a proxy that appends its
    own line rather than extending the client's cannot leave the attacker's line
    as the one we read.

    Args:
        request: FastAPI Request object

    Returns:
        str: The client's IP address
    """
    # Only consult X-Forwarded-For when an operator has explicitly declared a
    # trusted proxy; otherwise the header is attacker-controlled.
    if get_settings_service().settings.rate_limit_trust_proxy:
        last_hop = get_last_forwarded_for_hop(request)
        if last_hop:
            return last_hop

    # Default: trust only the real TCP peer.
    if request.client:
        return request.client.host

    # Fallback if we can't determine the IP - use a non-local IP
    return "255.255.255.255"  # Non-routable IP that will never be local


@router.post("/{project_id}/install")
async def install_mcp_config(
    project_id: UUID,
    body: MCPInstallRequest,
    request: Request,
    current_user: CurrentActiveMCPUser,
):
    """Install MCP server configuration for Cursor, Windsurf, or Claude."""
    # Check if the request is coming from a local IP address
    client_ip = get_client_ip(request)
    if not is_local_ip(client_ip):
        raise HTTPException(status_code=500, detail="MCP configuration can only be installed from a local connection")

    removed_servers: list[str] = []  # Track removed servers for reinstallation
    try:
        project = await verify_project_access(project_id, current_user)

        # Check if project requires API key authentication and generate if needed
        generated_api_key = None

        settings_service = get_settings_service()
        project_auth_type = stored_project_auth_type(project.auth_settings)
        should_generate_api_key = project_auth_type == "apikey" or (
            project_auth_type is None
            and not settings_service.settings.mcp_composer_enabled
            and not settings_service.auth_settings.AUTO_LOGIN
        )
        if settings_service.auth_settings.AUTO_LOGIN and not (
            settings_service.auth_settings.skip_auth_auto_login and settings_service.auth_settings.SUPERUSER
        ):
            # The MCP transport endpoints only resolve a credential-less caller to the
            # superuser when skip_auth_auto_login is explicitly enabled and a superuser is
            # configured. In every other AUTO_LOGIN configuration the installed client must
            # carry an API key, otherwise it would be rejected at connect time.
            should_generate_api_key = True
        settings = settings_service.settings
        host = settings.host or None
        port = settings.port or None
        if not host or not port:
            raise HTTPException(status_code=500, detail="Host and port are not set in settings")

        # Determine command and args based on operating system
        os_type = platform.system()

        use_mcp_composer = should_use_mcp_composer(project)
        connection_urls: list[str]
        transport_mode = (body.transport or "sse").lower()
        if transport_mode not in {"sse", "streamablehttp"}:
            raise HTTPException(status_code=400, detail="Invalid transport. Use 'sse' or 'streamablehttp'.")

        if use_mcp_composer:
            try:
                auth_config = await _get_mcp_composer_auth_config(project)
                await get_or_start_mcp_composer(auth_config, project.name, project_id)
                composer_streamable_http_url = await get_composer_streamable_http_url(project)
                sse_url = await get_composer_sse_url(project)
                connection_urls = [composer_streamable_http_url, sse_url]
            except MCPComposerError as e:
                await logger.aerror(
                    f"Failed to start MCP Composer for project '{project.name}' ({project_id}): {e.message}"
                )
                raise HTTPException(status_code=500, detail=e.message) from e
            except Exception as e:
                error_msg = f"Failed to start MCP Composer for project '{project.name}' ({project_id}): {e!s}"
                await logger.aerror(error_msg)
                error_detail = "Failed to start MCP Composer. See logs for details."
                raise HTTPException(status_code=500, detail=error_detail) from e

            # For OAuth/MCP Composer, use the special format
            settings = get_settings_service().settings
            command = "uvx"
            args = [
                *mcp_sdk_constraint_args(),
                f"mcp-composer{settings.mcp_composer_version}",
                "--mode",
                "http",
                "--endpoint",
                composer_streamable_http_url,
                "--sse-url",
                sse_url,
                "--client_auth_type",
                "oauth",
                "--disable-composer-tools",
            ]
        else:
            # For non-OAuth (API key or no auth), use mcp-proxy
            streamable_http_url = await get_project_streamable_http_url(project_id)
            legacy_sse_url = await get_project_sse_url(project_id)
            command = "uvx"
            args = [*mcp_sdk_constraint_args(), "mcp-proxy"]
            # Check if we need to add Langflow API key headers
            # Necessary only when Project API Key Authentication is enabled

            # Generate a Langflow API key for auto-install if needed
            # Only add API key headers for projects with "apikey" auth type (not "none" or OAuth)

            if should_generate_api_key:
                async with session_scope() as api_key_session:
                    api_key_create = ApiKeyCreate(name=f"MCP Server {project.name}")
                    api_key_response = await create_api_key(api_key_session, api_key_create, current_user.id)
                    langflow_api_key = api_key_response.api_key
                    args.extend(["--headers", "x-api-key", langflow_api_key])

            # Add the target URL for mcp-proxy based on requested transport
            proxy_target_url = streamable_http_url if transport_mode == "streamablehttp" else legacy_sse_url
            if transport_mode == "streamablehttp":
                args.extend(["--transport", "streamablehttp"])
            args.append(proxy_target_url)
            connection_urls = [streamable_http_url, legacy_sse_url]

        if os_type == "Windows" and not use_mcp_composer:
            # Only wrap in cmd for Windows when using mcp-proxy
            command = "cmd"
            args = ["/c", "uvx", *args]
            await logger.adebug("Windows detected, using cmd command")

        server_config: dict[str, Any] = {
            "command": command,
            "args": args,
        }

        # Get the config file path and check if client is available
        try:
            config_path = await get_config_path(body.client.lower())
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

        # Check if the client application is available (config directory exists)
        if not config_path.parent.exists():
            raise HTTPException(
                status_code=400,
                detail=f"{body.client.capitalize()} is not installed on this system. "
                f"Please install {body.client.capitalize()} first.",
            )

        # Create parent directories if they don't exist
        config_path.parent.mkdir(parents=True, exist_ok=True)

        # Read existing config if it exists
        existing_config = {}
        if config_path.exists():
            try:
                existing_config = load_client_mcp_config(config_path)
            except json.JSONDecodeError:
                # If file exists but is invalid JSON, start fresh
                existing_config = {"mcpServers": {}}

        # Ensure mcpServers section exists
        if "mcpServers" not in existing_config:
            existing_config["mcpServers"] = {}

        # Remove stale entries that point to the same Langflow URLs (e.g. after the project is renamed)
        existing_config, removed_servers = remove_server_by_urls(existing_config, connection_urls)

        if removed_servers:
            await logger.adebug("Removed existing MCP servers with same SSE URL for reinstall: %s", removed_servers)

        # Distinct project names can share the truncated base name; never overwrite another project's entry.
        candidate_names = project_mcp_server_name_candidates(project_id, project.name)
        server_name = next(
            (
                name
                for name in candidate_names
                if not _entry_targets_other_project(existing_config["mcpServers"].get(name, {}), project_id)
            ),
            candidate_names[0],
        )
        await logger.adebug("Installing MCP config for project: %s (server name: %s)", project.name, server_name)
        existing_config["mcpServers"][server_name] = server_config

        # Write the updated config
        with config_path.open("w") as f:
            json.dump(existing_config, f, indent=2)

    except HTTPException:
        raise
    except Exception as e:
        msg = f"Error installing MCP configuration: {e!s}"
        await logger.aexception(msg)
        raise HTTPException(status_code=500, detail=str(e)) from e
    else:
        action = "reinstalled" if removed_servers else "installed"
        message = f"Successfully {action} MCP configuration for {body.client}"
        if removed_servers:
            message += f" (replaced existing servers: {', '.join(removed_servers)})"
        if generated_api_key:
            auth_type = "API key" if get_settings_service().settings.mcp_composer_enabled else "legacy API key"
            message += f" with {auth_type} authentication (key name: 'MCP Project {project.name} - {body.client}')"
        await logger.adebug(message)
        return {"message": message}


@router.get("/{project_id}/composer-url")
async def get_project_composer_url(
    project_id: UUID,
    current_user: CurrentActiveMCPUser,
) -> ComposerUrlResponse:
    """Get the MCP Composer URL for a specific project.

    On failure, this endpoint should return with a 200 status code and an error message in
    the body of the response to display to the user.
    """
    try:
        project = await verify_project_access(project_id, current_user)
        mcp_composer_service: MCPComposerService = cast(
            MCPComposerService, get_service(ServiceType.MCP_COMPOSER_SERVICE)
        )

        if not should_use_mcp_composer(project):
            streamable_http_url = await get_project_streamable_http_url(project_id)
            legacy_sse_url = await get_project_sse_url(project_id)
            # Check if there's a recent error from a failed OAuth attempt
            last_error = mcp_composer_service.get_last_error(str(project_id))

            # Always return the regular MCP URLs so the UI can fall back to manual installation instructions.
            response_payload: dict[str, Any] = {
                "project_id": str(project_id),
                "uses_composer": False,
                "streamable_http_url": streamable_http_url,
                "legacy_sse_url": legacy_sse_url,
            }
            # If there's a recent error, return it even though OAuth is not currently active
            # This happens when OAuth was attempted but rolled back due to an error
            if last_error:
                response_payload["error_message"] = last_error
            return ComposerUrlResponse(**response_payload)

        auth_config = await _get_mcp_composer_auth_config(project)

        try:
            await get_or_start_mcp_composer(auth_config, project.name, project_id)
            composer_streamable_http_url = await get_composer_streamable_http_url(project)
            composer_sse_url = await get_composer_sse_url(project)
            # Clear any previous error on success
            mcp_composer_service.clear_last_error(str(project_id))
            return ComposerUrlResponse(
                project_id=str(project_id),
                uses_composer=True,
                streamable_http_url=composer_streamable_http_url,
                legacy_sse_url=composer_sse_url,
            )
        except MCPComposerError as e:
            await logger.aerror(
                "Failed to obtain MCP Composer URL for project %s (%s): %s",
                project.name,
                project_id,
                e.message,
            )
            return ComposerUrlResponse(
                project_id=str(project_id),
                uses_composer=True,
                error_message=e.message,
            )
        except Exception as e:  # noqa: BLE001
            await logger.aerror(f"Unexpected error getting composer URL: {e}")
            return ComposerUrlResponse(
                project_id=str(project_id),
                uses_composer=True,
                error_message="Failed to start MCP Composer. See logs for details.",
            )

    except Exception as e:  # noqa: BLE001
        msg = f"Error getting composer URL for project {project_id}: {e!s}"
        await logger.aerror(msg)
        return ComposerUrlResponse(
            project_id=str(project_id),
            uses_composer=True,
            error_message="Failed to get MCP Composer URL. See logs for details.",
        )


@router.get("/{project_id}/installed")
async def check_installed_mcp_servers(
    project_id: UUID,
    current_user: CurrentActiveMCPUser,
):
    """Check if MCP server configuration is installed for this project in Cursor, Windsurf, or Claude."""
    try:
        # Verify project exists and user has access
        async with session_scope() as session:
            project = (
                await session.exec(select(Folder).where(Folder.id == project_id, Folder.user_id == current_user.id))
            ).first()

            if not project:
                raise HTTPException(status_code=404, detail="Project not found")

        project = await verify_project_access(project_id, current_user)
        if should_use_mcp_composer(project):
            project_streamable_url = await get_composer_streamable_http_url(project)
            project_sse_url = await get_composer_sse_url(project)
        else:
            project_streamable_url = await get_project_streamable_http_url(project_id)
            project_sse_url = await get_project_sse_url(project_id)

        await logger.adebug(
            "Checking for installed MCP servers for project: %s (SSE URL: %s)", project.name, project_sse_url
        )

        # Define supported clients
        clients = ["cursor", "windsurf", "claude"]
        results = []

        for client_name in clients:
            try:
                # Get config path for this client
                config_path = await get_config_path(client_name)
                available = config_path.parent.exists()
                installed = False

                await logger.adebug("Checking %s config at: %s (exists: %s)", client_name, config_path, available)

                # If config file exists, check if project is installed
                if available:
                    try:
                        config_data = load_client_mcp_config(config_path)
                        if config_contains_server_url(config_data, [project_streamable_url, project_sse_url]):
                            await logger.adebug(
                                "Found %s config with matching URL for project %s", client_name, project.name
                            )
                            installed = True
                        else:
                            await logger.adebug(
                                "%s config exists but no server with URL: %s (available servers: %s)",
                                client_name,
                                project_sse_url,
                                list(config_data.get("mcpServers", {}).keys()),
                            )
                    except FileNotFoundError:
                        await logger.adebug(
                            "%s config file not found at %s (directory exists, app installed but not configured)",
                            client_name,
                            config_path,
                        )
                        # available stays True, installed stays False — app is installed but not yet configured
                    except json.JSONDecodeError:
                        await logger.awarning("Failed to parse %s config JSON at: %s", client_name, config_path)
                        # available is True but installed remains False due to parse error
                else:
                    await logger.adebug("%s config path not found or doesn't exist: %s", client_name, config_path)

                # Add result for this client
                results.append({"name": client_name, "installed": installed, "available": available})

            except Exception as e:  # noqa: BLE001
                # If there's an error getting config path or checking the client,
                # mark it as not available and not installed
                await logger.awarning("Error checking %s configuration: %s", client_name, str(e))
                results.append({"name": client_name, "installed": False, "available": False})

    except Exception as e:
        msg = f"Error checking MCP configuration: {e!s}"
        await logger.aexception(msg)
        raise HTTPException(status_code=500, detail=str(e)) from e
    return results


def _normalize_url_list(urls: Sequence[str] | str) -> list[str]:
    """Ensure URL inputs are always handled as a list of strings."""
    if isinstance(urls, str):
        return [urls]
    try:
        return [str(url) for url in urls]
    except TypeError as exc:
        error_msg = "urls must be a sequence of strings or a single string"
        raise TypeError(error_msg) from exc


def _args_reference_urls(args: Sequence[Any] | None, urls: list[str]) -> bool:
    """Check whether the given args list references any of the provided URLs."""
    if not args or not urls:
        return False
    return bool({arg for arg in args if isinstance(arg, str)}.intersection(urls))


def config_contains_server_url(config_data: dict, urls: Sequence[str] | str) -> bool:
    """Check if any MCP server in the config uses one of the specified URLs."""
    normalized_urls = _normalize_url_list(urls)
    if not normalized_urls:
        return False

    mcp_servers = config_data.get("mcpServers", {})
    for server_name, server_config in mcp_servers.items():
        if _args_reference_urls(server_config.get("args", []), normalized_urls):
            logger.debug("Found matching server URL in server: %s", server_name)
            return True
    return False


async def get_composer_sse_url(project: Folder) -> str:
    """Get the SSE URL for a project using MCP Composer."""
    auth_config = await _get_mcp_composer_auth_config(project)
    composer_host = auth_config.get("oauth_host")
    composer_port = auth_config.get("oauth_port")
    if not composer_host or not composer_port:
        error_msg = "OAuth host and port are required to get the SSE URL for MCP Composer"
        raise ValueError(error_msg)

    composer_sse_url = f"http://{composer_host}:{composer_port}/sse"
    return await get_url_by_os(composer_host, composer_port, composer_sse_url)


def load_client_mcp_config(config_path: Path) -> dict[str, Any]:
    """Read a client's MCP config JSON (``mcp.json``, ``claude_desktop_config.json``).

    These files are written by the client apps as UTF-8 and are hand-editable by
    users, so they regularly contain non-ASCII server names or env values.
    Reading without an explicit encoding decodes with the platform locale, and
    on a legacy-codepage host (Windows cp936/cp1252) a valid UTF-8 config
    raised ``UnicodeDecodeError`` — which the ``json.JSONDecodeError`` handlers
    at the call sites do not catch, so install failed with a 500 and the
    installed-status check reported the client as unavailable.
    """
    with config_path.open("r", encoding="utf-8") as f:
        return json.load(f)


async def get_config_path(client: str) -> Path:
    """Get the configuration file path for a given client and operating system."""
    os_type = platform.system()
    is_wsl = os_type == "Linux" and "microsoft" in platform.uname().release.lower()

    if client.lower() == "cursor":
        return Path.home() / ".cursor" / "mcp.json"
    if client.lower() == "windsurf":
        return Path.home() / ".codeium" / "windsurf" / "mcp_config.json"
    if client.lower() == "claude":
        if os_type == "Darwin":  # macOS
            return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        if os_type == "Windows" or is_wsl:  # Windows or WSL (Claude runs on Windows host)
            if is_wsl:
                # In WSL, we need to access the Windows APPDATA directory
                try:
                    # First try to get the Windows username
                    proc = await create_subprocess_exec(
                        "/mnt/c/Windows/System32/cmd.exe",
                        "/c",
                        "echo %USERNAME%",
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    stdout, _stderr = await communicate_or_kill(proc)

                    if proc.returncode == 0 and stdout.strip():
                        windows_username = stdout.decode().strip()
                        return Path(
                            f"/mnt/c/Users/{windows_username}/AppData/Roaming/Claude/claude_desktop_config.json"
                        )

                    # Fallback: try to find the Windows user directory
                    users_dir = Path("/mnt/c/Users")
                    if users_dir.exists():
                        # Get the first non-system user directory
                        user_dirs = [
                            d
                            for d in users_dir.iterdir()
                            if d.is_dir() and not d.name.startswith(("Default", "Public", "All Users"))
                        ]
                        if user_dirs:
                            return user_dirs[0] / "AppData" / "Roaming" / "Claude" / "claude_desktop_config.json"

                    if not Path("/mnt/c").exists():
                        msg = "Windows C: drive not mounted at /mnt/c in WSL"
                        raise ValueError(msg)

                    msg = "Could not find valid Windows user directory in WSL"
                    raise ValueError(msg)
                except (OSError, CalledProcessError) as e:
                    await logger.awarning("Failed to determine Windows user path in WSL: %s", str(e))
                    msg = f"Could not determine Windows Claude config path in WSL: {e!s}"
                    raise ValueError(msg) from e
            # Regular Windows
            return Path(os.environ["APPDATA"]) / "Claude" / "claude_desktop_config.json"

        msg = "Unsupported operating system for Claude configuration"
        raise ValueError(msg)

    msg = "Unsupported client"
    raise ValueError(msg)


def _entry_targets_other_project(server_config: dict[str, Any], project_id: UUID) -> bool:
    """Return whether a client config entry points at a different Langflow project's MCP endpoint.

    Entries that reference no project URL (e.g. an MCP Composer entry) are not treated as taken, so a
    reinstall after an auth-mode switch still replaces them instead of adding a duplicate.
    """
    referenced_ids = {
        project_ref.lower()
        for arg in server_config.get("args", [])
        if isinstance(arg, str)
        for project_ref in _PROJECT_URL_ID_PATTERN.findall(arg)
    }
    return bool(referenced_ids) and str(project_id) not in referenced_ids


def remove_server_by_urls(config_data: dict, urls: Sequence[str] | str) -> tuple[dict, list[str]]:
    """Remove any MCP servers that use one of the specified URLs from config data.

    Returns:
        tuple: (updated_config, list_of_removed_server_names)
    """
    normalized_urls = _normalize_url_list(urls)
    if not normalized_urls:
        return config_data, []

    if "mcpServers" not in config_data:
        return config_data, []

    removed_servers: list[str] = []
    servers_to_remove: list[str] = []

    # Find servers to remove
    for server_name, server_config in config_data["mcpServers"].items():
        if _args_reference_urls(server_config.get("args", []), normalized_urls):
            servers_to_remove.append(server_name)

    # Remove the servers
    for server_name in servers_to_remove:
        del config_data["mcpServers"][server_name]
        removed_servers.append(server_name)
        logger.debug("Removed existing server with matching SSE URL: %s", server_name)

    return config_data, removed_servers


async def _get_mcp_composer_auth_config(project) -> dict:
    """Get MCP Composer authentication configuration from project settings.

    Args:
        project: The project object containing auth_settings

    Returns:
        dict: The decrypted authentication configuration

    Raises:
        HTTPException: If MCP Composer is not enabled or auth config is missing
    """
    auth_config = None
    if project.auth_settings:
        decrypted_settings = decrypt_auth_settings(project.auth_settings)
        if decrypted_settings:
            auth_config = decrypted_settings

    if not auth_config:
        error_message = "Auth config is missing. Please check your settings and try again."
        raise ValueError(error_message)

    return auth_config


# Project-specific MCP server instance for handling project-specific tools
class ProjectMCPServer:
    def __init__(self, project_id: UUID):
        self.project_id = project_id
        self.server = Server(f"langflow-mcp-project-{project_id}")
        # TODO: implement an environment variable to enable/disable stateless mode
        self.session_manager = StreamableHTTPSessionManager(self.server, stateless=True)
        # since we lazily initialize the session manager's lifecycle
        # via .run(), which can only be called once, otherwise an error is raised,
        # we use the lock to prevent race conditions on concurrent requests to prevent such an error
        self._manager_lock = anyio.Lock()
        self._manager_started = False  # whether or not the session manager is running

        # Register handlers that filter by project
        @self.server.list_tools()
        @handle_mcp_errors
        async def handle_list_project_tools(_request: types.ListToolsRequest) -> types.ListToolsResult:
            """Handle listing tools for this specific project."""
            result = await handle_list_tools_result(project_id=self.project_id, mcp_enabled_only=True)
            # The SDK clears its cache only on the list[Tool] branch; the ListToolsResult
            # branch upserts, so a tool that disappeared would linger with a stale schema.
            self.server._tool_cache.clear()  # noqa: SLF001
            return result

        @self.server.list_prompts()
        async def handle_list_prompts():
            return []

        @self.server.list_resources()
        async def handle_list_project_resources():
            """Handle listing resources for this specific project."""
            return await handle_list_resources(project_id=self.project_id)

        @self.server.read_resource()
        async def handle_read_project_resource(uri: str) -> bytes:
            """Handle resource read requests for this specific project."""
            return await handle_read_resource(uri=uri, project_id=self.project_id)

        @self.server.call_tool()
        @handle_mcp_errors
        async def handle_call_project_tool(name: str, arguments: dict) -> list[types.TextContent]:
            """Handle tool execution requests for this specific project."""
            return await handle_call_tool(
                name=name,
                arguments=arguments,
                server=self.server,
                project_id=self.project_id,
                is_action=True,
            )

        protect_mcp_operation_handlers(self.server)

    async def ensure_session_manager_running(self) -> None:
        """Start the project's Streamable HTTP manager if needed."""
        if self._manager_started:
            return
        async with self._manager_lock:
            if self._manager_started:
                return
            try:
                task_group = get_project_task_group()
                await task_group.start_task(self._run_session_manager)
                await logger.adebug("Streamable HTTP manager started for project %s", self.project_id)
            except Exception as e:
                await logger.aexception(f"Failed to start session manager for project {self.project_id}: {e}")
                raise

    async def _run_session_manager(self, *, task_status: TaskStatus[None] = anyio.TASK_STATUS_IGNORED):
        """Own the lifecycle of the project's Streamable HTTP session manager."""
        try:
            async with self.session_manager.run():
                self._manager_started = True  # set flag before unblocking task (ensures waiting requests proceed)
                task_status.started()  # unblock
                await anyio.sleep_forever()
        except anyio.get_cancelled_exc_class():
            await logger.adebug(f"Streamable HTTP manager cancelled for project {self.project_id}")
        except Exception as e:
            await logger.aexception(f"Error in session manager for project {self.project_id}: {e}")
            raise
        finally:
            self._manager_started = False
            await logger.adebug(f"Streamable HTTP manager stopped for project {self.project_id}")


# Cache of project MCP servers
project_mcp_servers: dict[str, ProjectMCPServer] = {}


# Due to the lazy initialization of the project MCP servers'
# streamable-http session managers, we implement a global
# task group (AnyIO) manager for the session managers.
# This ensures that each session manager's .run() context manager is
# entered and exited from the same coroutine, otherwise Asyncio will raise a RuntimeError.
class ProjectTaskGroup:
    """Manage the dynamically created MCP project servers' streamable-http session managers.

    Utilizes an AnyIO TaskGroup to manage
    the lifecycle of the streamable-http session managers.
    This ensures that each session manager's .run()
    context manager is entered and exited from the same coroutine,
    otherwise Asyncio will raise a RuntimeError.
    """

    def __init__(self) -> None:
        self._started = False
        self._start_stop_lock = anyio.Lock()
        self._task_group: TaskGroup | None = None
        self._tg_task: asyncio.Task | None = None
        self._tg_ready = anyio.Event()

    async def _start_tg(self) -> None:
        """Background task that owns the task group lifecycle.

        This ensures __aenter__ and __aexit__ happen in the same task.
        """
        async with anyio.create_task_group() as tg:
            self._task_group = tg
            self._tg_ready.set()
            await anyio.sleep_forever()

    async def start(self) -> None:
        """Create the project task group."""
        async with self._start_stop_lock:
            if self._started:
                return
            self._tg_ready = anyio.Event()
            self._tg_task = asyncio.create_task(self._start_tg())
            await self._tg_ready.wait()
            self._started = True

    async def stop(self) -> None:
        """Close the shared project task group and signal all servers to shut down."""
        async with self._start_stop_lock:
            if not self._started:
                return
            try:  # https://anyio.readthedocs.io/en/stable/cancellation.html, https://docs.python.org/3/library/asyncio-task.html#asyncio.Task.cancel
                self._task_group.cancel_scope.cancel()  # type: ignore[union-attr]
                await self._tg_task  # type: ignore[misc]
            except Exception as e:  # noqa: BLE001
                await logger.aexception(f"Failed to stop project task group: {e}")
            finally:
                self._cleanup()
                await logger.adebug("Project MCP task group stopped")

    async def start_task(self, func: Callable[..., Awaitable[Any]], *args) -> Any:
        if not self._started or self._task_group is None:
            msg = "MCP project task group not initialized. Call start_project_task_group() first."
            raise RuntimeError(msg)
        return await self._task_group.start(func, *args)

    def _cleanup(self) -> None:
        """Cleanup the project task group."""
        self._task_group = None
        self._tg_task = None
        self._tg_ready = None
        self._started = False
        project_mcp_servers.clear()


_project_task_group = ProjectTaskGroup()


async def start_project_task_group() -> None:
    """Initialize the shared project task group."""
    await _project_task_group.start()


def get_project_task_group() -> ProjectTaskGroup:
    """Get the project task group manager."""
    return _project_task_group


async def stop_project_task_group() -> None:
    """Close the shared project task group."""
    await _project_task_group.stop()


def get_project_mcp_server(project_id: UUID | None) -> ProjectMCPServer:
    """Get or create an MCP server for a specific project."""
    if project_id is None:
        error_message = "Project ID cannot be None when getting project MCP server"
        raise ValueError(error_message)

    project_id_str = str(project_id)
    if project_id_str not in project_mcp_servers:
        project_mcp_servers[project_id_str] = ProjectMCPServer(project_id)
    return project_mcp_servers[project_id_str]


# Note: Shutdown is handled by stop_project_task_group() in main.py lifespan
# This handler was removed because ProjectMCPServer doesn't have stop_session_manager()
# Session managers are managed centrally by ProjectTaskGroup


async def register_project_with_composer(project: Folder):
    """Register a project with MCP Composer by starting a dedicated composer instance."""
    try:
        mcp_composer_service: MCPComposerService = cast(
            "MCPComposerService", get_service(ServiceType.MCP_COMPOSER_SERVICE)
        )

        settings = get_settings_service().settings
        if not settings.host or not settings.port:
            error_msg = "Langflow host and port must be set in settings to register project with MCP Composer"
            raise ValueError(error_msg)

        if not project.id:
            error_msg = "Project must have an ID to register with MCP Composer"
            raise ValueError(error_msg)

        streamable_http_url = await get_project_local_streamable_http_url(project.id)
        legacy_sse_url = await get_project_local_sse_url(project.id)
        auth_config = await _get_mcp_composer_auth_config(project)

        error_message = await mcp_composer_service.start_project_composer(
            project_id=str(project.id),
            streamable_http_url=streamable_http_url,
            auth_config=auth_config,
            legacy_sse_url=legacy_sse_url,
        )
        if error_message is not None:
            raise RuntimeError(error_message)

        await logger.adebug(f"Registered project {project.name} ({project.id}) with MCP Composer")

    except Exception as e:  # noqa: BLE001
        await logger.awarning(f"Failed to register project {project.id} with MCP Composer: {e}")


def _get_startup_project_auth_settings(
    project: Folder,
    *,
    auto_login: bool,
    mcp_composer_enabled: bool,
    default_auth: dict[str, str],
) -> tuple[dict[str, Any] | None, str | None]:
    """Return the auth state startup should enforce for this project.

    Returns:
        A tuple of:
        - target auth settings used for MCP reconciliation and optional persistence
        - a reason string when the project auth settings should be persisted
    """
    auth_type = stored_project_auth_type(project.auth_settings)

    if not auto_login and auth_type in {None, "none"}:
        return {"auth_type": "apikey"}, "auto_enable_apikey"

    if project.auth_settings is None:
        return default_auth, "auto_enable_apikey" if default_auth["auth_type"] == "apikey" else None

    if not mcp_composer_enabled and auth_type == "oauth":
        return default_auth, "oauth_fallback"

    if auth_type in {"apikey", "none"}:
        return {"auth_type": auth_type}, None

    return None, None


async def init_mcp_servers():
    """Initialize MCP servers for all projects."""
    try:
        settings_service = get_settings_service()
        if settings_service is None:
            msg = "Settings service is not available"
            raise RuntimeError(msg)

        async with session_scope() as session:
            projects = (await session.exec(select(Folder))).all()

            for project in projects:
                # Captured before the savepoint below: a rollback (e.g. a denied
                # API key issuance) expires project's attributes, and reading
                # project.id afterward would lazy-load outside the greenlet
                # context and raise MissingGreenlet instead of logging the
                # original error.
                project_id = project.id
                try:
                    project_user = await session.get(User, project.user_id) if project.user_id is not None else None
                    target_auth_settings, persist_reason = _get_startup_project_auth_settings(
                        project,
                        auto_login=settings_service.auth_settings.AUTO_LOGIN,
                        mcp_composer_enabled=settings_service.settings.mcp_composer_enabled,
                        default_auth=get_default_project_auth_settings(settings_service.auth_settings, project_user),
                    )
                    reconciled_mcp_server = False

                    try:
                        async with session.begin_nested():
                            if persist_reason is not None and target_auth_settings is not None:
                                project.auth_settings = encrypt_auth_settings(target_auth_settings)
                                session.add(project)
                                await session.flush()

                            should_reconcile_project_server = (
                                target_auth_settings is not None
                                and target_auth_settings.get("auth_type") in {"apikey", "none"}
                                and settings_service.settings.add_projects_to_mcp_servers
                                and project.user_id is not None
                            )
                            if should_reconcile_project_server:
                                from langflow.api.v1.projects_mcp_helpers import register_mcp_servers_for_project

                                if project_user is not None:
                                    reconciled_mcp_server = await register_mcp_servers_for_project(
                                        project,
                                        target_auth_settings,
                                        project_user,
                                        session,
                                        raise_on_error=True,
                                        # This savepoint owns the transaction; a commit inside
                                        # would close it and break every later statement.
                                        owns_transaction=False,
                                    )
                    except ApiKeyIssuanceDeniedError as denial:
                        # A policy refused the owner an API key, as for a deployer account. That
                        # is a decision, not a failure, and it repeats on every start. The
                        # savepoint dropped the auth change, so the project keeps its stored auth
                        # and only the server registration is skipped. Use project_id: the
                        # rollback expired the project's attributes.
                        await logger.adebug(
                            "Skipped MCP server registration for project %s: %s",
                            project_id,
                            denial,
                        )
                        get_project_sse(project_id)
                        get_project_mcp_server(project_id)
                        continue

                    if persist_reason == "auto_enable_apikey":
                        await logger.ainfo(
                            f"Auto-enabled API key authentication for existing project {project.name} "
                            f"({project.id}) to match MCP authentication requirements"
                        )
                    elif persist_reason == "oauth_fallback" and target_auth_settings is not None:
                        fallback_auth_type = target_auth_settings["auth_type"]
                        await logger.adebug(
                            f"Updated OAuth project {project.name} ({project.id}) to use {fallback_auth_type} "
                            f"authentication because MCP Composer is disabled"
                        )

                    if reconciled_mcp_server:
                        await logger.adebug(
                            "Reconciled MCP server config for project %s (%s) on startup",
                            project.name,
                            project.id,
                        )

                    get_project_sse(project.id)
                    get_project_mcp_server(project.id)
                    await logger.adebug(f"Initialized MCP server for project: {project.name} ({project.id})")

                    # Only register with MCP Composer if OAuth authentication is configured
                    if settings_service.settings.mcp_composer_enabled and project.auth_settings:
                        auth_type = project.auth_settings.get("auth_type")
                        if auth_type == "oauth":
                            await logger.adebug(
                                f"Starting MCP Composer for OAuth project {project.name} ({project.id}) on startup"
                            )
                            await register_project_with_composer(project)

                except Exception as e:  # noqa: BLE001
                    msg = f"Failed to initialize MCP server for project {project_id}: {e}"
                    await logger.aexception(msg)
                    # Continue to next project even if this one fails

            # Auto-configure starter projects with MCP server settings if enabled
            await auto_configure_starter_projects_mcp(session)

    except Exception as e:  # noqa: BLE001
        msg = f"Failed to initialize MCP servers: {e}"
        await logger.aexception(msg)


async def verify_project_access(project_id: UUID, current_user: CurrentActiveMCPUser) -> Folder:
    """Verify project exists and user has access."""
    async with session_scope() as session:
        project = (
            await session.exec(select(Folder).where(Folder.id == project_id, Folder.user_id == current_user.id))
        ).first()

        if not project:
            raise HTTPException(status_code=404, detail="Project not found")

        return project


def should_use_mcp_composer(project: Folder) -> bool:
    """Check if project uses OAuth authentication and MCP Composer is enabled."""
    # If MCP Composer is disabled globally, never use it regardless of project settings
    if not get_settings_service().settings.mcp_composer_enabled:
        return False

    return project.auth_settings is not None and project.auth_settings.get("auth_type", "") == "oauth"


async def get_or_start_mcp_composer(auth_config: dict, project_name: str, project_id: UUID) -> None:
    """Get MCP Composer or start it if not running.

    Raises:
        MCPComposerError: If MCP Composer fails to start
    """
    from lfx.services.mcp_composer.service import MCPComposerConfigError

    mcp_composer_service: MCPComposerService = cast("MCPComposerService", get_service(ServiceType.MCP_COMPOSER_SERVICE))

    # Prepare current auth config for comparison
    settings = get_settings_service().settings
    if not settings.host or not settings.port:
        error_msg = "Langflow host and port must be set in settings to register project with MCP Composer"
        raise ValueError(error_msg)

    streamable_http_url = await get_project_local_streamable_http_url(project_id)
    legacy_sse_url = await get_project_local_sse_url(project_id)
    if not auth_config:
        error_msg = f"Auth config is required to start MCP Composer for project {project_name}"
        raise MCPComposerConfigError(error_msg, str(project_id))

    await mcp_composer_service.start_project_composer(
        str(project_id),
        streamable_http_url,
        auth_config,
        legacy_sse_url=legacy_sse_url,
    )
