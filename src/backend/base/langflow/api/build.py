import asyncio
import json
import time
import traceback
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from functools import partial, wraps
from typing import Any

from fastapi import BackgroundTasks, HTTPException, Response
from lfx.exceptions.tweaks import TweakRefusedError
from lfx.graph.exceptions import GraphPausedException
from lfx.graph.graph.base import Graph
from lfx.graph.graph.unbuilt_terminals import never_built_message, never_built_terminal_ids
from lfx.graph.utils import log_vertex_build
from lfx.log.logger import logger
from lfx.processing.process import process_tweaks_on_graph, validate_targeted_inputs
from lfx.schema.legacy_render import project_payload_to_v1
from lfx.schema.schema import InputValueRequest
from lfx.utils.file_path_security import LocalFileAccessError
from lfx.utils.flow_validation import prepare_flow_build_for_user
from sqlmodel import select

from langflow.api.disconnect import DisconnectHandlerStreamingResponse
from langflow.api.utils import (
    EventDeliveryType,
    build_graph_from_data,
    build_graph_from_db,
    format_elapsed_time,
    format_exception_message,
    get_top_level_vertices,
    parse_exception,
)
from langflow.api.utils.execution_errors import error_details_for_client, error_for_client, error_for_message
from langflow.api.utils.execution_principal import (
    FAMILY_INTERACTIVE_CHAT,
    execution_principal_for,
    stamp_execution_principal,
)
from langflow.api.v1.schemas import (
    FlowDataRequest,
    ResultDataResponse,
    VertexBuildResponse,
)
from langflow.events.event_manager import EventManager
from langflow.exceptions.api import WorkflowServiceUnavailableError
from langflow.exceptions.component import ComponentBuildError
from langflow.schema.message import ErrorMessage
from langflow.schema.schema import OutputValue
from langflow.services.auth.context import AUTH_METHOD_API_KEY, get_current_auth_context
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.jobs.model import JobStatus, JobType
from langflow.services.database.models.user.model import User, UserRead
from langflow.services.deps import (
    get_chat_service,
    get_job_service,
    get_memory_base_service,
    get_task_service,
    get_telemetry_service,
    session_scope,
)
from langflow.services.job_queue.service import JobQueueNotFoundError, JobQueueService
from langflow.services.model_provider_policy_scope import scoped_model_provider_policy_for_flow
from langflow.services.telemetry.schema import (
    ComponentInputsPayload,
    ComponentPayload,
    PlaygroundPayload,
)

# Interval (seconds) at which the streaming response's heartbeat refreshes
# the polling-watchdog activity key. Exposed at module scope so tests can
# patch it down for fast verification of the heartbeat task itself.
STREAMING_ACTIVITY_REFRESH_S = 10.0


def _hitl_gate_label(action_id: str, options: list[dict] | None = None) -> str:
    """Gate span suffix reflecting the chosen action; actions are user-defined, not a fixed approve/reject binary."""
    for option in options or []:
        if isinstance(option, dict) and str(option.get("action_id")) == action_id:
            label = str(option.get("label") or "").strip()
            if label:
                return label
    return action_id.replace("_", " ").strip().title() or "Resolved"


def _project_event_to_v1(raw: str) -> str:
    """Render an ``add_message`` event's content_blocks/text to the v1 shape.

    The v1 build stream ships ``message.model_dump()`` raw, which carries the new
    content_blocks union. Re-project it to the release-1.11.0 shape before it
    reaches a v1 client, so the v1 SSE stays byte-compatible. The v2 (AG-UI) path
    drains a different queue and never passes through here. The substring guard
    skips the JSON round-trip for every non-add_message event (tokens, vertex
    builds, end, ...).
    """
    if "add_message" not in raw:
        return raw
    body = raw.rstrip("\n")
    try:
        event = json.loads(body)
    except (ValueError, TypeError):
        return raw
    data = event.get("data")
    if event.get("event") != "add_message" or not isinstance(data, dict) or "content_blocks" not in data:
        return raw
    # ``message.model_dump()`` carries content_blocks at BOTH ``data.content_blocks``
    # and ``data.data.content_blocks`` (Message subclasses Data, so the dump mirrors
    # it). Recurse over the whole payload so every copy is projected to the v1 shape
    # and the co-located non-string text is coerced, matching what /run already does.
    event["data"] = project_payload_to_v1(data)
    return json.dumps(event) + "\n\n"


def _vertex_build_data_for_event(response: VertexBuildResponse, *, redact_build_params: bool) -> dict:
    """Serialize a vertex event while withholding raw parameters from shared callers."""
    build_data = json.loads(response.model_dump_json())
    if redact_build_params:
        build_data["params"] = None
    return build_data


def _output_meta_for_vertex(graph: Graph, vertex_id: str) -> dict:
    """Authoritative per-output metadata for the v2 ``output`` stream event.

    Sourced from the real graph vertex (the only place ``display_name`` /
    ``is_output`` / declared output types are authoritative) so the streamed
    ``OutputEvent`` matches the sync ``outputs[id]`` ``ComponentOutput``. Shipped as
    an additive ``output_meta`` key on ``end_vertex``; existing consumers read
    ``build_data`` and ignore this. ``is_terminal`` mirrors the sync ``outputs`` set
    so the stream emits an ``output`` event for exactly the same components.
    """
    vertex = graph.get_vertex(vertex_id)
    output_types = vertex.outputs[0].get("types", []) if (vertex.outputs and len(vertex.outputs) > 0) else []
    try:
        terminal_ids = set(graph.get_terminal_nodes())
    except AttributeError:
        terminal_ids = {v.id for v in graph.vertices if not graph.successor_map.get(v.id, [])}
    return {
        "component_id": vertex.id,
        "display_name": vertex.display_name or vertex.vertex_type,
        "vertex_type": vertex.vertex_type,
        "is_output": bool(vertex.is_output),
        "is_terminal": vertex_id in terminal_ids,
        "output_types": output_types,
    }


def _rerun_non_input_predecessors(graph: Graph, vertex_id: str) -> None:
    """Un-build only the upstream producers whose live output was dropped from the checkpoint.

    A checkpoint cannot serialize non-JSON outputs (Tools, model clients), so a producer of one of
    those must re-run on resume to regenerate it. Producers whose output round-tripped (e.g. an
    Agent's ``Message``) keep their restored result — re-running them would re-bill the LLM call and
    re-fire side-effecting tools. The dropped set is computed at restore; if it's empty (no live
    objects were dropped) nothing re-runs. Input vertices (e.g. Chat Input) are never re-run.
    The whole predecessor chain is still walked so a dropped producer behind a restored one is found.
    """
    dropped: set[str] = getattr(graph, "checkpoint_opaque_dropped_ids", set())
    visited: set[str] = set()
    stack = list(graph.predecessor_map.get(vertex_id, []))
    while stack:
        pred_id = stack.pop()
        if pred_id in visited:
            continue
        visited.add(pred_id)
        try:
            pred = graph.get_vertex(pred_id)
        except ValueError:
            continue
        if pred.is_input:
            continue
        # Stop at a built, round-tripped producer: its output is valid, so re-running its producers is
        # wasted work and, for an Agent, re-bills the LLM and re-emits its message on every later resume.
        will_run = pred_id in dropped or not pred.built
        if pred_id in dropped:
            pred.built = False
        if will_run:
            stack.extend(graph.predecessor_map.get(pred_id, []))


def _log_component_input_telemetry(
    vertex,
    vertex_id: str,
    component_run_id: str,
    background_tasks: BackgroundTasks,
    telemetry_service,
) -> None:
    """Log component input telemetry if available."""
    if hasattr(vertex, "custom_component") and vertex.custom_component:
        inputs_dict = vertex.custom_component.get_telemetry_input_values()
        if inputs_dict:
            background_tasks.add_task(
                telemetry_service.log_package_component_inputs,
                ComponentInputsPayload(
                    component_run_id=component_run_id,
                    component_id=vertex_id,
                    component_name=vertex_id.split("-")[0],
                    component_inputs=inputs_dict,
                ),
            )


def _requires_api_key_admission() -> bool:
    """Keep every database-key build bound to its credential while it is queued."""
    context = get_current_auth_context()
    return (
        context is not None
        and context.method == AUTH_METHOD_API_KEY
        and (context.api_key_source != "env" or context.api_key_restricted)  # pragma: allowlist secret
    )


async def _execute_admitted_build(job_service, job_id: uuid.UUID, **kwargs) -> None:
    async def run() -> None:
        from langflow.services.auth.api_key_context import refresh_database_api_key_user

        kwargs["current_user"] = await refresh_database_api_key_user(kwargs["current_user"])
        await generate_flow_events(job_id=job_id, propagate_pause=True, **kwargs)

    try:
        await job_service.execute_with_status(
            job_id,
            run,
            keep_alive=True,
        )
    except GraphPausedException:
        # The driver already emitted the approval card and stream sentinel.
        # No durable runner owns this legacy queue callback's pause transition.
        await job_service.update_job_status(job_id, JobStatus.SUSPENDED)
        return


async def _run_background_tasks_isolated(background_tasks: BackgroundTasks) -> None:
    """Run every queued callback once; a failing callback does not stop the ones after it."""
    while background_tasks.tasks:
        # Take the batch first so a callback that queues more work is picked up by the next pass.
        batch, background_tasks.tasks = background_tasks.tasks, []
        for task in batch:
            try:
                await task()
            except Exception:  # noqa: BLE001 - one optional side effect must not discard the rest
                await logger.aexception("Flow build background callback failed")


async def _drain_job_background_tasks(background_tasks: BackgroundTasks) -> None:
    """Finish the job's queued callbacks even if the job is cancelled while they run.

    Cancelling the job during the drain (more than once, if need be) does not
    interrupt the callbacks; the job still ends cancelled once they finish.
    """
    drain = asyncio.create_task(_run_background_tasks_isolated(background_tasks))
    cancelled: asyncio.CancelledError | None = None
    while not drain.done():
        try:
            # asyncio.wait, unlike awaiting the task, does not forward a cancel into it.
            await asyncio.wait({drain})
        except asyncio.CancelledError as exc:
            cancelled = exc
    if cancelled is not None:
        raise cancelled


async def _run_build_with_job_background_tasks(
    build_task: Callable[..., Awaitable[None]],
    background_tasks: BackgroundTasks,
    **kwargs: Any,
) -> None:
    """Run a detached build with a callback queue whose lifetime is the job's, not the request's."""
    try:
        await build_task(background_tasks=background_tasks, **kwargs)
    finally:
        await _drain_job_background_tasks(background_tasks)


async def start_flow_build(
    *,
    flow_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    inputs: InputValueRequest | None,
    data: FlowDataRequest | None,
    files: list[str] | None,
    stop_component_id: str | None,
    start_component_id: str | None,
    log_builds: bool,
    current_user: User | UserRead,
    provider_policy_flow: Flow,
    queue_service: JobQueueService,
    flow_name: str | None = None,
    source_flow_id: uuid.UUID | None = None,
    source_flow_owner_id: uuid.UUID | None = None,
    expose_error_details: bool = False,
    execution_family: str = FAMILY_INTERACTIVE_CHAT,
    redact_build_params: bool = False,
) -> str:
    """Start the flow build process by setting up the queue and starting the build task.

    Args:
        flow_id: The flow ID used for tracking, sessions, and messages.
        background_tasks: The request's FastAPI background tasks. The build runs
            after the response is sent, when FastAPI has already executed this
            queue, so the job gets its own queue of the same class (keeping
            per-vertex log limiting) and drains it when the job ends.
        inputs: Optional input values for the flow.
        data: Optional flow data request.
        files: Optional list of file paths.
        stop_component_id: Optional component ID to stop at.
        start_component_id: Optional component ID to start from.
        log_builds: Whether to log build events.
        current_user: The currently authenticated user.
        provider_policy_flow: Server-loaded flow whose project/workspace scope
            governs provider use for the queued graph.
        queue_service: The job queue service instance.
        flow_name: Optional flow name override.
        source_flow_id: If provided, the actual flow ID to load from DB.
            Used by public flows where flow_id is a virtual UUID for session isolation
            but the flow data must be loaded from the original flow in the database.
        source_flow_owner_id: Stored owner of the source flow, used to gate owner-scoped side effects.
        expose_error_details: Whether client events may include component errors and tracebacks.
        execution_family: The caller's row in ``scripts/ci/execution_principal_matrix.json``
            (interactive_chat, legacy_public_chat, or voice). It decides the identity the
            built graph resolves connections under.
        redact_build_params: Hide raw vertex parameters from non-owner event consumers.

    Returns:
        the job_id.
    """
    # Reject before allocating a queue or starting the background build. Once a
    # job id has been returned, a policy refusal can only arrive as an event on
    # an HTTP 200 rather than the documented structured 422.
    validate_targeted_inputs([inputs] if inputs is not None else None)

    job_id = str(uuid.uuid4())
    admitted_job_service = None
    admitted = False
    task_coro = None
    try:
        build_task = generate_flow_events
        if _requires_api_key_admission():
            admitted_job_service = get_job_service()
            durable_job_id = uuid.UUID(job_id)
            await admitted_job_service.create_job(
                job_id=durable_job_id,
                flow_id=provider_policy_flow.id,
                user_id=current_user.id,
                job_type=JobType.WORKFLOW,
                heartbeat=True,
            )
            admitted = True
            # Revalidate before graph construction. The driver reuses this row
            # and leaves status ownership with the outer job-service wrapper.
            build_task = partial(
                _execute_admitted_build,
                admitted_job_service,
                durable_job_id,
            )
        _, event_manager = queue_service.create_queue(job_id)
        task_coro = _run_build_with_job_background_tasks(
            build_task,
            type(background_tasks)() if background_tasks is not None else BackgroundTasks(),
            flow_id=flow_id,
            event_manager=event_manager,
            inputs=inputs,
            data=data,
            files=files,
            stop_component_id=stop_component_id,
            start_component_id=start_component_id,
            log_builds=log_builds,
            current_user=current_user,
            provider_policy_flow=provider_policy_flow,
            flow_name=flow_name,
            source_flow_id=source_flow_id,
            source_flow_owner_id=source_flow_owner_id,
            expose_error_details=expose_error_details,
            execution_family=execution_family,
            redact_build_params=redact_build_params,
        )
        queue_service.start_job(job_id, task_coro)
    except Exception as e:
        if admitted_job_service is not None:
            if task_coro is not None:
                task_coro.close()
            if admitted:
                await admitted_job_service.update_job_status(
                    uuid.UUID(job_id), JobStatus.FAILED, finished_timestamp=True
                )
        await logger.aexception("Failed to create queue and start task")
        client_error = error_for_client(e, expose_details=expose_error_details)
        if isinstance(client_error, HTTPException):
            if client_error is e:
                raise
            raise client_error from e
        raise HTTPException(status_code=500, detail=str(client_error)) from e
    return job_id


async def get_flow_events_response(
    *,
    job_id: str,
    queue_service: JobQueueService,
    event_delivery: EventDeliveryType,
):
    """Get events for a specific build job, either as a stream or single event."""
    try:
        main_queue, event_manager, event_task, _ = queue_service.get_queue_data(job_id)
        # Refresh the polling-watchdog heartbeat for any client-driven access
        # (polling and streaming both count as "client alive"). No-op for the
        # in-memory queue or when the watchdog is disabled.
        touch = getattr(queue_service, "touch_activity", None)
        if touch is not None:
            await touch(job_id)
        if event_delivery in (EventDeliveryType.STREAMING, EventDeliveryType.DIRECT):
            return await create_flow_response(
                queue=main_queue,
                event_manager=event_manager,
                event_task=event_task,
                queue_service=queue_service,
                job_id=job_id,
            )

        if event_delivery != EventDeliveryType.POLLING:
            # Defensive exhaustiveness check: if a new EventDeliveryType is added
            # without wiring it up here, surface a clear error instead of silently
            # treating it as polling. Each delivery mode has different cross-worker
            # guarantees (DIRECT/STREAMING use signal_cancel + heartbeat; POLLING
            # uses the watchdog), so silent fallthrough hides real configuration
            # bugs in multi-worker Redis setups.
            supported = ", ".join(sorted(t.value for t in EventDeliveryType))
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unsupported event_delivery {event_delivery!r}. "
                    f"Use one of: {supported}. "
                    "For multi-worker Redis deployments, all three values are supported; "
                    "set LANGFLOW_EVENT_DELIVERY to override the default."
                ),
            )

        # Polling mode - get all available events
        try:
            events: list = []
            # Get all available events from the queue without blocking
            while not main_queue.empty():
                _, value, _ = await main_queue.get()
                if value is None:
                    # End of stream, trigger end event
                    if event_task is not None:
                        event_task.cancel()
                    event_manager.on_end(data={})
                    # Include the end event
                    events.append(None)
                    break
                events.append(_project_event_to_v1(value.decode("utf-8")))

            # If no events were available, wait for one (with timeout)
            if not events:
                _, value, _ = await main_queue.get()
                if value is None:
                    # End of stream, trigger end event
                    if event_task is not None:
                        event_task.cancel()
                    event_manager.on_end(data={})
                else:
                    events.append(_project_event_to_v1(value.decode("utf-8")))

            # Return as NDJSON format - each line is a complete JSON object
            content = "\n".join([event for event in events if event is not None])
            return Response(content=content, media_type="application/x-ndjson")
        except asyncio.CancelledError as exc:
            await logger.ainfo(f"Event polling was cancelled for job {job_id}")
            raise HTTPException(status_code=499, detail="Event polling was cancelled") from exc
        except asyncio.TimeoutError:
            await logger.awarning(f"Timeout while waiting for events for job {job_id}")
            return Response(content="", media_type="application/x-ndjson")  # Return empty response instead of error

    except JobQueueNotFoundError as exc:
        await logger.aerror(f"Job not found: {job_id}. Error: {exc!s}")
        raise HTTPException(status_code=404, detail=f"Job not found: {exc!s}") from exc
    except Exception as exc:
        if isinstance(exc, HTTPException):
            raise
        await logger.aexception(f"Unexpected error processing flow events for job {job_id}")
        raise HTTPException(status_code=500, detail=f"Unexpected error: {exc!s}") from exc


async def create_flow_response(
    queue: asyncio.Queue,
    event_manager: EventManager,
    event_task: asyncio.Task | None,
    *,
    queue_service: JobQueueService | None = None,
    job_id: str | None = None,
) -> DisconnectHandlerStreamingResponse:
    """Create a streaming response for the flow build process.

    When *queue_service* and *job_id* are provided and the service exposes a
    ``signal_cancel`` method (RedisJobQueueService with cancel_channel_enabled),
    a client disconnect on a non-owner worker (``event_task is None``) publishes
    a cross-worker cancel so the producer worker stops emitting events promptly
    instead of running the build to natural completion.
    """
    # Interval at which the heartbeat task refreshes the polling-watchdog
    # activity key while the streaming response is open. The heartbeat is
    # INDEPENDENT of the event yield cadence so a quiet build (long graph
    # step, slow LLM, no tokens for a while) keeps proving its client is
    # alive and does not get reclaimed by the watchdog. Read from the module
    # constant at call time so tests can monkeypatch it down.
    streaming_activity_refresh_s = STREAMING_ACTIVITY_REFRESH_S
    touch = getattr(queue_service, "touch_activity", None) if queue_service is not None and job_id is not None else None

    async def _heartbeat() -> None:
        # Strong reference is the local variable `heartbeat_task` below; this
        # closure also keeps `touch` and `job_id` alive for the task's lifetime.
        while True:
            try:
                await asyncio.sleep(streaming_activity_refresh_s)
            except asyncio.CancelledError:
                return
            try:
                await touch(job_id)  # type: ignore[misc]  # guarded by `if touch is not None` at task creation
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                # touch_activity already counts errors; a heartbeat hiccup must
                # not crash the streaming response. Debug-log and continue.
                await logger.adebug(f"streaming heartbeat: touch_activity failed for {job_id}: {exc}")

    heartbeat_task: asyncio.Task | None = (
        asyncio.create_task(_heartbeat(), name=f"stream-heartbeat-{job_id}") if touch is not None else None
    )

    def _cancel_heartbeat() -> None:
        if heartbeat_task is not None and not heartbeat_task.done():
            heartbeat_task.cancel()

    async def consume_and_yield() -> AsyncIterator[str]:
        try:
            while True:
                try:
                    event_id, value, put_time = await queue.get()
                    if value is None:
                        break
                    get_time = time.time()
                    yield _project_event_to_v1(value.decode("utf-8"))
                    await logger.adebug(f"Event {event_id} consumed in {get_time - put_time:.4f}s")
                except Exception as exc:  # noqa: BLE001
                    await logger.aexception(f"Error consuming event: {exc}")
                    break
        finally:
            # Natural stream end (sentinel reached) → stop heartbeating.
            _cancel_heartbeat()

    async def on_disconnect() -> None:
        logger.debug("Client disconnected, closing tasks")
        _cancel_heartbeat()
        if event_task is not None:
            event_task.cancel()
        elif queue_service is not None and job_id is not None:
            # Cross-worker passive disconnect: publish a cancel signal so the
            # owning worker stops emitting events instead of running to natural
            # completion. signal_cancel is a no-op when the side-channel is
            # disabled or the backend is the in-memory queue.
            signal = getattr(queue_service, "signal_cancel", None)
            if signal is not None:
                try:
                    await signal(job_id)
                except Exception as exc:  # noqa: BLE001
                    await logger.awarning(f"Cross-worker disconnect: signal_cancel for {job_id} failed: {exc}")
        queue_cancel = getattr(queue, "cancel", None)
        if queue_cancel is not None:
            maybe_coro = queue_cancel()
            if asyncio.iscoroutine(maybe_coro):
                await maybe_coro
        event_manager.on_end(data={})

    return DisconnectHandlerStreamingResponse(
        consume_and_yield(),
        media_type="application/x-ndjson",
        on_disconnect=on_disconnect,
    )


def _human_input_pause_pending(graph: Graph) -> bool:
    return graph.pause_requested and (graph.pause_info or {}).get("reason") == "human_input_required"


async def _gather_vertex_tasks(tasks: list[asyncio.Task[None]]) -> None:
    """Propagate a pause only once all branches have stopped using the run slot."""
    try:
        await asyncio.gather(*tasks)
    except GraphPausedException:
        # gather propagates the first exception while siblings keep running.
        # Drain them at every fork before the runner can publish SUSPENDED.
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def _generate_flow_events(
    *,
    flow_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    event_manager: EventManager,
    inputs: InputValueRequest | None,
    data: FlowDataRequest | None,
    files: list[str] | None,
    stop_component_id: str | None,
    start_component_id: str | None,
    log_builds: bool,
    current_user: User | UserRead,
    flow_name: str | None = None,
    source_flow_id: uuid.UUID | None = None,
    source_flow_owner_id: uuid.UUID | None = None,
    job_id: uuid.UUID | str | None = None,
    resume: dict | None = None,
    run_id: str | None = None,
    track_job_status: bool = True,
    propagate_pause: bool = False,
    fail_on_component_error: bool = False,
    tweaks: dict | None = None,
    expose_error_details: bool = False,
    redact_build_params: bool = False,
    persist_messages: bool = True,
    end_user_id: str | None = None,
    execution_family: str = FAMILY_INTERACTIVE_CHAT,
) -> None:
    """Generate events for flow building process.

    This function handles the core flow building logic and generates appropriate events:
    - Building and validating the graph
    - Processing vertices
    - Handling errors and cleanup

    When ``run_id`` is provided the graph adopts it instead of minting a fresh
    one, so callers (e.g. background jobs) can later look up the run's vertex
    builds by that id. Defaults to a fresh uuid for the live build path.
    ``propagate_pause`` lets an outer status wrapper observe a pause after the
    driver emits the approval card, preserving the legacy nonterminal status.
    """
    chat_service = get_chat_service()
    telemetry_service = get_telemetry_service()
    if not inputs:
        inputs = InputValueRequest(session=str(flow_id))

    # Identity for dependency (connection) resolution, shared by the cold build and
    # the HITL resume below. Public builds arrive with the stable anonymous execution
    # user, so the helper collapses them to ``anonymous_public`` no matter which family
    # name was passed; the flow-owner id is the SOURCE flow's owner, since a public
    # visitor is never the owner.
    #
    # The job owner is deliberately NOT the flow owner: a background/HITL run reaches
    # this function with ``current_user`` set to the job row's owner (the v2 runner
    # re-enqueues a resume under a stub for ``job.user_id``), while the flow may belong
    # to somebody who merely shared it. Passing ``source_flow_owner_id`` here would let
    # a share holder's resumed run resolve the flow owner's connections.
    execution_principal = execution_principal_for(
        execution_family,
        user=current_user,
        flow_owner_id=source_flow_owner_id,
        job_owner_id=getattr(current_user, "id", None),
        end_user_id=end_user_id,
    )

    async def build_resumed_graph_and_get_order() -> tuple[list[str], list[str], Graph]:
        """Resume a suspended HITL run from its durable checkpoint instead of building fresh.

        Hydrates the graph, injects the human decision keyed by request_id, and un-builds
        the paused node so it re-runs and routes (its first-run output was a placeholder).
        """
        from lfx.graph.graph.base import Graph as LfxGraph
        from lfx.run.hitl import request_id_targets_vertex
        from lfx.services.deps import get_checkpoint_service

        from langflow.api.v2.hitl import reroute_decision_on_timeout

        run_id = str(job_id)
        store = get_checkpoint_service()
        checkpoint = await store.load_by_run_id(run_id)
        if checkpoint is None:
            # Why: re-dispatching here (resume/job_id still set) recurses to RecursionError; a missing
            # or expired checkpoint is unrecoverable, so surface a clean 404 instead.
            raise HTTPException(status_code=404, detail="Checkpoint expired or not found; cannot resume this run.")
        sanitized_payload = await prepare_flow_build_for_user(
            checkpoint.flow_payload, is_superuser=current_user.is_superuser
        )
        if sanitized_payload is not None:
            checkpoint = checkpoint.model_copy(update={"flow_payload": sanitized_payload})
        graph = LfxGraph.resume_from_checkpoint(checkpoint, checkpoint_store=store)
        # A background checkpoint holds the untweaked flow, so re-apply the run's tweaks as the fresh path does.
        if tweaks:
            process_tweaks_on_graph(graph, tweaks)
        # A checkpoint stores flow payload + user_id and deliberately never persists an
        # execution principal, so a restored graph carries ``unknown()`` and would deny
        # every connection. Re-stamp from the principal admitted for THIS resume request.
        stamp_execution_principal(graph, execution_principal)
        if not graph.user_id:
            graph.user_id = str(current_user.id)
        # F5: the in-memory end_user_id is lost when the graph is rebuilt from the durable
        # checkpoint, so re-apply it (threaded here from the persisted request's end_user_id)
        # — otherwise the resumed run would stamp post-pause messages to the SID, not the end
        # user, breaking write==read for this conversation.
        if end_user_id:
            graph.end_user_id = end_user_id
        # Resume skips the initial run's trace setup (trace_context_var stays unset → post-pause
        # vertices like Chat Output never trace); re-init so the resumed vertices trace.
        graph.flow_name = graph.flow_name or flow_name
        await graph.initialize_run()
        pending = await get_job_service().get_pending_human_request(job_id)
        decision = reroute_decision_on_timeout(pending, resume["decision"])
        # Merge with checkpoint-restored decisions so a re-run HITL keeps its answer (no multi-HITL loop).
        graph.human_input_decisions = {
            **(getattr(graph, "human_input_decisions", {}) or {}),
            resume["request_id"]: decision,
        }
        action_id = str((decision or {}).get("action_id", ""))
        gate_label = _hitl_gate_label(action_id, (pending or {}).get("options"))
        if graph.tracing_service:
            graph.tracing_service.record_event_span(
                span_id=f"hitl-{resume['request_id']}",
                name=f"Human In The Loop — {gate_label}",
                outputs={"decision": action_id},
            )
        for vertex in graph.vertices:
            if request_id_targets_vertex(str(resume["request_id"]), vertex.id, run_id):
                vertex.built = False
                _rerun_non_input_predecessors(graph, vertex.id)
        first_layer = graph.resume_first_layer()
        for vertex_id in first_layer:
            graph.run_manager.add_to_vertices_being_run(vertex_id)
        await chat_service.set_cache(str(flow_id), graph)
        return first_layer, list(graph.vertices_to_run), graph

    async def build_graph_and_get_order() -> tuple[list[str], list[str], Graph]:
        if resume is not None and job_id is not None:
            return await build_resumed_graph_and_get_order()
        start_time = time.perf_counter()
        components_count = 0
        graph = None
        # The durable HITL path keys the checkpoint by job_id, so run_id MUST equal job_id when set;
        # otherwise honor an explicit run_id (background path) or mint a fresh uuid (foreground).
        build_run_id = str(job_id) if job_id is not None else (run_id or str(uuid.uuid4()))
        try:
            flow_id_str = str(flow_id)
            # Create a fresh session for database operations
            async with session_scope() as fresh_session:
                graph = await create_graph(fresh_session, flow_id_str, flow_name, build_run_id)

            # Apply request tweaks to the built graph. The sync path applies
            # tweaks before Graph construction; the streaming/background path
            # builds from the DB (or request data), so tweaks must be applied
            # to the built graph here or they are silently dropped.
            #
            # This used to filter only the literal key "code" and write straight
            # through ``update_raw_params``, which meant the streaming and
            # background modes accepted tweaks the sync mode refused: the
            # protected-field floor and the deployment tweak policy were never
            # consulted. ``process_tweaks_on_graph`` now enforces both and
            # persists the override correctly, so this path uses it.
            if tweaks:
                process_tweaks_on_graph(graph, tweaks)

            graph.set_run_id(build_run_id)
            if job_id is not None:
                from lfx.services.deps import get_checkpoint_service

                graph.job_id = str(job_id)  # the checkpoint is keyed by job_id
                graph.checkpointing_enabled = True  # arm the pause seam for producers
                graph.checkpoint_store = get_checkpoint_service()
            first_layer = sort_vertices(graph)

            for vertex_id in first_layer:
                graph.run_manager.add_to_vertices_being_run(vertex_id)

            # Now vertices is a list of lists
            # We need to get the id of each vertex
            # and return the same structure but only with the ids
            components_count = len(graph.vertices)
            vertices_to_run = list(graph.vertices_to_run.union(get_top_level_vertices(graph, graph.vertices_to_run)))

            await chat_service.set_cache(flow_id_str, graph)
            await log_telemetry(start_time, components_count, run_id=build_run_id, success=True)

        except TweakRefusedError:
            # A refused tweak is a caller error, not a build failure, so it must
            # not be flattened into the generic 500 below.
            #
            # ``start_flow_build`` eagerly refuses targeted inputs and does not
            # accept tweaks. V2 streaming and background callers instead pass
            # tweaks directly to ``generate_flow_events`` after their response or
            # job is committed, so refusal is reported as an error event there.
            # Enforcement still holds: the tweak is never applied.
            raise
        except Exception as exc:
            await log_telemetry(
                start_time,
                components_count,
                run_id=build_run_id,
                success=False,
                error_message=str(exc),
            )

            if isinstance(exc, LocalFileAccessError) or "stream or streaming set to True" in str(exc):
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            await logger.aexception("Error checking build status: " + str(exc))
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return first_layer, vertices_to_run, graph

    async def log_telemetry(
        start_time: float,
        components_count: int,
        *,
        run_id: str | None = None,
        success: bool,
        error_message: str | None = None,
    ):
        background_tasks.add_task(
            telemetry_service.log_package_playground,
            PlaygroundPayload(
                playground_seconds=int(time.perf_counter() - start_time),
                playground_component_count=components_count,
                playground_success=success,
                playground_error_message=str(error_message) if error_message else "",
                playground_run_id=run_id,
            ),
        )

    async def create_graph(fresh_session, flow_id_str: str, flow_name: str | None, build_run_id: str) -> Graph:
        # Graph construction starts the tracers. Pinning the build's run_id first keeps one ID for
        # the trace, the vertex builds, and the run_id sent on vertices_sorted.
        if inputs is not None and getattr(inputs, "session", None) is not None:
            effective_session_id = inputs.session
        else:
            effective_session_id = flow_id_str

        if not data:
            # For public flows, source_flow_id is the real DB ID, flow_id is virtual.
            # Load from DB using the real ID, then override graph.flow_id with virtual.
            db_flow_id = source_flow_id if source_flow_id is not None else flow_id
            graph = await build_graph_from_db(
                flow_id=db_flow_id,
                session=fresh_session,
                chat_service=chat_service,
                user_id=str(current_user.id),
                session_id=effective_session_id,
                run_id=build_run_id,
                execution_principal=execution_principal,
            )
        else:
            if not flow_name:
                lookup_flow_id = source_flow_id if source_flow_id is not None else flow_id
                result = await fresh_session.exec(select(Flow.name).where(Flow.id == lookup_flow_id))
                flow_name = result.first()

            # Sanitized public data still contains FileInput references under
            # the real source-flow namespace. Build under that trusted scope;
            # after parameter containment completes, switch the graph to the
            # visitor-virtual execution ID below.
            graph_build_flow_id = str(source_flow_id) if source_flow_id is not None else flow_id_str
            graph = await build_graph_from_data(
                flow_id=graph_build_flow_id,
                payload=data.model_dump(),
                user_id=str(current_user.id),
                flow_name=flow_name,
                session_id=effective_session_id,
                run_id=build_run_id,
                execution_principal=execution_principal,
            )

        if source_flow_id is not None:
            # This value comes from the server-resolved public flow, never from
            # request data. FileInput containment and ChatInput attachment
            # validation use it only after flow_id becomes visitor-virtual.
            graph.source_flow_id = str(source_flow_id)
            graph.flow_id = str(flow_id)
        return graph

    def sort_vertices(graph: Graph) -> list[str]:
        try:
            return graph.sort_vertices(stop_component_id, start_component_id)
        except Exception:  # noqa: BLE001
            logger.exception("Error sorting vertices")
            return graph.sort_vertices()

    # Keep the first failure after producing the vertex response so workflow clients can get
    # both the failed vertex and a terminal error.
    build_error: tuple[str, Exception] | None = None

    async def _build_vertex(vertex_id: str, graph: Graph, event_manager: EventManager) -> VertexBuildResponse:
        nonlocal build_error
        flow_id_str = str(flow_id)
        next_runnable_vertices = []
        top_level_vertices = []
        start_time = time.perf_counter()
        error_message = None

        try:
            vertex = graph.get_vertex(vertex_id)
            try:
                lock = chat_service.async_cache_locks[flow_id_str]
                vertex_build_result = await graph.build_vertex(
                    vertex_id=vertex_id,
                    user_id=str(current_user.id),
                    inputs_dict=inputs.model_dump() if inputs else {},
                    files=files,
                    get_cache=chat_service.get_cache,
                    set_cache=chat_service.set_cache,
                    event_manager=event_manager,
                )
                result_dict = vertex_build_result.result_dict
                params = vertex_build_result.params
                valid = vertex_build_result.valid
                artifacts = vertex_build_result.artifacts
                next_runnable_vertices = await graph.get_next_runnable_vertices(lock, vertex=vertex, cache=False)
                top_level_vertices = graph.get_top_level_vertices(next_runnable_vertices)

                result_data_response = ResultDataResponse.model_validate(result_dict, from_attributes=True)
            except GraphPausedException:
                # A pause is control flow, not a failure: converting it to an
                # error output would terminalize a suspendable run.
                raise
            except Exception as exc:  # noqa: BLE001
                # First failure wins. Sibling vertices in a layer are gathered concurrently, so
                # last-writer-wins would make the reported type depend on scheduling order.
                if build_error is None:
                    build_error = (vertex_id, exc)
                if isinstance(exc, ComponentBuildError):
                    tb = exc.formatted_traceback
                else:
                    tb = traceback.format_exc()
                    await logger.aexception("Error building Component")
                params = format_exception_message(exc)
                error_message = params
                client_error = error_details_for_client(
                    exc,
                    expose_details=expose_error_details,
                    message=params,
                    stack_trace=tb,
                )
                params = client_error.message
                tb = client_error.stack_trace
                message = {"errorMessage": params, "stackTrace": tb}
                if client_error.code is not None:
                    # An integration failure is machine-readable on every path:
                    # the frontend turns the code into a "reconnect this
                    # integration" call to action rather than showing a wall of
                    # text. Only JSON-safe scalars, so the SSE frame still
                    # serializes.
                    message["integrationError"] = client_error.as_client_body()
                valid = False
                output_label = vertex.outputs[0]["name"] if vertex.outputs else "output"
                outputs = {output_label: OutputValue(message=message, type="error")}
                result_data_response = ResultDataResponse(results={}, outputs=outputs)
                artifacts = {}
                background_tasks.add_task(graph.end_all_traces_in_context(error=exc))

            result_data_response.message = artifacts

            # Log the vertex build. Job-tracked runs (background workflows pass a
            # ``run_id``) persist every vertex, including streaming terminal outputs,
            # so GET-status reconstruction by job_id is complete. The live build
            # path (``run_id is None``) keeps the original "skip streaming vertices"
            # behavior unchanged. Ephemeral (anonymous serving) runs skip the
            # persisted record entirely — vertex-build rows retain params/outputs,
            # so the no-persist contract covers them too.
            if log_builds and graph.persist_messages and (run_id is not None or not vertex.will_stream):
                background_tasks.add_task(
                    log_vertex_build,
                    flow_id=flow_id_str,
                    vertex_id=vertex_id,
                    valid=valid,
                    params=None if redact_build_params else params,
                    data=result_data_response,
                    artifacts=artifacts,
                    # Key the persisted build by the run id so job-tracked runs can
                    # reconstruct status by job_id.
                    job_id=graph.run_id,
                )
            else:
                await chat_service.set_cache(flow_id_str, graph)

            timedelta = time.perf_counter() - start_time

            duration = format_elapsed_time(timedelta)
            result_data_response.duration = duration
            result_data_response.timedelta = timedelta
            vertex.add_build_time(timedelta)
            # Capture both inactivated and conditionally excluded vertices
            inactivated_vertices = list(graph.inactivated_vertices.union(graph.conditionally_excluded_vertices))
            branch_skips = graph.branch_skips()
            graph.reset_inactivated_vertices(vertex.id)
            graph.reset_activated_vertices()

            # Note: Do not reset conditionally_excluded_vertices each iteration
            # This is handled by the ConditionalRouter component

            # graph.stop_vertex tells us if the user asked
            # to stop the build of the graph at a certain vertex
            # if it is in next_vertices_ids, we need to remove other
            # vertices from next_vertices_ids
            if graph.stop_vertex and graph.stop_vertex in next_runnable_vertices:
                next_runnable_vertices = [graph.stop_vertex]

            build_response = VertexBuildResponse(
                inactivated_vertices=list(set(inactivated_vertices)),
                branch_skips=branch_skips or None,
                next_vertices_ids=list(set(next_runnable_vertices)),
                top_level_vertices=list(set(top_level_vertices)),
                valid=valid,
                params=params,
                id=vertex.id,
                data=result_data_response,
            )

            # Extract and send component input telemetry (separate payload)
            _log_component_input_telemetry(vertex, vertex_id, graph.run_id, background_tasks, telemetry_service)

            # Send component execution telemetry
            background_tasks.add_task(
                telemetry_service.log_package_component,
                ComponentPayload(
                    component_name=vertex_id.split("-")[0],
                    component_id=vertex_id,
                    component_seconds=int(time.perf_counter() - start_time),
                    component_success=valid,
                    component_error_message=error_message,
                    component_run_id=graph.run_id,
                ),
            )
        except GraphPausedException:
            raise
        except Exception as exc:
            if "vertex" in locals():
                # Extract and send component input telemetry even on error (separate payload)
                _log_component_input_telemetry(vertex, vertex_id, graph.run_id, background_tasks, telemetry_service)

            # Send component execution telemetry (error case)
            background_tasks.add_task(
                telemetry_service.log_package_component,
                ComponentPayload(
                    component_name=vertex_id.split("-")[0],
                    component_id=vertex_id,
                    component_seconds=int(time.perf_counter() - start_time),
                    component_success=False,
                    component_error_message=str(exc),
                    component_run_id=graph.run_id,
                ),
            )
            await logger.aexception("Error building Component")
            message = parse_exception(exc)
            raise HTTPException(status_code=500, detail=message) from exc

        return build_response

    async def build_vertices(
        vertex_id: str,
        graph: Graph,
        event_manager: EventManager,
        vertex_timedeltas: list[float],
    ) -> None:
        """Build vertices and handle their events.

        Args:
            vertex_id: The ID of the vertex to build
            graph: The graph instance
            event_manager: Manager for handling events
            vertex_timedeltas: Shared list to accumulate each vertex's timedelta
        """
        # A sibling may still be building. Stop starting new work, but let the root
        # gather drain every branch before saving the Human Input checkpoint.
        if _human_input_pause_pending(graph):
            return
        # Why: the background path never enters Graph.process(), so the pause boundary must live in this driver.
        await graph.check_and_handle_pause()
        try:
            vertex_build_response: VertexBuildResponse = await _build_vertex(vertex_id, graph, event_manager)
        except asyncio.CancelledError:
            await logger.ainfo("Build cancelled")
            raise

        # Accumulate the vertex timedelta
        if vertex_build_response.data.timedelta is not None:
            vertex_timedeltas.append(vertex_build_response.data.timedelta)

        # send built event or error event
        try:
            build_data = _vertex_build_data_for_event(vertex_build_response, redact_build_params=redact_build_params)
        except Exception as exc:
            msg = f"Error serializing vertex build response: {exc}"
            raise ValueError(msg) from exc

        event_manager.on_end_vertex(
            data={"build_data": build_data, "output_meta": _output_meta_for_vertex(graph, vertex_id)}
        )

        if vertex_build_response.valid and vertex_build_response.next_vertices_ids:
            tasks = []
            for next_vertex_id in vertex_build_response.next_vertices_ids:
                task = asyncio.create_task(
                    build_vertices(
                        next_vertex_id,
                        graph,
                        event_manager,
                        vertex_timedeltas,
                    )
                )
                tasks.append(task)
            await _gather_vertex_tasks(tasks)

    try:
        ids, vertices_to_run, graph = await build_graph_and_get_order()
        graph.expose_error_details = expose_error_details
        # Serving-plane end-user scoping: an anonymous run is ephemeral, so mark the
        # graph non-persisting (astore_message honors this per component). Defaults
        # True, so the Playground and every other caller are unaffected.
        graph.persist_messages = persist_messages
        # Carry the end-user identity onto the graph so per-user state (chat memory)
        # scopes to the end user. None for anonymous / feature-off / editor runs.
        graph.end_user_id = end_user_id
    except Exception as e:
        client_error = error_for_client(e, expose_details=expose_error_details)
        error_message = ErrorMessage(
            flow_id=flow_id,
            exception=client_error,
            session_id=inputs.session,
            include_traceback=expose_error_details,
        )
        event_manager.on_error(data=error_message.data)
        if expose_error_details:
            raise
        raise client_error from e

    # Create a WORKFLOW job record so memory-base on_flow_output can track this run.
    # Best-effort for non-database credentials. Database-key builds must never
    # continue into components without their durable authorization record.
    _build_job_svc = None
    _build_run_id: uuid.UUID | None = None
    try:
        _build_run_id = uuid.UUID(graph.run_id) if graph.run_id else None
        if track_job_status and _build_run_id is not None:
            _build_job_svc = get_job_service()
            # Background path already created the job; re-creating it = UNIQUE violation.
            if await _build_job_svc.get_job_by_job_id(_build_run_id) is None:
                # Pending Human Input and resume checks use the saved flow and job owner.
                # Anonymous playground jobs stay under the visitor's virtual ID.
                job_flow_id = source_flow_id if source_flow_id and execution_principal.kind == "actor" else flow_id
                await _build_job_svc.create_job(
                    job_id=_build_run_id,
                    flow_id=job_flow_id,
                    user_id=current_user.id,
                    job_type=JobType.WORKFLOW,
                    # Live from insert, then kept alive by execute_with_status, so an orphan
                    # sweep cannot fail it mid-run. The pause path writes job_metadata only
                    # for a runner-owned job, never for this one.
                    heartbeat=True,
                )
    except Exception:
        if _requires_api_key_admission():
            raise
        await logger.awarning(
            "Failed to create workflow job for /build — memory base tracking disabled for flow %s",
            flow_id,
            exc_info=True,
        )
        _build_job_svc = None

    # run_id is the trace ID the native tracer records this run under, so the canvas can
    # read the run's component records once it ends. The webhook stream already sends it.
    event_manager.on_vertices_sorted(data={"ids": ids, "to_run": vertices_to_run, "run_id": graph.run_id})

    vertex_timedeltas: list[float] = []
    event_manager.on_build_start(data={})

    # Strong references for fire-and-forget cleanup tasks created outside the
    # background_tasks queue on the cancel path below. Each task removes itself
    # on completion.
    cleanup_tasks: set[asyncio.Task] = set()

    async def _run_vertex_build() -> None:
        tasks = []
        for vertex_id in ids:
            task = asyncio.create_task(build_vertices(vertex_id, graph, event_manager, vertex_timedeltas))
            tasks.append(task)
        try:
            await _gather_vertex_tasks(tasks)
            if fail_on_component_error and build_error is not None:
                vertex_id, error = build_error
                raise error
            if _human_input_pause_pending(graph):
                await graph.check_and_handle_pause()
            # A failed component already explains the components after it; anything else unbuilt was never reached.
            if build_error is None and (never_built := never_built_terminal_ids(graph)):
                vertex_id = never_built[0]
                never_built_error = ValueError(never_built_message(graph, never_built))
                # No component failed, so nothing has closed the run's traces yet.
                background_tasks.add_task(graph.end_all_traces_in_context(error=never_built_error))
                raise never_built_error
        except asyncio.CancelledError:
            # Callers drain background_tasks on their own schedule, and a
            # cancelled v2 stream relies on a response queue that may never
            # run. Use create_task() so trace cleanup does not depend on it.
            cleanup_task = asyncio.create_task(graph.end_all_traces_in_context(outputs={"status": "cancelled"})())
            cleanup_tasks.add(cleanup_task)
            cleanup_task.add_done_callback(cleanup_tasks.discard)
            raise
        except GraphPausedException:
            # Suspension must reach the runtime unwrapped — emitting on_error
            # here would terminalize the run in every client.
            raise
        except Exception as e:
            await logger.aerror(f"Error building vertices: {e}")
            custom_component = graph.get_vertex(vertex_id).custom_component
            trace_name = getattr(custom_component, "trace_name", None)
            client_error = error_for_client(e, expose_details=expose_error_details)
            error_message = ErrorMessage(
                flow_id=flow_id,
                exception=error_for_message(e, expose_details=expose_error_details),
                session_id=graph.session_id,
                trace_name=trace_name,
                include_traceback=expose_error_details,
            )
            event_manager.on_error(data=error_message.data)
            if expose_error_details:
                raise
            raise client_error from e

    try:
        runner_owns_status = job_id is not None  # background path: JobRunner already wraps execute_with_status
        # This driver walks the vertices itself and never enters Graph.arun/async_start/process, so
        # without this the busiest surfaces in the product (playground, v2 streaming and background,
        # voice) were the ones producing no flow span at all. v2 sync is not in that list: it runs
        # through run_graph_internal -> Graph.arun, which has carried the span all along.
        # Safe as make_current: this is a coroutine run as its own task, not an async generator,
        # so the context token cannot outlive the scope.
        # Starts here and not earlier because the span hangs off the graph: a run that dies in
        # build_graph_and_get_order has no graph to hang one on, so it emits no flow span. Those
        # are request-shaped failures (bad flow data, no sortable order) and the server span
        # still covers them, so the operator sees the request, just not a unit of work.
        with graph.flow_execution_span() as flow_span:
            if _build_job_svc and _build_run_id and not runner_owns_status:
                await _build_job_svc.execute_with_status(_build_run_id, _run_vertex_build, keep_alive=True)
            else:
                await _run_vertex_build()
            if build_error is not None:
                flow_span.record_error(type(build_error[1]).__name__)
    except GraphPausedException as exc:
        # Non-terminal: persist the card to history, emit the pause event, end without on_end.
        from langflow.api.v2.hitl import persist_human_input_card

        await persist_human_input_card(exc.data or {}, flow_id, graph.session_id or str(flow_id), job_id)
        # Why: persist spans that ran before the pause so the trace detail isn't empty (merge is idempotent on resume).
        try:
            await graph.end_all_traces()
        except Exception:  # noqa: BLE001
            await logger.awarning("Failed to flush partial trace on pause for flow %s", flow_id, exc_info=True)
        event_manager.send_event(event_type="human_input_required", data=exc.data or {})
        await event_manager.queue.put((None, None, time.time()))
        if propagate_pause:
            raise
        return

    build_duration = sum(vertex_timedeltas)
    event_manager.on_end(data={"build_duration": build_duration})
    await graph.end_all_traces()

    # Fire memory-base auto-capture hook — non-blocking background effect.
    # Uses fire_and_forget_task (not background_tasks.add_task) so the hook
    # does not wait on, or depend on, whichever queue the caller drains.
    # Gated on ``track_job_status`` for the same reason as the job row above:
    # when a caller owns the run's lifecycle (the v2 durable background path
    # passes ``track_job_status=False`` and fires this hook itself with the
    # durable job_id), firing here too would double-capture the flow output.
    if track_job_status and source_flow_owner_id is not None and str(source_flow_owner_id) == str(current_user.id):
        try:
            _run_id_uuid = uuid.UUID(graph.run_id) if graph.run_id else None  # type-cast only; same run_id set on graph
            await get_task_service().fire_and_forget_task(
                get_memory_base_service().on_flow_output,
                flow_id=flow_id,
                session_id=graph.session_id or str(flow_id),
                job_id=_run_id_uuid,
            )
        except (RuntimeError, ValueError, OSError, WorkflowServiceUnavailableError):
            await logger.awarning("Memory base hook scheduling failed for flow %s", flow_id, exc_info=True)

    await event_manager.queue.put((None, None, time.time()))


@wraps(_generate_flow_events)
async def generate_flow_events(*args, provider_policy_flow: Flow | None = None, **kwargs) -> None:
    """Run the build driver under a trusted, required provider-policy scope.

    Production callers pass the exact server-loaded flow they authorized. A
    missing flow remains a required unresolved scope so provider-bearing test
    or internal callers fail closed in the Enterprise policy implementation.
    """
    current_user = kwargs.get("current_user")
    with scoped_model_provider_policy_for_flow(
        provider_policy_flow,
        user_id=getattr(current_user, "id", None),
        is_superuser=bool(getattr(current_user, "is_superuser", False)),
    ):
        await _generate_flow_events(*args, **kwargs)


async def cancel_flow_build(
    *,
    job_id: str,
    queue_service: JobQueueService,
) -> bool:
    """Cancel an ongoing flow build job.

    Args:
        job_id: The unique identifier of the job to cancel
        queue_service: The service managing job queues

    Returns:
        True if the job was successfully canceled or doesn't need cancellation
        False if the cancellation failed

    Raises:
        ValueError: If the job doesn't exist
        asyncio.CancelledError: If the task cancellation failed
    """
    # Get the event task and event manager for the job
    _, _, event_task, _ = queue_service.get_queue_data(job_id)

    if event_task is None:
        # Cross-worker cancel: this worker doesn't own the build task. If the
        # queue service supports a cancel side-channel (RedisJobQueueService with
        # cancel_channel_enabled=True), publish there so the owning worker can
        # cancel locally. Falls back to a no-op for the in-memory queue or for
        # Redis with cancel_channel_enabled=False (signal_cancel exists but
        # short-circuits to 0 without setting the marker).
        signal = getattr(queue_service, "signal_cancel", None)
        cross_worker_available = getattr(queue_service, "cross_worker_cancel_enabled", False)
        if signal is not None and cross_worker_available:
            try:
                receivers = await signal(job_id)
            except Exception as exc:  # noqa: BLE001
                # Redis publish failed; the marker isn't reliable either. Surface
                # this so the client can retry rather than silently no-op.
                await logger.aerror(f"signal_cancel for {job_id} failed: {exc}")
                return False
            # A return of 0 is not a failure: the persistent marker key was also
            # set, so a worker that picks up the job later will still apply the
            # cancel during its start_job marker check.
            await logger.ainfo(f"Cross-worker cancel signaled for job_id {job_id} (reached {receivers} subscriber(s))")
            return True
        # No cross-worker cancel support (in-memory backend or Redis without
        # cancel_channel_enabled). Two possible races: the job already finished
        # and was cleaned up, or it is running on an unreachable worker. We
        # cannot distinguish them cheaply, so return False.
        await logger.awarning(
            f"No event task found for job_id {job_id}. "
            "Cross-worker cancel is not available; cancellation could not be confirmed."
        )
        return False

    if event_task.done():
        await logger.ainfo(f"Task for job_id {job_id} is already completed")
        return True  # Nothing to cancel is still a success

    # Store the task reference to check status after cleanup
    task_before_cleanup = event_task

    try:
        # Perform cancel using the queue service so backends can preserve any
        # backend-specific end-of-stream guarantees before resource cleanup.
        await queue_service.cancel_job(job_id)
    except asyncio.CancelledError:
        # Check if the task was actually cancelled
        if task_before_cleanup.cancelled():
            await logger.ainfo(f"Successfully cancelled flow build for job_id {job_id} (CancelledError caught)")
            return True
        # If the task wasn't cancelled, re-raise the exception
        await logger.aerror(f"CancelledError caught but task for job_id {job_id} was not cancelled")
        raise

    # If no exception was raised, verify that the task was actually cancelled
    # The task should be done (cancelled) after cleanup
    if task_before_cleanup.cancelled():
        await logger.ainfo(f"Successfully cancelled flow build for job_id {job_id}")
        return True

    # If we get here, the task wasn't cancelled properly
    await logger.aerror(f"Failed to cancel flow build for job_id {job_id}, task is still running")
    return False
