"""A2A protocol routes.

Two public per-flow endpoints, both behind ``LANGFLOW_A2A_ENABLED`` (default off):

- ``GET  /api/v1/a2a/{flow_id}/.well-known/agent-card.json`` serves the agent card.
- ``POST /api/v1/a2a/{flow_id}/jsonrpc`` serves the A2A JSON-RPC surface
  (``message/send`` runs the flow and returns a terminal Task; ``message/stream``
  streams the same run's lifecycle as SSE; ``tasks/get`` reads a task back from
  the durable, DB-backed store; ``tasks/resubscribe`` re-attaches to a live run).

The router is mounted unconditionally and a per-request guard returns 404 when
the flag is off, so the routes are indistinguishable from "not mounted". This
mirrors the extensions router and avoids the import-time / env-file ordering
trap of reading a module-level flag.

The a2a-sdk server stack is protobuf-based. One shared ``DefaultRequestHandler``
+ ``DurableTaskStore`` + ``JsonRpcDispatcher`` serve every flow; the per-request
``flow_id`` is carried via the server call-context state into the protocol-pure
executor (``a2a_executor.FlowAgentExecutor``). Tasks persist in the ``a2a_tasks``
table so they survive restart and are visible across workers.
"""

import asyncio
import hashlib
import time
from typing import Annotated, Any
from uuid import UUID, uuid4

import httpx
from a2a.server.agent_execution.active_task import TERMINAL_TASK_STATES
from a2a.server.context import ServerCallContext
from a2a.server.jsonrpc_models import JSONRPCError as CoreJSONRPCError
from a2a.server.owner_resolver import resolve_user_scope
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes.common import DefaultServerCallContextBuilder
from a2a.server.routes.jsonrpc_dispatcher import JSONRPC03Adapter, JsonRpcDispatcher
from a2a.server.tasks import BasePushNotificationSender, InMemoryPushNotificationConfigStore, TaskStore
from a2a.types import a2a_pb2 as pb
from a2a.utils.errors import (
    JSON_RPC_ERROR_CODE_MAP as _A2A_ERROR_CODES,
)
from a2a.utils.errors import (
    A2AError,
    InvalidParamsError,
    TaskNotCancelableError,
    TaskNotFoundError,
    UnsupportedOperationError,
)
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from google.protobuf.json_format import MessageToDict, ParseDict
from lfx.graph.checkpoint.resume import resume_graph_with_decision
from lfx.graph.checkpoint.schema import GraphCheckpoint
from lfx.graph.checkpoint.store import CheckpointStore
from lfx.graph.exceptions import GraphPausedException
from lfx.log.logger import logger
from lfx.observability import execution_protocol
from lfx.run.hitl import reroute_decision_on_timeout
from lfx.schema.workflow import (
    GLOBAL_KEY_MAX_LEN,
    JobStatus,
    WorkflowExecutionResponse,
    WorkflowRunRequest,
)
from lfx.services.deps import get_settings_service, session_scope, session_scope_readonly
from lfx.utils.flow_validation import (
    prepare_flow_build_for_user_from_cache,
    prepare_public_flow_build,
    validate_public_flow_no_code_execution,
)
from lfx.utils.ssrf_transport import create_ssrf_protected_client
from lfx.workflow.converters import parse_workflow_run_request, run_response_to_workflow_response
from sqlalchemy import case, delete, false
from sqlmodel import col, select

from langflow.api.utils import CurrentActiveUser, DbSession
from langflow.api.utils.core import strip_secret_field_values
from langflow.api.utils.execution_principal import (
    FAMILY_A2A,
    execution_principal_for,
    stamp_execution_principal,
)
from langflow.api.utils.flow_utils import compute_virtual_flow_id, scope_session_to_namespace
from langflow.api.v1.a2a_executor import FlowAgentExecutor, ResumeConflictError, task_saved
from langflow.api.v1.a2a_utils import (
    A2A_APIKEY_HEADER,
    build_agent_card,
    folder_auth_type,
    validate_webhook_url,
    webhook_pin_host,
)
from langflow.api.v1.authz_route_dependencies import get_authorized_flow_for_read
from langflow.helpers.flow import get_flow_by_id_or_endpoint_name
from langflow.helpers.user import get_user_by_flow_id_or_endpoint_name
from langflow.services.auth.context import AuthCredentialContext, set_current_auth_context
from langflow.services.auth.utils import get_current_user_optional, set_authenticated_telemetry_user
from langflow.services.authorization import (
    FlowAction,
    ensure_flow_permission,
    filter_visible_resources,
    restrict_to_owned_or_visible_scope,
    should_apply_owner_override,
    visible_scope_prefilter,
)
from langflow.services.authorization.fetch import deny_to_404
from langflow.services.authorization.public_access import (
    PUBLIC_ANONYMOUS_ACTOR_ID,
    PublicGrantSource,
    PublicResourceAction,
    authorize_public_flow_access,
    public_execution_user,
)
from langflow.services.authorization.utils import _resolve_authz_domain
from langflow.services.database.models import A2ACheckpoint, A2ATask, Flow
from langflow.services.database.models.api_key.crud import authenticate_api_key
from langflow.services.database.models.flow.model import FlowType
from langflow.services.database.models.folder.model import Folder
from langflow.services.database.models.user.model import User, UserRead
from langflow.services.model_provider_policy_scope import scoped_model_provider_policy_for_flow

router = APIRouter(prefix="/a2a", tags=["a2a"])


def _require_a2a_enabled() -> None:
    """Return 404 when the A2A feature flag is off.

    Reads the live settings per request (after env/dotenv load), matching
    langflow.api.v1.extensions._require_extension_reload_enabled.
    """
    settings = get_settings_service().settings
    if not getattr(settings, "a2a_enabled", False):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")


async def _enforce_a2a_auth(flow: Flow, request: Request) -> User | None:
    """Enforce the folder's auth scheme before any dispatch, failing closed on the rest.

    Public agents run as the isolated anonymous principal; protected agents run
    as the authenticated flow owner. Gate by the folder's ``auth_type``:

    - ``"none"`` / missing / no-folder -> public agent (the intended public A2A model).
    - ``"apikey"`` / ``"oauth"`` -> require a valid langflow API key in ``x-api-key`` whose
      owner is the flow owner. An oauth folder is fronted by an external OAuth broker (the dance
      happens in front); the langflow transport itself still takes an owner-scoped api key,
      exactly as the MCP transport does (``mcp_projects.verify_project_auth``), since credential
      forwarding from the broker isn't available yet. Accepting another user's valid key would
      let them trigger an owner-authenticated run, so scope to ``flow.user_id``.
    - anything else (an auth type A2A doesn't understand) -> fail closed with 403: treating a
      *protected* folder as public would bypass its admission policy.

    Uses ``authenticate_api_key`` directly, NOT ``api_key_security``: under AUTO_LOGIN the latter
    returns the superuser for a *missing* key, which would silently bypass this gate.
    """
    # Resolve the folder policy first, then close that read session before API-key
    # authentication opens its owned write transaction.
    async with session_scope_readonly() as session:
        auth_type = await folder_auth_type(flow, session)
    if auth_type == "none":
        await authorize_public_flow_access(
            flow=flow,
            action=PublicResourceAction.EXECUTE,
            request_host=request.url.hostname,
            compatibility_grant=PublicGrantSource.A2A_AUTH_NONE,
        )
        return None  # public agent
    if auth_type not in ("apikey", "oauth"):
        # Protected folder with a scheme A2A can't enforce: fail closed, never public.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"A2A access is disabled for this agent: unsupported folder auth type {auth_type!r}.",
        )
    api_key = request.headers.get(A2A_APIKEY_HEADER)
    if not api_key:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="API key required")
    api_key_result = await authenticate_api_key(api_key)
    # Same message for invalid and wrong-owner: don't reveal a key is valid for another user.
    if api_key_result is None or api_key_result.user.id != flow.user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")
    user = api_key_result.user
    set_authenticated_telemetry_user(user)
    set_current_auth_context(AuthCredentialContext.from_api_key_result(api_key_result))
    try:
        await ensure_flow_permission(
            user,
            FlowAction.EXECUTE,
            flow_id=flow.id,
            flow_user_id=flow.user_id,
            folder_id=flow.folder_id,
        )
    except HTTPException as exc:
        raise deny_to_404(exc, detail="Not Found") from exc
    return user


class _FlowContextBuilder(DefaultServerCallContextBuilder):
    """Carry the per-request flow_id into the shared executor via call-context state."""

    def build(self, request: Request) -> ServerCallContext:
        context = super().build(request)
        # Canonicalize to the same string form the resume guard uses (str(UUID(...))), so the durable
        # store scope (_task_scope / _push_config_scope) and the checkpoint/resume guard agree even for
        # a non-canonical UUID in the path (uppercase or hyphenless, both valid to the UUID route
        # converter). Without this, the same task addressed via two encodings lands in two scopes.
        context.state["flow_id"] = str(UUID(request.path_params["flow_id"]))
        context.state["request_host"] = request.url.hostname
        # Written only by ``a2a_jsonrpc`` after its auth gate. Never derive this
        # from headers inside the SDK producer: folder policy can change after
        # the HTTP handler returns while a background run is still starting.
        context.state["admitted_user_id"] = getattr(request.state, "a2a_admitted_user_id", None)
        return context


async def _is_public_a2a_flow(flow: Flow) -> bool:
    """Whether an A2A flow admits callers without an API key."""
    async with session_scope_readonly() as session:
        return await folder_auth_type(flow, session) == "none"


async def _prepare_a2a_execution_flow(flow: Flow, request_host: str | None = None) -> Flow:
    """Reauthorize and apply public code policy after the caller binds the public principal."""
    await authorize_public_flow_access(
        flow=flow,
        action=PublicResourceAction.EXECUTE,
        request_host=request_host,
        compatibility_grant=PublicGrantSource.A2A_AUTH_NONE,
    )
    validate_public_flow_no_code_execution(flow.data)
    prepared_data = await prepare_public_flow_build(flow.data)
    sanitized_data = strip_secret_field_values(prepared_data if prepared_data is not None else flow.data)
    return flow.model_copy(update={"data": sanitized_data}, deep=True)


def _require_admitted_a2a_principal(
    flow: Flow,
    *,
    is_public_now: bool,
    admitted_user_id: str | None,
) -> str:
    """Require mutable folder policy to match the immutable HTTP-gate principal."""
    current_principal_id = PUBLIC_ANONYMOUS_ACTOR_ID if is_public_now else flow.user_id
    if current_principal_id is None or admitted_user_id != str(current_principal_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    return str(current_principal_id)


async def _prepare_a2a_resume_checkpoint(
    flow_id: UUID,
    checkpoint: GraphCheckpoint,
    request_host: str | None = None,
    admitted_user_id: str | None = None,
) -> tuple[GraphCheckpoint, Flow, User | UserRead]:
    """Reauthorize and re-apply caller-specific policy before restoring a HITL graph."""
    flow = await get_flow_by_id_or_endpoint_name(str(flow_id))
    is_public_now = await _is_public_a2a_flow(flow)
    current_principal_id = _require_admitted_a2a_principal(
        flow,
        is_public_now=is_public_now,
        admitted_user_id=admitted_user_id,
    )
    if checkpoint.user_id != current_principal_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    if not is_public_now:
        user = await get_user_by_flow_id_or_endpoint_name(str(flow_id))
        prepared_data = prepare_flow_build_for_user_from_cache(
            checkpoint.flow_payload,
            is_superuser=user.is_superuser,
        )
        if prepared_data is not None:
            checkpoint = checkpoint.model_copy(update={"flow_payload": prepared_data}, deep=True)
        return checkpoint, flow, user

    await authorize_public_flow_access(
        flow=flow,
        action=PublicResourceAction.EXECUTE,
        request_host=request_host,
        compatibility_grant=PublicGrantSource.A2A_AUTH_NONE,
    )
    validate_public_flow_no_code_execution(checkpoint.flow_payload)
    prepared_data = await prepare_public_flow_build(checkpoint.flow_payload)
    sanitized_data = strip_secret_field_values(prepared_data if prepared_data is not None else checkpoint.flow_payload)
    sanitized_checkpoint = checkpoint.model_copy(update={"flow_payload": sanitized_data}, deep=True)
    return sanitized_checkpoint, flow, public_execution_user()


async def _run_flow(
    flow_id: UUID,
    task_id: str,
    text: str,
    context_id: str | None,
    request_host: str | None = None,
    admitted_user_id: str | None = None,
) -> WorkflowExecutionResponse:
    """Run a flow synchronously through the v2 surface under its admitted principal.

    Anonymous A2A runs use the isolated public principal; API-key/OAuth runs
    retain their authenticated owner principal. The helpers self-manage short
    readonly sessions, so no DB session is held across the up-to-300s run.
    ``task_id`` doubles as the v2 job_id when it is a UUID (so run_id == taskId
    on the sync path); a non-UUID client task id falls back to a fresh job_id.

    The A2A ``context_id`` is namespaced under a per-(principal, flow) virtual id and
    that becomes the flow ``session_id``, so multi-turn calls sharing a contextId
    share chat memory while a contextId can never address another flow's session.
    The SDK mints a contextId when the client omits one, so each conversation gets
    its own isolated session.
    """
    # Lazy import: langflow.api.v2.workflow pulls in the execution stack and this
    # module is imported during router assembly.
    from langflow.api.v2.workflow import _apply_execution_gates, execute_sync_workflow_with_timeout

    flow = await get_flow_by_id_or_endpoint_name(str(flow_id))
    is_public_now = await _is_public_a2a_flow(flow)
    _require_admitted_a2a_principal(
        flow,
        is_public_now=is_public_now,
        admitted_user_id=admitted_user_id,
    )
    if is_public_now:
        user = public_execution_user()
        flow = await _prepare_a2a_execution_flow(flow, request_host)
    else:
        user = await get_user_by_flow_id_or_endpoint_name(str(flow_id))
        flow = await get_flow_by_id_or_endpoint_name(str(flow_id), user.id)
    # context_id is client-controlled on a public endpoint, so namespace it under a
    # per-(principal, flow) virtual id before it becomes the chat session_id: a contextId
    # can never address another flow's session. The stable anonymous id or authenticated
    # owner id folds the admitted principal into the key. The namespaced value lands in the indexed
    # MessageTable.session_id (Postgres btree entries are size-capped), so when the
    # composed key would exceed the bound, hash the contextId rather than truncating
    # (which would collide two long ids) or falling back to the shared per-flow default
    # (which would re-open the cross-caller leak). Only an absent contextId uses the default.
    namespace = str(compute_virtual_flow_id(user.id, flow_id))
    if context_id:
        scoped = scope_session_to_namespace(context_id, namespace)
        session_id = (
            scoped
            if scoped and len(scoped) <= GLOBAL_KEY_MAX_LEN
            else f"{namespace}:{hashlib.sha256(context_id.encode()).hexdigest()}"
        )
    else:
        session_id = None
    parsed = parse_workflow_run_request(
        WorkflowRunRequest(flow_id=str(flow_id), input_value=text, mode="sync", session_id=session_id)
    )
    if not is_public_now:
        # Authenticated A2A bypasses the REST host, so apply its caller-aware gates
        # here and carry the trusted payload into the shared executor. Graph-level
        # validation cannot enforce the administrator-only policy without the caller.
        parsed = _apply_execution_gates(parsed, flow, user)
    try:
        job_id = UUID(task_id)
    except ValueError:
        job_id = uuid4()
    # Bound before the v2 executor underneath binds "v2": this run arrived over A2A, and
    # outermost wins, so the operator sees the surface rather than the shared implementation.
    with execution_protocol("a2a"):
        return await execute_sync_workflow_with_timeout(
            parsed=parsed,
            flow=flow,
            job_id=job_id,
            current_user=user,
            background_tasks=BackgroundTasks(),
            http_request=None,
            # HITL: a flow with a HumanInput node durably checkpoints and returns a suspended
            # response instead of running through. Resume happens in _resume_flow.
            checkpoint_store=A2ACheckpointStore(),
            expose_error_details=False,
            # A2A is its own matrix family, and in 1.13 it resolves no user
            # connection on EITHER sub-path: public admission arrives as the
            # anonymous execution user, and the API-key/OAuth sub-path is held to
            # the same floor rather than executing as the flow owner. Widening the
            # authenticated sub-path is a contract change, not a code detail.
            execution_family=FAMILY_A2A,
        )


def _resolve_action(text: str, pending: dict[str, Any]) -> str | None:
    """The allowed HumanInput action id the reply selects, or None when it matches none.

    The node routes on an ``action_id`` (``label.lower().replace(" ", "_")``). Match the reply
    against the pause's allowed action ids, then against option labels. None means "no offered
    action", so the caller re-parks rather than taking an empty no-branch path.
    """
    allowed = pending.get("allowed_decisions") or []
    candidate = text.strip().lower().replace(" ", "_")
    if candidate in allowed:
        return candidate
    for option in pending.get("options") or []:
        if str(option.get("label", "")).strip().lower() == text.strip().lower():
            return option.get("action_id")
    return None


def _suspended_response(flow_id: UUID, task_id: str, session_id: str | None, pending: dict[str, Any]):
    return WorkflowExecutionResponse(
        flow_id=str(flow_id),
        session_id=session_id,
        job_id=task_id,
        status=JobStatus.SUSPENDED,
        human_request=pending,
    )


async def _log_a2a_resume_run(
    *,
    task_id: str,
    run_seconds: int,
    success: bool,
    error_message: str | None = None,
) -> None:
    """Record a completed A2A resume segment as a run event.

    The v2 sync and streaming paths already emit a ``RunPayload`` for every run they
    finish, and both deliberately skip the emission when the run parks for human input
    (the run is not over yet). Resume is the other half of that contract: it is the call
    that actually finishes a HITL run, and it runs through ``run_graph_internal`` rather
    than through ``execute_sync_workflow``, so without this the whole run was never
    metered. ``log_package_run`` appends to ``run_event_store`` before the do-not-track
    gate, so enterprise metering sees it even when outbound telemetry is off.

    ``run_id`` is the A2A task id, normalized the way ``_run_flow`` derives its ``job_id``
    (a UUID-shaped task id becomes its canonical string), so the two A2A segments of one
    run carry the same id and a consumer that dedups by run id counts it exactly once.
    """
    try:
        run_id = str(UUID(task_id))
    except ValueError:
        # A client task id that is not a UUID: the sync path mints a fresh job_id in that
        # case, so there is nothing to line up with; key the event on the task id itself.
        run_id = task_id
    try:
        from langflow.services.deps import get_telemetry_service
        from langflow.services.telemetry.schema import RunPayload

        telemetry = get_telemetry_service()
        if telemetry is None:
            return
        await telemetry.log_package_run(
            RunPayload(
                run_is_webhook=False,
                run_seconds=run_seconds,
                run_success=success,
                run_error_message="" if success else (error_message or "workflow error"),
                run_id=run_id,
            )
        )
    except Exception:  # noqa: BLE001
        await logger.awarning("Telemetry hook failed for A2A resume %s", task_id, exc_info=True)


async def _resume_flow(
    flow_id: UUID,
    task_id: str,
    text: str,
    request_host: str | None = None,
    admitted_user_id: str | None = None,
) -> WorkflowExecutionResponse:
    """Resume a HITL run that paused for human input, advancing to the next pause or completion.

    The A2A task id is the run id, so the parked checkpoint is loaded by it. The follow-up
    message text becomes the HumanInput decision; the restored graph re-runs from the paused
    node and either completes (checkpoint cleared) or pauses again (a new checkpoint, another
    ``input-required``). Built on lfx checkpoint primitives so it is portable to lfx serve.

    A reply that matches no offered action re-parks the task (the human can answer again) rather
    than burning it on an empty completion. The checkpoint is dropped on completion or failure,
    but a never-answered task keeps its row (no background reaper on this path yet).
    """
    store = A2ACheckpointStore()
    checkpoint = await store.load_by_run_id(task_id)
    if checkpoint is None:
        # The parked run is unrecoverable (cleared/expired); surface a failed task.
        msg = f"No resumable checkpoint for A2A task {task_id}"
        raise RuntimeError(msg)
    # Defense in depth: a task parked under one flow must not be resumable via another flow's
    # endpoint (which would run a different owner's graph). Don't delete it on mismatch.
    if checkpoint.flow_id != str(flow_id):
        msg = f"A2A task {task_id} does not belong to flow {flow_id}"
        raise RuntimeError(msg)
    checkpoint, provider_policy_flow, provider_policy_user = await _prepare_a2a_resume_checkpoint(
        flow_id,
        checkpoint,
        request_host,
        admitted_user_id,
    )

    pending = (checkpoint.pause_context or {}).get("data") or {}
    allowed = pending.get("allowed_decisions") or []
    action_id = _resolve_action(text, pending)
    if allowed and action_id is None:
        # Out-of-range answer: re-park so the human can retry, keeping the checkpoint.
        return _suspended_response(flow_id, task_id, checkpoint.session_id, pending)

    decision = {"action_id": action_id or text.strip().lower().replace(" ", "_"), "values": {}}
    # Lazy HITL timeout: if the pause elapsed, a late answer must not take the picked branch. Reroute
    # to the fallback/expired path exactly like the CLI resume loop and the background build do. No-op
    # when the node defined no timeout.
    decision = reroute_decision_on_timeout(pending, decision)
    # Shared HITL resume seam (restore + inject decision + un-build the paused vertex), so this path
    # can't drift from the CLI resume loop; see lfx.run.hitl.resume_graph_with_decision.
    graph = resume_graph_with_decision(checkpoint, store, pending.get("request_id"), decision)
    graph.session_metadata = {"source": "api"}
    # A checkpoint carries a user_id but never an execution principal, so the restored
    # graph is ``unknown()``. Recompute from the principal THIS resume was admitted
    # under (``_prepare_a2a_resume_checkpoint`` re-ran the public/owner admission
    # above), rather than trusting anything persisted with the pause.
    stamp_execution_principal(
        graph,
        execution_principal_for(FAMILY_A2A, user=provider_policy_user, flow_owner_id=provider_policy_flow.user_id),
    )

    from langflow.api.v2.workflow_execution import _resolve_execution_timeout
    from langflow.processing.process import run_graph_internal

    # Atomic claim before executing: exactly one caller may run a given parked task's approved branch.
    # Two workers handling a duplicated message/send both loaded and rebuilt the graph above (both
    # side-effect-free); the DELETE picks the single winner, and a loser bails before run_graph_internal
    # so the gated action can't fire twice (the SDK's task lock is per-process, not cross-worker). Claim
    # here, not before the build, so a build failure leaves the checkpoint recoverable. A re-pause saves
    # a fresh checkpoint under this run_id.
    if not await store.claim_by_run_id(task_id):
        # A concurrent duplicate resume already claimed this task. Signal the executor to bail
        # quietly rather than emitting a terminal FAILED that could mask the winner's completion.
        msg = f"A2A task {task_id} is already being resumed"
        raise ResumeConflictError(msg)

    # Meter this segment: a re-pause emits nothing (the run is still going, mirroring
    # execute_sync_workflow), while completion and failure each emit exactly one run event.
    # Cancellation (client disconnect, shutdown) raises asyncio.CancelledError, which derives
    # from BaseException and so never reaches the failure branch: like the streaming path, a
    # closed connection is never metered as a failed run.
    resume_start = time.perf_counter()
    try:
        # No flow_execution_span here: run_graph_internal reaches Graph.arun, which opens one.
        with (
            scoped_model_provider_policy_for_flow(
                provider_policy_flow,
                user_id=provider_policy_user.id,
                is_superuser=bool(getattr(provider_policy_user, "is_superuser", False)),
            ),
            execution_protocol("a2a"),
        ):
            run_outputs, session_id = await asyncio.wait_for(
                run_graph_internal(
                    graph,
                    str(flow_id),
                    session_id=graph.session_id,
                    inputs=[],
                    outputs=graph.get_terminal_nodes(),
                ),
                timeout=_resolve_execution_timeout(),
            )
    except GraphPausedException as exc:
        # Paused again (multi-step HITL): the new checkpoint is already saved under this run_id.
        return _suspended_response(flow_id, task_id, graph.session_id, exc.data or {})
    except Exception as exc:
        # Failure/timeout: drop the now-unusable checkpoint so it doesn't orphan a terminal task.
        await store.delete_by_run_id(task_id)
        await _log_a2a_resume_run(
            task_id=task_id,
            run_seconds=int(time.perf_counter() - resume_start),
            success=False,
            error_message=str(exc),
        )
        raise
    else:
        await _log_a2a_resume_run(
            task_id=task_id,
            run_seconds=int(time.perf_counter() - resume_start),
            success=True,
        )

    await store.delete_by_run_id(task_id)
    from langflow.api.v1.schemas import RunResponse

    run_response = RunResponse(outputs=run_outputs, session_id=session_id)
    return run_response_to_workflow_response(
        run_response=run_response,
        flow_id=str(flow_id),
        job_id=task_id,
        inputs={},
        graph=graph,
    )


def _admitted_principal_scope(context: ServerCallContext) -> str:
    """Return the immutable server-admitted principal for a mounted A2A request."""
    state = getattr(context, "state", None) or {}
    admitted_user_id = state.get("admitted_user_id")
    if admitted_user_id is not None:
        return str(admitted_user_id)
    if state.get("flow_id"):
        msg = "A2A request context is missing its admitted principal"
        raise RuntimeError(msg)
    # Protocol-store unit uses without a mounted flow retain the SDK's native
    # owner resolver; real per-flow HTTP requests always take the branch above.
    return resolve_user_scope(context)


def _push_config_scope(context: ServerCallContext) -> str:
    """Key push configs by (admitted principal, flow) across auth-mode transitions.

    Both values come from server-authenticated call-context state. Only the
    user-callable set/get/list/delete paths are scoped; dispatch fans out by
    task_id via ``get_info_for_dispatch`` and is unaffected.
    """
    return f"{_admitted_principal_scope(context)}:{context.state.get('flow_id', '')}"


class _SafePushConfigStore(InMemoryPushNotificationConfigStore):
    """Push-notification config store that SSRF-guards the webhook URL at registration.

    The webhook target is caller-controlled on a public endpoint, so reject one that
    resolves to a private/loopback/link-local address before storing it (rather than
    letting the sender POST there). In-memory + per-worker for now; durable cross-worker
    push configs are a later slice (like the streaming queue manager).
    """

    async def set_info(self, task_id: str, notification_config: pb.TaskPushNotificationConfig, context) -> None:
        try:
            await validate_webhook_url(notification_config.url)
        except ValueError as exc:
            raise InvalidParamsError(message=str(exc)) from exc
        await super().set_info(task_id, notification_config, context)


class _SafePushNotificationSender(BasePushNotificationSender):
    """Re-validate + DNS-pin the webhook at dispatch, closing the registration-time rebind gap.

    ``_SafePushConfigStore`` validates at registration, but a host can re-resolve to a
    private/metadata IP afterwards (DNS rebinding). Re-resolve here and pin the connection
    to the just-validated IPs (via the shared SSRF transport) so a rebind can't land on an
    internal address. A webhook that now resolves to a blocked address is dropped (logged),
    matching the SDK's swallow-and-return-False on a failed send.
    """

    async def _dispatch_notification(self, event, push_info, task_id) -> bool:
        url = push_info.url
        try:
            validated_ips = await validate_webhook_url(url)
        except ValueError:
            logger.warning("A2A push webhook for task %s blocked by SSRF check: %s", task_id, url)
            return False
        # Pin by the exact host httpx connects to (IDNA/punycode raw_host) -- the same
        # derivation validate_webhook_url resolved -- so the pin key can't diverge from the
        # connected host for an IDN webhook (which would silently bypass the pin).
        hostname = webhook_pin_host(url)
        if not (validated_ips and hostname):
            # Private webhooks allowed / allowlisted host / protection off: nothing to pin.
            return await super()._dispatch_notification(event, push_info, task_id)
        # ponytail: per-dispatch client so DNS is pinned to the IPs just validated for this
        # host; reuse the SDK's exact POST (token header, error swallow) via a bound sender.
        async with create_ssrf_protected_client(
            hostname=hostname, validated_ips=validated_ips, timeout=_PUSH_TIMEOUT
        ) as client:
            pinned = BasePushNotificationSender(client, self._config_store)
            return await pinned._dispatch_notification(event, push_info, task_id)  # noqa: SLF001


class A2ACheckpointStore(CheckpointStore):
    """DB-backed graph checkpoint store for A2A HITL resume, keyed by ``run_id`` (the task id).

    The graph saves a checkpoint here when a HumanInput node pauses; resume reads it back by
    run id. ``GraphCheckpoint`` round-trips through JSON, so it lives in one ``a2a_checkpoints``
    row. Only ``save`` / ``load_by_run_id`` / ``delete_by_run_id`` are used; the id/session
    lookups would scan the table and aren't on any A2A path, so they raise. lfx-portable:
    ``session_scope`` + one SQLModel table, no langflow job machinery.
    """

    async def save(self, checkpoint: GraphCheckpoint) -> None:
        blob: dict[str, Any] = checkpoint.model_dump(mode="json")
        async with session_scope() as session:
            row = await session.get(A2ACheckpoint, checkpoint.run_id)
            if row is None:
                session.add(A2ACheckpoint(run_id=checkpoint.run_id, checkpoint=blob))
            else:
                row.checkpoint = blob  # fresh dict reference flags the JSON column dirty

    async def load_by_run_id(self, run_id: str) -> GraphCheckpoint | None:
        async with session_scope_readonly() as session:  # pure read, no commit
            row = await session.get(A2ACheckpoint, run_id)
            blob = row.checkpoint if row is not None else None
        return GraphCheckpoint.model_validate(blob) if blob is not None else None

    async def delete_by_run_id(self, run_id: str) -> None:
        async with session_scope() as session:
            row = await session.get(A2ACheckpoint, run_id)
            if row is not None:
                await session.delete(row)

    async def claim_by_run_id(self, run_id: str) -> bool:
        """Atomically claim the parked checkpoint so exactly one caller may resume the task.

        A single conditional ``DELETE ... WHERE run_id = ?`` (not the read-then-delete of
        ``delete_by_run_id``): two workers handling a duplicated ``message/send`` both loaded this
        checkpoint, but only the one whose DELETE removes the row (rowcount 1) wins and runs the
        approved branch; the loser backs off, so the gated action can't fire twice. Atomic on both
        SQLite (writer-serialized) and Postgres (row lock), unlike ``SELECT ... FOR UPDATE`` which is
        a no-op on SQLite.
        """
        async with session_scope() as session:
            result = await session.execute(delete(A2ACheckpoint).where(A2ACheckpoint.run_id == run_id))
            return (result.rowcount or 0) == 1

    async def load(self, checkpoint_id: str) -> GraphCheckpoint | None:
        # A2A resolves by run_id (== task id); a by-checkpoint-id lookup isn't mounted.
        raise NotImplementedError

    async def delete(self, checkpoint_id: str) -> None:
        raise NotImplementedError

    async def list_by_session(self, session_id: str) -> list[GraphCheckpoint]:
        raise NotImplementedError


# MessageToDict serializes the enum by name, so a stored blob's state is e.g. "TASK_STATE_CANCELED".
_TERMINAL_STATE_NAMES = {pb.TaskState.Name(state) for state in TERMINAL_TASK_STATES}
# The states a run ends with. One that waits for a person or for a sign-in has stopped as well, until it is answered.
_RUN_OVER_STATE_NAMES = _TERMINAL_STATE_NAMES | {
    pb.TaskState.Name(pb.TaskState.TASK_STATE_INPUT_REQUIRED),
    pb.TaskState.Name(pb.TaskState.TASK_STATE_AUTH_REQUIRED),
}


def _task_state(blob: dict[str, Any] | None) -> str | None:
    """The stored task blob's state (MessageToDict enum name, e.g. ``TASK_STATE_CANCELED``), or None."""
    return (blob.get("status") or {}).get("state") if blob else None


def _task_scope(context: ServerCallContext) -> str:
    """Principal key for the durable task store, scoped to the flow.

    Folding both the canonical path ``flow_id`` and immutable HTTP-gate principal
    into the key prevents cross-flow and protected/public transition access. Falls
    back to the SDK owner scope only for protocol-store use without a mounted flow.

    Delimited by ':' like ``_push_config_scope``: the flow_id prefix is a UUID (no ':'), so the key
    is unambiguous, and it avoids a NUL byte that Postgres text columns reject at write time.
    """
    owner = _admitted_principal_scope(context)
    flow_id = (getattr(context, "state", None) or {}).get("flow_id")
    return f"{flow_id}:{owner}" if flow_id else owner


def _legacy_public_task_scope(context: ServerCallContext) -> str | None:
    """Return the pre-public-principal task scope for anonymous mounted requests.

    Before public A2A requests received a stable admitted principal, their SDK
    owner scope was empty and durable rows were stored as ``<flow_id>:``. Keep
    that read-only compatibility path restricted to the same flow and the
    anonymous public principal; protected callers must never inherit it.
    """
    state = getattr(context, "state", None) or {}
    flow_id = state.get("flow_id")
    if flow_id and _admitted_principal_scope(context) == str(PUBLIC_ANONYMOUS_ACTOR_ID):
        return f"{flow_id}:"
    return None


class DurableTaskStore(TaskStore):
    """DB-backed A2A task store keyed by ``(task_id, admitted principal + flow)``.

    One short session per op, so tasks survive a restart and are shared across workers
    (unlike the SDK in-memory store). The whole proto Task is stored as one JSON blob
    since the mounted surface only does point lookups by id.
    """

    async def save(self, task: pb.Task, context: ServerCallContext) -> None:
        owner = _task_scope(context)
        blob: dict[str, Any] = MessageToDict(task)
        async with session_scope() as session:
            # Lock the row so a completion racing a cancel can't read stale state and then clobber
            # the terminal state (Postgres row lock; a no-op on SQLite, which serializes writers).
            row = await session.get(A2ATask, (task.id, owner), with_for_update=True)
            existing_state = _task_state(row.task) if row is not None else None
            if row is None:
                session.add(A2ATask(id=task.id, owner=owner, task=blob))
            elif existing_state in _TERMINAL_STATE_NAMES and _task_state(blob) != existing_state:
                # Terminal is final: once a task reaches a terminal state, a later save carrying a
                # different state must not transition it. Covers both race orders of a cancel against
                # a completion (a forced CANCELED arriving after COMPLETED persisted, or a late
                # completion arriving after CANCELED). The state that landed first wins.
                pass
            else:
                row.task = blob  # fresh dict reference flags the JSON column dirty
        state = _task_state(blob)
        # Told to the run that holds a place in a migration pause for this task. The run decides whether
        # this save is the one it ends with.
        task_saved(task.id, state, run_over=state in _RUN_OVER_STATE_NAMES)

    async def get(self, task_id: str, context: ServerCallContext) -> pb.Task | None:
        owner = _task_scope(context)
        async with session_scope_readonly() as session:  # pure read, no commit
            row = await session.get(A2ATask, (task_id, owner))
            if row is None:
                legacy_public_owner = _legacy_public_task_scope(context)
                if legacy_public_owner is not None:
                    row = await session.get(A2ATask, (task_id, legacy_public_owner))
            blob = row.task if row is not None else None
        if blob is None:
            return None
        task = pb.Task()
        ParseDict(blob, task)
        return task

    async def list(self, params: pb.ListTasksRequest, context: ServerCallContext) -> pb.ListTasksResponse:
        # ponytail: tasks/list isn't routed this slice; implement it (and decompose
        # context_id/status into columns) when F5/F7 mount a list/filter path.
        raise NotImplementedError

    async def delete(self, task_id: str, context: ServerCallContext) -> None:
        # ponytail: no mounted path calls delete this slice.
        raise NotImplementedError


# Shared durable task store: read/written by the SDK handler and by _DurableCancelHandler, which
# forces a terminal CANCELED into it so tasks/cancel works for parked tasks and can't be lost to an
# event-queue close.
_TASK_STORE = DurableTaskStore()


class _DurableCancelHandler(DefaultRequestHandler):
    """Make tasks/cancel terminal, including for parked tasks the SDK won't touch.

    The V2 handler only preempts a *live* producer (ActiveTask.cancel no-ops once the producer has
    finished), so cancelling a parked input-required task returns it unchanged, and cancelling a live
    run whose queue closed can leave it stuck 'working'. After delegating (which still preempts a live
    producer same-worker), force CANCELED into the returned task and the durable store so the state is
    terminal for both cases. A run on another worker still can't be preempted (LE-1699).
    """

    async def on_cancel_task(self, params, context: ServerCallContext):
        # The in-memory ActiveTaskRegistry is keyed by task id only, not flow, so without this a
        # cancel could reach a task created under a different flow's endpoint. Gate on the
        # flow-scoped store: a task this flow can't see is "not found" here (and we never reveal
        # that it exists under another flow).
        if await _TASK_STORE.get(params.id, context) is None:
            raise TaskNotFoundError
        task = await super().on_cancel_task(params, context)
        if task is None:
            return None
        # Terminal but not CANCELED: the run actually finished (a registry-resident task in the
        # async-cleanup window, or one a stream subscriber still pins) and the SDK returned it
        # terminal-but-uncanceled instead of raising. Match the SDK's cold path and refuse, rather
        # than clobbering a real COMPLETED/FAILED with CANCELED in the store.
        if task.status.state in TERMINAL_TASK_STATES and task.status.state != pb.TaskState.TASK_STATE_CANCELED:
            raise TaskNotCancelableError
        # Not yet CANCELED (the SDK left a parked task unchanged): force terminal CANCELED into the
        # returned task and the durable store.
        if task.status.state != pb.TaskState.TASK_STATE_CANCELED:
            task.status.state = pb.TaskState.TASK_STATE_CANCELED
            await _TASK_STORE.save(task, context)
        # The task is now CANCELED (whether the SDK cancelled a live/parked producer or we forced it).
        # Drop any HITL checkpoint: it is keyed by task id and is the cross-worker resume gate, so
        # without this a follow-up message routed to a worker whose in-memory task still looks parked
        # would reload it and resume a cancelled run. delete_by_run_id is a no-op with no checkpoint.
        await A2ACheckpointStore().delete_by_run_id(params.id)
        return task

    async def on_subscribe_to_task(self, params, context: ServerCallContext):
        # Reattach to a still-streaming run, but only when there is genuinely a live producer to tail
        # in THIS worker. Two gates, both required:
        #   1. Flow-scoped store: a task this flow can't see is "not found" (same as on_cancel_task);
        #      never reveal that it exists under another flow, and keep the store off the delegate path.
        #   2. Live producer: the SDK's subscribe() taps the task's event queue and waits, so for a
        #      parked (input-required), terminal, or run-on-another-worker task it blocks forever and
        #      leaks an ActiveTask. Require both a WORKING durable state and a live registry entry
        #      before delegating; otherwise return the spec error and let tasks/get read it back.
        stored = await _TASK_STORE.get(params.id, context)
        if stored is None:
            raise TaskNotFoundError
        active = await self._active_task_registry.get(params.id)
        if stored.status.state != pb.TaskState.TASK_STATE_WORKING or active is None:
            msg = f"Task {params.id} has no active stream to resubscribe to"
            raise UnsupportedOperationError(message=msg)
        async for event in super().on_subscribe_to_task(params, context):
            yield event


# One shared httpx client sends webhooks; a short timeout so a slow/hostile webhook
# can't tie up the run. Created at import (no I/O) and reused across requests; closed
# from the app lifespan via close_push_client(). The sender re-validates and DNS-pins
# each webhook at dispatch (per-dispatch client), so this shared client only carries
# the no-pin path (private webhooks allowed / allowlisted host / SSRF protection off).
_PUSH_TIMEOUT = 10.0
_PUSH_HTTP_CLIENT = httpx.AsyncClient(timeout=_PUSH_TIMEOUT)
_PUSH_CONFIG_STORE = _SafePushConfigStore(owner_resolver=_push_config_scope)
_PUSH_SENDER = _SafePushNotificationSender(_PUSH_HTTP_CLIENT, _PUSH_CONFIG_STORE)


async def close_push_client() -> None:
    """Close the shared push-notification webhook client. Wired into the app lifespan."""
    await _PUSH_HTTP_CLIENT.aclose()


# One shared handler/store/dispatcher serve every flow; the per-request flow_id
# selects the flow. The handler card carries only capabilities the SDK reads to gate
# methods: streaming=True admits message/stream + tasks/resubscribe; push_notifications=True
# admits the tasks/pushNotificationConfig methods. The real per-flow discovery card is the
# GET route. The stores do no DB work at construction, so the import-time singletons are safe.
# ponytail: streaming emits the run's lifecycle events (submitted -> working ->
# artifact -> completed) as SSE; per-token deltas would inject a stream_flow callable
# into the executor. tasks/resubscribe is best-effort same-worker live re-attach (the
# default in-memory QueueManager); a terminal or cross-worker task returns a spec error
# and tasks/get covers terminal reads. Push configs are in-memory per-worker; durable
# cross-worker re-attach and push delivery are a later slice.
_HANDLER = _DurableCancelHandler(
    agent_executor=FlowAgentExecutor(_run_flow, _resume_flow),
    task_store=_TASK_STORE,
    agent_card=pb.AgentCard(capabilities=pb.AgentCapabilities(streaming=True, push_notifications=True)),
    push_config_store=_PUSH_CONFIG_STORE,
    push_sender=_PUSH_SENDER,
)


class _SpecErrorAdapter(JSONRPC03Adapter):
    """Preserve spec JSON-RPC error codes on the v0.3 compat surface.

    The base adapter's ``handle_request`` has a catch-all that wraps every exception in
    ``InternalError`` (-32603), so a deliberately-raised ``A2AError`` (``TaskNotFoundError`` -32001,
    ``TaskNotCancelableError`` -32002, ``UnsupportedOperationError`` -32004, ``InvalidParamsError``
    -32602) reaches the wire as a generic internal error and a conforming client can't distinguish
    "no such task" from "the agent broke". Catch ``A2AError`` in the non-streaming path and map it
    through the SDK's own ``JSON_RPC_ERROR_CODE_MAP`` before the catch-all sees it. Unknown
    ``A2AError`` subclasses fall through to the base -32603. The streaming path (``message/stream`` /
    ``tasks/resubscribe``) still collapses its error frame to -32603 in the SDK's stream generator;
    fixing that means reimplementing that generator, tracked separately.
    """

    async def _process_non_streaming_request(self, request_id, request_obj, context):
        try:
            return await super()._process_non_streaming_request(request_id, request_obj, context)
        except A2AError as exc:
            code = _A2A_ERROR_CODES.get(type(exc))
            if code is None:
                raise  # unknown A2AError: let the base catch-all map it to -32603
            return self._generate_error_response(
                request_id, CoreJSONRPCError(code=code, message=str(exc) or type(exc).__name__)
            )


_DISPATCHER = JsonRpcDispatcher(
    request_handler=_HANDLER,
    context_builder=_FlowContextBuilder(),
    # routes spec method names: message/send, message/stream, tasks/get, tasks/cancel,
    # tasks/resubscribe, tasks/pushNotificationConfig/{set,get,list,delete}
    enable_v0_3_compat=True,
)
# enable_v0_3_compat builds the compat adapter internally with no injection hook, so re-tag the
# built instance to preserve spec error codes (keeps its constructed handler/context state intact).
if _DISPATCHER._v03_adapter is not None:  # noqa: SLF001 - no public accessor for the compat adapter
    _DISPATCHER._v03_adapter.__class__ = _SpecErrorAdapter  # noqa: SLF001


# The flag guard is a route dependency so it runs BEFORE the CurrentActiveUser auth dependency
# (FastAPI resolves decorator dependencies first): a disabled route must look unmounted (404) to an
# anonymous caller, not leak a 403 from auth resolving ahead of an in-body flag check.
@router.get("/agents", dependencies=[Depends(_require_a2a_enabled)])
async def list_a2a_agents(request: Request, session: DbSession, current_user: CurrentActiveUser) -> list[dict]:
    """List the caller's own A2A-published agent flows, each with its agent-card URL.

    Authenticated and owner-scoped, mirroring the MCP-projects catalog: a public cross-user
    directory would strip the per-flow card's unguessable-id obscurity and expose other users'
    agents, so this enumerates only the calling user's agents. Each ``cardUrl`` is the public
    discovery entry point an orchestrator fetches per agent.
    """
    base = str(request.base_url).rstrip("/")
    owned_clause = Flow.user_id == current_user.id
    visibility = await visible_scope_prefilter(current_user, resource_type="flow", act=FlowAction.READ)
    if visibility is not None:
        canonical_workspace = case(
            (col(Flow.folder_id).is_not(None), Folder.workspace_id),
            else_=Flow.workspace_id,
        )
        stmt = restrict_to_owned_or_visible_scope(
            select(Flow).outerjoin(Folder, Folder.id == Flow.folder_id),
            id_column=Flow.id,
            owner_clause=owned_clause if visibility.intersections or await should_apply_owner_override() else false(),
            workspace_expression=canonical_workspace,
            project_column=Flow.folder_id,
            visibility=visibility,
        )
    else:
        stmt = select(Flow).where(owned_clause)
    flows = (await session.exec(stmt.where(Flow.flow_type == FlowType.AGENT))).all()
    if visibility is None:
        flows = await filter_visible_resources(
            current_user,
            resource_type="flow",
            candidates=list(flows),
            domain_extractor=lambda flow: _resolve_authz_domain(flow.workspace_id, flow.folder_id),
            owner_extractor=lambda flow: flow.user_id,
            act=FlowAction.READ,
        )
    # a2a_enabled is bool|None; filter truthiness in Python, matching the card route's gate.
    return [
        {
            "id": str(flow.id),
            "name": flow.name,
            "description": flow.description,
            "cardUrl": f"{base}/api/v1/a2a/{flow.id}/.well-known/agent-card.json",
        }
        for flow in flows
        if flow.a2a_enabled
    ]


@router.get("/{flow_id}/.well-known/agent-card.json")
async def get_agent_card(
    flow_id: UUID,
    request: Request,
    session: DbSession,
    current_user: Annotated[User | None, Depends(get_current_user_optional)],
) -> dict:
    """Serve an enabled agent's card to callers authorized to read it."""
    _require_a2a_enabled()

    flow = (await session.exec(select(Flow).where(Flow.id == flow_id))).first()
    if flow is None or flow.flow_type != FlowType.AGENT or not flow.a2a_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    anonymous_allowed = False
    if await folder_auth_type(flow, session) == "none":
        try:
            await authorize_public_flow_access(
                flow=flow,
                action=PublicResourceAction.READ,
                request_host=request.url.hostname,
                compatibility_grant=PublicGrantSource.A2A_AUTH_NONE,
                session=session,
            )
        except HTTPException as exc:
            if exc.status_code != status.HTTP_404_NOT_FOUND:
                raise
        else:
            anonymous_allowed = True
    if not anonymous_allowed:
        if current_user is None or not current_user.is_active:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
        flow = await get_authorized_flow_for_read(flow_id, current_user, session)

    rpc_url = str(request.base_url).rstrip("/") + f"/api/v1/a2a/{flow_id}/jsonrpc"
    return await build_agent_card(flow, rpc_url=rpc_url, session=session)


@router.post("/{flow_id}/jsonrpc")
async def a2a_jsonrpc(flow_id: UUID, request: Request) -> Response:
    """Serve the A2A JSON-RPC surface (message/send, message/stream, tasks/get, tasks/resubscribe) for an agent flow.

    Gated like the card route; apikey-folder flows additionally require a valid owner
    key (401). The flow runs as its owner. Returns the SDK's JSON-RPC response (HTTP 200
    even for JSON-RPC-level errors). No ``DbSession`` dependency here: holding a session
    open across the run would fight the v2 surface's lock-avoidance design, and the
    gate/run resolve from flow_id via short self-managed sessions.
    """
    _require_a2a_enabled()

    try:
        # Gate on the flow itself (resolve by PK, owner-agnostic), like the card
        # route. _run_flow resolves the principal for the actual run.
        flow = await get_flow_by_id_or_endpoint_name(str(flow_id))
        if flow.flow_type != FlowType.AGENT or not flow.a2a_enabled:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

        # apikey-folder flows require a valid owner key here (401); "none" stays
        # public. Runs after the 404 gate, so disabled/non-agent/unknown flows
        # never reach a 401.
        admitted_user = await _enforce_a2a_auth(flow, request)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            # Unknown, unpublished, revoked, plugin-denied, and existing but
            # non-agent flows must have the exact same transport response.
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found") from exc
        raise
    request.state.a2a_admitted_user_id = str(
        admitted_user.id if admitted_user is not None else PUBLIC_ANONYMOUS_ACTOR_ID
    )

    return await _DISPATCHER.handle_requests(request)
