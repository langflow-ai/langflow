"""Durable background execution for bare ``lfx serve`` (LE-1695).

``DurableServeWorkflowHost`` upgrades the no-db serve host with
``supports_background = True``, backed by the single-node SQLite substrate
(``lfx.services.durable``): job rows, a per-job event log, and graph checkpoints
in one crash-safe file. A HITL pause suspends the job durably; resume restores
the graph from its checkpoint — in the same process or after a restart — injects
the human decision, and re-runs only what the approved branch needs.

Opt-in via ``LFX_SERVE_DURABLE_DB=<path>``: without it serve stays stateless and
``mode="background"`` keeps its 422. Multi-worker deployments share the DB file
(WAL + single-flight claims). A worker stops its graph when a layer check or
heartbeat detects that it lost the lease.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager, suppress
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, status
from starlette.responses import StreamingResponse

from lfx.cli.serve_workflow import ServeWorkflowHost
from lfx.graph.checkpoint.probe import CANCEL, RUN, PauseDecision
from lfx.graph.checkpoint.resume import _unbuild_needed_dropped_producers
from lfx.graph.checkpoint.store import set_default_checkpoint_store
from lfx.graph.exceptions import GraphPausedException
from lfx.graph.graph.base import Graph
from lfx.log.logger import logger
from lfx.observability import execution_protocol
from lfx.run._defaults import apply_run_defaults
from lfx.run.hitl import request_id_targets_vertex, reroute_decision_on_timeout
from lfx.schema.schema import INPUT_FIELD_NAME
from lfx.schema.workflow import (
    ErrorDetail,
    JobStatus,
    WorkflowExecutionResponse,
    WorkflowJobResponse,
    WorkflowResumeRequest,
    WorkflowResumeResponse,
    WorkflowStopResponse,
)
from lfx.services.deps import get_settings_service
from lfx.services.durable.models import JobStatus as DurableJobStatus
from lfx.services.durable.models import SignalType
from lfx.services.durable.sqlite_checkpoints import SqliteCheckpointStore
from lfx.services.durable.sqlite_store import SqliteDurableJobStore
from lfx.services.settings.groups.runtime import RuntimeSettings
from lfx.services.variable.request_scope import (
    activate_no_env_fallback,
    activate_request_variables,
    reset_no_env_fallback,
    reset_request_variables,
)
from lfx.workflow.converters import (
    _process_terminal_vertex,
    create_job_response,
    workflow_response_from_output_events,
)
from lfx.workflow.router import _format_sse, create_workflow_router

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from fastapi import FastAPI

    from lfx.services.durable.models import DurableEvent, DurableJob
    from lfx.workflow.converters import ParsedWorkflowRun
    from lfx.workflow.host import ResolvedFlow

# The events stream tails only while the job is active; SUSPENDED replays and ends
# there (like the langflow backend), and the client reconnects after a resume.
_STREAMING_ACTIVE = {DurableJobStatus.QUEUED, DurableJobStatus.IN_PROGRESS}
_EVENT_POLL_INTERVAL_S = 0.1


def _parse_last_event_id(raw: str | None) -> int:
    """Parse the ``Last-Event-ID`` header into a seq cursor; unparseable -> 0 (replay all)."""
    if not raw:
        return 0
    try:
        return max(int(raw), 0)
    except (TypeError, ValueError):
        return 0


def _sse_for(event: DurableEvent) -> bytes:
    """Frame one durable event as an SSE message keyed by its seq (for Last-Event-ID)."""
    return _format_sse(json.dumps({"event": event.event_type, "data": event.payload, "seq": event.seq}), event.seq)


def _job_not_found(job_id: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={"error": "Workflow job not found", "code": "JOB_NOT_FOUND", "job_id": job_id},
    )


def _not_resumable(job_id: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "error": "Job is not resumable",
            "code": "NOT_RESUMABLE",
            "message": "Job is not suspended, already resumed, or the request_id is stale.",
            "job_id": job_id,
        },
    )


class DurableServeWorkflowHost(ServeWorkflowHost):
    """Serve host with durable background runs on the SQLite substrate."""

    supports_background = True

    def __init__(self, registry, verify_api_key, *, db_path: Path) -> None:
        super().__init__(registry, verify_api_key)
        self.jobs = SqliteDurableJobStore(db_path)
        self.checkpoints = SqliteCheckpointStore(db_path)
        self._tasks: dict[str, asyncio.Task] = {}
        settings_service = get_settings_service()
        self._settings = settings_service.settings if settings_service is not None else RuntimeSettings()
        # Agent pause blobs resolve via get_checkpoint_service() -> the module fallback
        # store; without this they land in-memory and do not survive a restart.
        set_default_checkpoint_store(self.checkpoints)

    @asynccontextmanager
    async def lifespan(self, _app: FastAPI) -> AsyncIterator[None]:
        await self.jobs.sweep_orphans(lease_ttl_s=self._settings.background_lease_ttl_s)
        watchdog = asyncio.create_task(self._watch_orphans())
        try:
            yield
        finally:
            watchdog.cancel()
            with suppress(asyncio.CancelledError):
                await watchdog

    async def _watch_orphans(self) -> None:
        while True:
            await asyncio.sleep(
                min(self._settings.background_watchdog_interval_s, self._settings.background_lease_ttl_s)
            )
            try:
                await self.jobs.sweep_orphans(lease_ttl_s=self._settings.background_lease_ttl_s)
            except sqlite3.Error as exc:
                logger.warning(f"Durable background job sweep failed: {exc}")

    async def _heartbeat(self, job_id: str, *, owner: str, run_task: asyncio.Task[Graph]) -> None:
        while True:
            await asyncio.sleep(self._settings.background_heartbeat_interval_s)
            try:
                if not await self.jobs.heartbeat(job_id, owner=owner):
                    run_task.cancel()
                    return
            except sqlite3.Error as exc:
                logger.warning(f"Durable background job {job_id} heartbeat failed: {exc}")

    async def submit_background(
        self,
        parsed: ParsedWorkflowRun,
        flow: ResolvedFlow,
        caller: Any,
        *,
        stream_protocol: str,  # noqa: ARG002
    ) -> WorkflowJobResponse:
        await self._supersede_suspended(flow.flow_id, caller)
        job_id = str(uuid4())
        await self.jobs.create_job(job_id=job_id, flow_id=flow.flow_id, user_id=self._run_user_id(caller) or "")
        self._spawn(job_id, self._run_job(job_id, flow.graph, parsed, caller))
        return create_job_response(job_id, flow.flow_id)

    async def _get_owned_job(self, job_id: str, caller: Any) -> DurableJob:
        job = await self.jobs.get_job(job_id)
        if job is None or job.user_id != (self._run_user_id(caller) or ""):
            raise _job_not_found(job_id)
        return job

    async def _supersede_suspended(self, flow_id: str, caller: Any = None) -> None:
        """Cancel this flow's stale suspended runs so a rerun replaces the pause.

        A suspended run holds a pause nobody will answer once the flow is rerun;
        left alive it piles up in every pending surface. Only the submitting
        identity can replace its own suspended runs.

        The conditional claim keeps supersede-vs-resume safe: a resume that flipped
        the row IN_PROGRESS between the select and this loop keeps its run, and no
        STOP signal is written that its continuation could later consume.
        """
        for stale_job_id in await self.jobs.suspended_job_ids_for_flow(flow_id):
            job = await self.jobs.get_job(stale_job_id)
            if job is None or job.user_id != (self._run_user_id(caller) or ""):
                continue
            if not await self.jobs.claim_suspended_for_cancel(stale_job_id):
                continue
            await self.jobs.write_signal(stale_job_id, SignalType.STOP)
            task = self._tasks.get(stale_job_id)
            if task is not None and not task.done():
                task.cancel()
            await self.jobs.update_metadata(stale_job_id, {"pending": None})

    async def get_job_status(
        self,
        job_id: str,
        caller: Any,
        session: Any,  # noqa: ARG002
    ) -> WorkflowExecutionResponse | WorkflowJobResponse:
        job = await self._get_owned_job(job_id, caller)
        if job.status == DurableJobStatus.COMPLETED and job.result:
            return workflow_response_from_output_events(
                job.result.get("output_events", []), flow_id=job.flow_id, job_id=job_id
            )
        errors = (
            [ErrorDetail(error=job.error.get("error", "unknown error"), code=job.error.get("code"))]
            if job.error
            else []
        )
        return WorkflowJobResponse(
            job_id=job_id,
            flow_id=job.flow_id,
            status=JobStatus(job.status.value),
            errors=errors,
        )

    async def stop_job(self, job_id: str, caller: Any) -> WorkflowStopResponse:
        await self._get_owned_job(job_id, caller)
        await self.jobs.write_signal(job_id, SignalType.STOP)
        await self.jobs.cancel_active_job(job_id)
        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
        return WorkflowStopResponse(job_id=job_id, message="Stop signal recorded; job cancelled.")

    async def pending_request(self, job_id: str, caller: Any) -> dict[str, Any]:
        job = await self._get_owned_job(job_id, caller)
        pending = (job.job_metadata or {}).get("pending")
        if job.status != DurableJobStatus.SUSPENDED or not pending:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"error": "No pending human input", "code": "NO_PENDING_REQUEST", "job_id": job_id},
            )
        return pending

    async def stream_events(self, job_id: str, caller: Any, *, last_event_id: str | None) -> StreamingResponse:
        """Replay the durable event log as SSE, tailing until the run ends or suspends.

        Backs the advertised ``links.events`` URL: events are read from the job's
        ``job_events`` log after ``Last-Event-ID`` and streamed with the seq as the
        SSE id, so a reconnect resumes exactly where it left off.
        """
        await self._get_owned_job(job_id, caller)
        return StreamingResponse(
            self._event_frames(job_id, after_seq=_parse_last_event_id(last_event_id)),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def _event_frames(self, job_id: str, *, after_seq: int) -> AsyncIterator[bytes]:
        seq = after_seq
        while True:
            events = await self.jobs.read_events(job_id, after_seq=seq)
            for event in events:
                yield _sse_for(event)
            if events:
                seq = events[-1].seq
            job = await self.jobs.get_job(job_id)
            if job is None or job.status not in _STREAMING_ACTIVE:
                # Status flips only after its terminal/pause event is appended, so a
                # final drain catches an event written between the read above and now.
                for event in await self.jobs.read_events(job_id, after_seq=seq):
                    yield _sse_for(event)
                return
            await asyncio.sleep(_EVENT_POLL_INTERVAL_S)

    async def resume_job(self, job_id: str, request: WorkflowResumeRequest, caller: Any) -> WorkflowResumeResponse:
        job = await self._get_owned_job(job_id, caller)
        pending = (job.job_metadata or {}).get("pending") or {}
        if pending.get("request_id") != request.request_id:
            raise _not_resumable(job_id)
        allowed = pending.get("allowed_decisions") or []
        if allowed and (request.decision or {}).get("action_id") not in allowed:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "error": "Invalid decision",
                    "code": "INVALID_DECISION",
                    "message": "decision.action_id is not one of the pending request's allowed_decisions.",
                    "job_id": job_id,
                },
            )
        owner = str(uuid4())
        if not await self.jobs.claim_suspended_for_resume(job_id, owner=owner):
            raise _not_resumable(job_id)

        run_id = (job.job_metadata or {}).get("run_id")
        checkpoint = await self.checkpoints.load_by_run_id(run_id) if run_id else None
        if checkpoint is None:
            await self.jobs.finish_run(
                job_id,
                DurableJobStatus.FAILED,
                owner=owner,
                error={"error": "Paused run has no recoverable checkpoint."},
                event=[
                    ("error", {"error": "Paused run has no recoverable checkpoint.", "code": "checkpoint_missing"}),
                    ("end", {}),
                ],
            )
            raise _not_resumable(job_id)

        graph = Graph.resume_from_checkpoint(checkpoint, checkpoint_store=self.checkpoints)
        self._attach_stores(job_id, graph)
        apply_run_defaults(
            graph, session_id=graph.session_id, user_id=job.user_id or None, overwrite_user_id=bool(job.user_id)
        )
        requested_action = (request.decision or {}).get("action_id")
        decision = reroute_decision_on_timeout(pending, request.decision or {})
        if decision.get("action_id") != requested_action:
            # The late answer was rerouted (fallback branch or the expired sentinel);
            # record why, so /events readers can tell an expiry from an empty-output run.
            await self.jobs.append_event(
                job_id,
                "human_input_expired",
                {
                    "request_id": request.request_id,
                    "requested_action": requested_action,
                    "rerouted_to": decision.get("action_id"),
                    "timeout_seconds": pending.get("timeout_seconds"),
                },
            )
        graph.human_input_decisions = {
            **(getattr(graph, "human_input_decisions", {}) or {}),
            request.request_id: decision,
        }
        for vertex in graph.vertices:
            if request_id_targets_vertex(request.request_id, vertex.id, str(graph.run_id)):
                vertex.built = False
        # Re-run the fixpoint post-un-build: a dropped producer feeding only the request
        # vertex was still built at restore time, and its restored None would crash the re-run.
        _unbuild_needed_dropped_producers(graph)
        await self.jobs.update_metadata(job_id, {"pending": None})
        await self.jobs.append_event(job_id, "human_input_decision", {"request_id": request.request_id, **decision})
        self._spawn(job_id, self._drive(job_id, graph, owner=owner))
        return WorkflowResumeResponse(job_id=job_id, status="resuming", message="Resume accepted")

    def _spawn(self, job_id: str, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks[job_id] = task

        def discard_finished(finished: asyncio.Task) -> None:
            if self._tasks.get(job_id) is finished:
                self._tasks.pop(job_id, None)

        task.add_done_callback(discard_finished)

    def _attach_stores(self, job_id: str, graph: Graph) -> None:
        graph.job_id = job_id
        graph.checkpointing_enabled = True
        graph.checkpoint_store = self.checkpoints

    async def _run_job(self, job_id: str, graph: Graph, parsed: ParsedWorkflowRun, caller: Any) -> None:
        owner = str(uuid4())
        if not await self.jobs.claim_queued_for_run(job_id, owner=owner):
            return
        from lfx.cli.runtime_variables import apply_global_vars_to_graph

        self._attach_stores(job_id, graph)
        user_id = self._run_user_id(caller)
        apply_run_defaults(graph, session_id=parsed.session_id, user_id=user_id, overwrite_user_id=user_id is not None)
        apply_global_vars_to_graph(graph, parsed.globals)
        if parsed.input_value:
            graph._set_inputs([], {INPUT_FIELD_NAME: parsed.input_value}, "chat")  # noqa: SLF001
        await self._drive(job_id, graph, owner=owner)

    async def _drive(self, job_id: str, graph: Graph, *, owner: str) -> None:
        """Run the graph to its next terminal state and persist it on the job row."""
        from lfx.cli.runtime_variables import build_request_variables_from_global_vars

        async def check_lease(job_id: str) -> PauseDecision:
            return RUN if await self.jobs.owns_run(job_id, owner=owner) else CANCEL

        graph.pause_probe = check_lease
        scope_vars = build_request_variables_from_global_vars(graph.context.get("request_variables"))
        scope_token = activate_request_variables(scope_vars or None)
        no_env_token = activate_no_env_fallback(disabled=bool(graph.context.get("no_env_fallback")))
        heartbeat = None
        try:
            # Graph.process is a third entry point alongside async_start and arun, and the one the
            # durable/background path uses, so it needs its own application span or every job run
            # here is invisible to the operator's APM.
            with execution_protocol("lfx.serve"), graph.flow_execution_span():
                run_task = asyncio.create_task(graph.process(fallback_to_env_vars=False))
                heartbeat = asyncio.create_task(self._heartbeat(job_id, owner=owner, run_task=run_task))
                await run_task
        except GraphPausedException as pause:
            data = pause.data or {}
            await self.jobs.finish_run(
                job_id,
                DurableJobStatus.SUSPENDED,
                owner=owner,
                metadata={"run_id": str(graph.run_id), "pending": data},
                event=("human_input_request", data),
            )
            return
        except asyncio.CancelledError:
            await self.jobs.finish_run(job_id, DurableJobStatus.CANCELLED, owner=owner)
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"Durable background job {job_id} failed: {exc}")
            await self.jobs.finish_run(
                job_id,
                DurableJobStatus.FAILED,
                owner=owner,
                error={"error": str(exc), "type": type(exc).__name__},
                event=[
                    ("error", {"error": str(exc), "type": type(exc).__name__}),
                    ("end", {}),
                ],
            )
        else:
            await self._complete(job_id, graph, owner=owner)
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
                with suppress(asyncio.CancelledError):
                    await heartbeat
            reset_no_env_fallback(no_env_token)
            reset_request_variables(scope_token)

    async def _complete(self, job_id: str, graph: Graph, *, owner: str) -> None:
        output_events: list[dict[str, Any]] = []
        for vertex in graph.vertices:
            is_terminal = not graph.successor_map.get(vertex.id, [])
            if not is_terminal or not vertex.built or vertex.result is None:
                continue
            component_id, component_output = _process_terminal_vertex(vertex, {vertex.id: vertex.result})
            output_events.append({"component_id": component_id, **component_output.model_dump()})
        await self.jobs.finish_run(
            job_id,
            DurableJobStatus.COMPLETED,
            owner=owner,
            result={"output_events": output_events},
            event=("end", {}),
        )


def _register_resume_routes(router: APIRouter, host: DurableServeWorkflowHost) -> None:
    @router.post("/{job_id}/resume", summary="Resume Workflow (v2 human-in-the-loop)")
    async def resume_workflow(job_id: str, request: WorkflowResumeRequest, http_request: Request):
        caller = await host.resolve_caller(http_request)
        return await host.resume_job(job_id, request, caller)

    @router.get("/{job_id}/pending", summary="Pending human-input request (v2 background)")
    async def pending_request(job_id: str, http_request: Request):
        caller = await host.resolve_caller(http_request)
        return await host.pending_request(job_id, caller)

    @router.get("/{job_id}/events", response_model=None, summary="Re-attach to a background run (v2 SSE)")
    async def stream_events(job_id: str, http_request: Request):
        caller = await host.resolve_caller(http_request)
        return await host.stream_events(job_id, caller, last_event_id=http_request.headers.get("Last-Event-ID"))


def create_durable_workflow_router(registry, verify_api_key, *, db_path: Path) -> APIRouter:
    """The v2 workflow router for serve with durable background + HITL resume routes."""
    host = DurableServeWorkflowHost(registry, verify_api_key, db_path=db_path)
    router = create_workflow_router(host, developer_api_guard=False)
    _register_resume_routes(router, host)
    durable_router = APIRouter(lifespan=host.lifespan)
    durable_router.include_router(router)
    return durable_router
