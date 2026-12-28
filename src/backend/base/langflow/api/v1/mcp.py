import asyncio
from typing import Any

import pydantic
from anyio import BrokenResourceError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from lfx.log.logger import logger
from mcp import types
from mcp.server import NotificationOptions, Server
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.server.sse import SseServerTransport
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

from langflow.api.utils import CurrentActiveMCPUser, raise_error_if_astra_cloud_env
from langflow.api.v1.mcp_utils import (
    authenticated_caller_ctx,
    bind_mcp_operation_context,
    current_user_ctx,
    handle_call_tool,
    handle_list_resources,
    handle_list_tools,
    handle_mcp_errors,
    handle_read_resource,
    protect_mcp_operation_handlers,
    raise_if_mcp_server_disabled,
    raise_if_sse_disabled,
)


def _ensure_mcp_root_model_ready(model: type[pydantic.BaseModel], root_type: Any, *, force: bool = False) -> None:
    """Rebuild an MCP RootModel only when Pydantic left it incomplete.

    Pydantic 2.14.0a1 can lose the generic root annotation when MCP is first
    imported through Langflow's router stack. Complete models, including those
    built by stable Pydantic releases, return without mutation.
    """
    if model.__pydantic_complete__ and not force:
        return

    rebuild_kwargs: dict[str, Any] = {"_types_namespace": {"RootModelRootType": root_type}}
    if force:
        rebuild_kwargs["force"] = True
    model.model_rebuild(**rebuild_kwargs)


def _ensure_mcp_paginated_request_defaults() -> bool:
    """Restore optional params defaults lost from MCP paginated request models.

    Pydantic 2.14.0a1 drops the inherited ``params=None`` default when it
    specializes MCP's generic ``PaginatedRequest``. The MCP client then omits
    params from list requests, while the server's validator incorrectly treats
    the field as required and returns JSON-RPC -32602.
    """
    repaired = False
    paginated_requests = (
        types.ListPromptsRequest,
        types.ListResourceTemplatesRequest,
        types.ListResourcesRequest,
        types.ListTasksRequest,
        types.ListToolsRequest,
    )
    for request_model in paginated_requests:
        params_field = request_model.model_fields["params"]
        if not params_field.is_required():
            continue
        params_field.default = None
        request_model.model_rebuild(force=True)
        repaired = True
    return repaired


def _ensure_mcp_root_models_ready() -> None:
    """Restore MCP SDK RootModel validators after affected Pydantic imports."""
    paginated_requests_repaired = _ensure_mcp_paginated_request_defaults()
    root_models = (
        (
            types.JSONRPCMessage,
            types.JSONRPCRequest | types.JSONRPCNotification | types.JSONRPCResponse | types.JSONRPCError,
        ),
        (types.ClientRequest, types.ClientRequestType),
        (types.ClientNotification, types.ClientNotificationType),
        (types.ClientResult, types.ClientResultType),
        (types.ServerRequest, types.ServerRequestType),
        (types.ServerNotification, types.ServerNotificationType),
        (types.ServerResult, types.ServerResultType),
    )
    for model, root_type in root_models:
        _ensure_mcp_root_model_ready(
            model,
            root_type,
            force=paginated_requests_repaired and model is types.ClientRequest,
        )


_ensure_mcp_root_models_ready()

# Every route on this router is an MCP server transport endpoint, so the server flag guards the
# whole router. A router dependency runs before route dependencies and before authentication:
# with the server off, each path answers 404 to any caller, like the unversioned alias.
router = APIRouter(
    prefix="/mcp",
    tags=["mcp"],
    include_in_schema=False,
    dependencies=[Depends(raise_if_mcp_server_disabled)],
)

server = Server("langflow-mcp-server")


@server.list_prompts()
async def handle_list_prompts():
    return []


@server.list_resources()
async def handle_global_resources():
    """Handle listing resources for global MCP server."""
    return await handle_list_resources()


@server.read_resource()
async def handle_global_read_resource(uri: str) -> list[ReadResourceContents]:
    """Handle resource read requests for global MCP server."""
    return await handle_read_resource(uri)


@server.list_tools()
async def handle_global_tools():
    """Handle listing tools for global MCP server."""
    return await handle_list_tools()


@server.call_tool()
@handle_mcp_errors
async def handle_global_call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    """Handle tool execution requests for global MCP server."""
    return await handle_call_tool(name, arguments, server)


protect_mcp_operation_handlers(server)


# The MCP transports emit the full ASGI response themselves; returning a real
# Response would start the stream twice, so this no-op satisfies FastAPI instead.
class ResponseNoOp(Response):
    async def __call__(self, scope, receive, send) -> None:  # noqa: ARG002
        return


def find_validation_error(exc):
    """Searches for a pydantic.ValidationError in the exception chain."""
    while exc:
        if isinstance(exc, pydantic.ValidationError):
            return exc
        exc = getattr(exc, "__cause__", None) or getattr(exc, "__context__", None)
    return None


sse = SseServerTransport("/api/v1/mcp/")


def _bind_mcp_transport_user(request: Request, current_user: CurrentActiveMCPUser) -> None:
    """Expose the authenticated Langflow principal to the MCP transport.

    The SSE transport binds each session to ``scope["user"]`` and requires the
    same principal on subsequent message requests. Langflow performs its own
    authentication, so adapt the resolved user to the identity type expected by
    the transport instead of leaving both requests anonymous at the ASGI layer.
    """
    user_id = str(current_user.id)
    from langflow.services.auth.context import get_current_auth_context

    credential = get_current_auth_context()
    client_id = (
        f"{user_id}:api_key:{credential.api_key_id or credential.api_key_source}"
        if credential is not None and credential.method == "api_key"
        else user_id
    )
    request.scope["user"] = AuthenticatedUser(AccessToken(token="", client_id=client_id, scopes=[], subject=user_id))
    bind_mcp_operation_context(request, current_user, caller_user_id=current_user.id)


@router.head(
    "/sse",
    response_class=HTMLResponse,
    dependencies=[Depends(raise_error_if_astra_cloud_env), Depends(raise_if_sse_disabled)],
)
async def im_alive():
    return Response()


@router.get(
    "/sse",
    response_class=ResponseNoOp,
    dependencies=[Depends(raise_error_if_astra_cloud_env), Depends(raise_if_sse_disabled)],
)
async def handle_sse(request: Request, current_user: CurrentActiveMCPUser):
    msg = f"Starting SSE connection, server name: {server.name}"
    await logger.ainfo(msg)
    _bind_mcp_transport_user(request, current_user)
    authenticated_caller_ctx.set(current_user.id)
    token = current_user_ctx.set(current_user)
    try:
        async with sse.connect_sse(request.scope, request.receive, request._send) as streams:  # noqa: SLF001
            try:
                msg = "Starting SSE connection"
                await logger.adebug(msg)
                msg = f"Stream types: read={type(streams[0])}, write={type(streams[1])}"
                await logger.adebug(msg)

                notification_options = NotificationOptions(
                    prompts_changed=True, resources_changed=True, tools_changed=True
                )
                init_options = server.create_initialization_options(notification_options)
                msg = f"Initialization options: {init_options}"
                await logger.adebug(msg)

                try:
                    await server.run(streams[0], streams[1], init_options)
                except Exception as exc:  # noqa: BLE001
                    validation_error = find_validation_error(exc)
                    if validation_error:
                        msg = "Validation error in MCP:" + str(validation_error)
                        await logger.adebug(msg)
                    else:
                        msg = f"Error in MCP: {exc!s}"
                        await logger.adebug(msg)
                        return
            except BrokenResourceError:
                # Handle gracefully when client disconnects
                await logger.ainfo("Client disconnected from SSE connection")
            except asyncio.CancelledError:
                await logger.ainfo("SSE connection was cancelled")
                raise
            except Exception as e:
                msg = f"Error in MCP: {e!s}"
                await logger.aexception(msg)
                raise
    finally:
        current_user_ctx.reset(token)


@router.post("/", dependencies=[Depends(raise_error_if_astra_cloud_env), Depends(raise_if_sse_disabled)])
async def handle_messages(request: Request, current_user: CurrentActiveMCPUser):
    _bind_mcp_transport_user(request, current_user)
    try:
        await sse.handle_post_message(request.scope, request.receive, request._send)  # noqa: SLF001
    except (BrokenResourceError, BrokenPipeError) as e:
        await logger.ainfo("MCP Server disconnected")
        raise HTTPException(status_code=404, detail=f"MCP Server disconnected, error: {e}") from e
    except Exception as e:
        await logger.aerror(f"Internal server error: {e}")
        raise HTTPException(status_code=500, detail=f"Internal server error: {e}") from e


class StreamableHTTP:
    def __init__(self, mcp_server: Server | None = None) -> None:
        # Default is this module's flows-as-tools server; the agentic MCP passes its own.
        self._server = mcp_server if mcp_server is not None else server
        self.session_manager: StreamableHTTPSessionManager | None = None
        self._started = False
        self._start_stop_lock = asyncio.Lock()
        # A dedicated task owns the manager lifecycle so __aenter__ and
        # __aexit__ of its run() context happen in the same task.
        self._mgr_task: asyncio.Task | None = None
        self._mgr_ready: asyncio.Event | None = None
        self._mgr_close: asyncio.Event | None = None

    async def _start_session_manager(self) -> None:
        """Create and enter the Streamable HTTP session manager lifecycle."""
        try:
            async with self.session_manager.run():  # type: ignore[union-attr]
                self._started = True
                self._mgr_ready.set()  # type: ignore[union-attr]
                await self._mgr_close.wait()  # type: ignore[union-attr]
        except Exception as e:
            msg = f"Error in Streamable HTTP session manager: {e}"
            raise RuntimeError(msg) from e
        finally:
            self._mgr_ready.set()  # type: ignore[union-attr] # unblock listeners
            self._started = False

    async def start(self, *, stateless: bool = True) -> None:
        """Create and enter the Streamable HTTP session manager lifecycle."""
        async with self._start_stop_lock:
            if self._started:
                await logger.adebug("Streamable HTTP session manager already running; skipping start")
                return
            try:
                self.session_manager = StreamableHTTPSessionManager(self._server, stateless=stateless)
                self._mgr_ready = asyncio.Event()
                self._mgr_close = asyncio.Event()
                self._mgr_task = asyncio.create_task(self._start_session_manager())
                await self._mgr_ready.wait()
                if not self._started:  # did not start properly
                    await self._mgr_task  # await to surface the exception
            except Exception as e:
                self._cleanup()
                await logger.aexception(f"Error starting Streamable HTTP session manager: {e}")
                raise

    def get_manager(self) -> StreamableHTTPSessionManager:
        """Fetch the active Streamable HTTP session manager or raise if it is unavailable."""
        if not self._started or self.session_manager is None:
            raise HTTPException(status_code=503, detail="MCP Streamable HTTP transport is not initialized")
        return self.session_manager

    async def stop(self) -> None:
        """Close the Streamable HTTP session manager context."""
        async with self._start_stop_lock:
            if not self._started:
                return
            try:
                self._mgr_close.set()  # type: ignore[union-attr]
                await self._mgr_task  # type: ignore[misc]
            except Exception as e:
                await logger.aexception(f"Error stopping Streamable HTTP session manager: {e}")
                raise
            finally:
                self._cleanup()
                await logger.adebug("Streamable HTTP session manager stopped")

    def _cleanup(self) -> None:
        """Cleanup the Streamable HTTP session manager."""
        self._mgr_task = None
        self._mgr_ready = None
        self._mgr_close = None
        self.session_manager = None
        self._started = False


_streamable_http = StreamableHTTP()


async def start_streamable_http_manager(stateless: bool = True) -> None:  # noqa: FBT001, FBT002
    await _streamable_http.start(stateless=stateless)


def get_streamable_http_manager() -> StreamableHTTPSessionManager:
    return _streamable_http.get_manager()


async def stop_streamable_http_manager() -> None:
    await _streamable_http.stop()


streamable_http_route_config: dict[str, Any] = {  # use for all streamable http routes (except for the health check)
    "methods": ["GET", "POST", "DELETE"],
    "response_class": ResponseNoOp,
}


@router.head("/streamable")
async def streamable_health():
    return Response()


@router.api_route("/streamable", **streamable_http_route_config)
@router.api_route("/streamable/", **streamable_http_route_config)
async def handle_streamable_http(request: Request, current_user: CurrentActiveMCPUser):
    """Streamable HTTP endpoint for MCP clients that support the new transport."""
    return await _dispatch_streamable_http(request, current_user)


async def _dispatch_streamable_http(
    request: Request,
    current_user: CurrentActiveMCPUser,
) -> Response:
    """Common handler for Streamable HTTP requests with user context propagation."""
    await logger.adebug(
        "Handling %s %s via Streamable HTTP for user %s",
        request.method,
        request.url.path,
        current_user.id,
    )

    authenticated_caller_ctx.set(current_user.id)
    context_token = current_user_ctx.set(current_user)
    _bind_mcp_transport_user(request, current_user)
    try:
        manager = get_streamable_http_manager()
        await manager.handle_request(request.scope, request.receive, request._send)  # noqa: SLF001
    except HTTPException:
        raise
    except Exception as exc:
        await logger.aexception(f"Error handling Streamable HTTP request: {exc!s}")
        raise HTTPException(status_code=500, detail="Internal server error in Streamable HTTP transport") from exc
    finally:
        current_user_ctx.reset(context_token)

    return ResponseNoOp()
