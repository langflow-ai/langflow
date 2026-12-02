"""Drive a background workflow run through a StreamAdapter.

The runner consumes ``(frame_bytes, event_type)`` pairs from a frame source
(the v1 build-vertex loop wrapped by ``_stream_event_frames``), and for each:

* durable frame   -> ``JobService.append_event`` (assigns a seq) + publish live
* ephemeral frame -> publish live only, tagged with the last durable seq

Between frames it polls the durable STOP signal at the vertex boundary and
cooperatively cancels. Terminal handling writes durable ``result``/``error``,
closes the live bus, and routes the status transition through
``JobService.execute_with_status`` so TIMED_OUT / CANCELLED / FAILED mapping is
reused from the single source of truth.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from lfx.log.logger import logger
from lfx.workflow.adapters.langflow import WORKFLOW_OUTPUT_CAPTURE_EVENT, WORKFLOW_STOP_CHECKPOINT_EVENT

from langflow.services.background_execution.live_bus import LiveFrame
from langflow.services.database.models.jobs.model import JobStatus, SignalType
from langflow.services.jobs.exceptions import HUMAN_INPUT_REQUIRED_EVENT, JobNotClaimable, PauseRequested
from langflow.services.telemetry.context import telemetry_user_context

if TYPE_CHECKING:
    from uuid import UUID

    from lfx.workflow.adapters import StreamAdapter

    from langflow.services.background_execution.live_bus import InMemoryLiveBus
    from langflow.services.jobs.service import JobService

# A frame source yields (sse_frame_bytes, protocol_event_type) pairs.
FrameSource = Callable[..., AsyncIterator[tuple[bytes, str]]]

# Receives the hydrated checkpoint (or None) + the human decision on resume.
ResumeHook = Callable[[Any, Any], Any]

__all__ = ["HUMAN_INPUT_REQUIRED_EVENT", "FrameSource", "JobRunner", "ResumeHook"]


async def _passthrough_resume_hook(checkpoint: Any, decision: Any) -> None:  # noqa: ARG001
    return None


class JobRunner:
    def __init__(
        self,
        *,
        job_service: JobService,
        live_bus: InMemoryLiveBus,
        adapter: StreamAdapter,
        frame_source: FrameSource,
        job_timeout: float | None = None,
        owner: str | None = None,
        heartbeat_interval_s: float = 15.0,
        resume_hook: ResumeHook | None = None,
        checkpoint_store: Any = None,
        input_deadline_s: float | None = None,
    ) -> None:
        self._jobs = job_service
        self._bus = live_bus
        self._adapter = adapter
        self._frame_source = frame_source
        # Producer (LE-1447/1449) supplies the real decision fold-back; default no-op.
        self._resume_hook = resume_hook or _passthrough_resume_hook
        self._checkpoint_store = checkpoint_store
        # When set, the whole run is bounded by this wall-clock budget; an overrun
        # surfaces as asyncio.TimeoutError, which execute_with_status maps to
        # TIMED_OUT. None means unbounded (the prior behaviour).
        self._job_timeout = job_timeout
        # Human-latency budget for a SUSPENDED run, independent of _job_timeout. When set,
        # the suspend path stamps a deadline the sweep enforces; None disables it (LE-1452).
        self._input_deadline_s = input_deadline_s
        # Liveness: while a run is in flight, a background task refreshes the
        # job-row heartbeat so a reconciler can tell this live run from a
        # genuinely orphaned one. ``owner`` is a process-unique token; when None
        # (scripted tests that don't care about liveness) the heartbeat is off.
        self._owner = owner
        self._heartbeat_interval_s = max(heartbeat_interval_s, 0.1)

    async def run(self, *, job_id: UUID, source_kwargs: dict[str, Any]) -> None:
        """Execute one background job to a terminal state."""
        heartbeat_task = None

        async def _wrapped() -> None:
            nonlocal heartbeat_task
            # Start renewing only after execute_with_status has accepted this owner.
            heartbeat_task = self._start_heartbeat(job_id)
            # Per-pass clock: paused time never accrues here (resume re-enqueues a fresh
            # run). The suspend-window budget is the separate input deadline (LE-1452).
            job = await self._jobs.get_job_by_job_id(job_id)
            user_id = (job.job_metadata or {}).get("telemetry_user_id") if job is not None else None
            with telemetry_user_context(user_id):
                drive = self._drive_with_lease(
                    job_id=job_id, source_kwargs=source_kwargs, heartbeat_task=heartbeat_task
                )
                if self._job_timeout is not None:
                    await asyncio.wait_for(drive, timeout=self._job_timeout)
                else:
                    await drive

        paused = False
        lease_lost = False
        try:
            await self._jobs.execute_with_status(job_id, _wrapped, owner=self._owner)
        except JobNotClaimable:
            # Another worker owns this row. Stop without writing a status, closing the
            # bus as a failure or appending a terminal event: all of those would stamp
            # this process's verdict onto a run somebody else is executing.
            lease_lost = True
            await logger.awarning(f"Worker: job {job_id} was claimed by another worker; standing down")
        except PauseRequested as exc:
            # Stop the heartbeat BEFORE stamping suspend metadata: both are whole-blob
            # read-modify-writes, so a beat racing the stamp would clobber the request id.
            await self._stop_heartbeat(heartbeat_task)
            heartbeat_task = None
            try:
                await self._suspend(job_id, exc)
            except JobNotClaimable:
                lease_lost = True
                await logger.awarning(f"Worker: job {job_id} lost its lease before suspension; standing down")
            except Exception as suspend_exc:  # noqa: BLE001
                # Why: a failed suspend must not leave the job paused-but-broken with an open bus and a
                # hanging client; mark FAILED and leave paused=False so the finally closes the bus.
                await logger.aerror(f"Background job {job_id} failed to suspend: {suspend_exc}", exc_info=True)
                # If that write also fails, ownership is unknown. Leave cleanup to
                # the current owner or watchdog rather than consuming their STOP.
                lease_lost = True
                with contextlib.suppress(Exception):
                    failed = await self._jobs.terminalize_live_job(
                        job_id,
                        JobStatus.FAILED,
                        owner=self._owner,
                        error={"type": "suspend_failed", "detail": "Workflow suspension failed."},
                    )
                    lease_lost = not failed
            else:
                paused = True
                await logger.adebug(f"Background job {job_id} suspended for human input")
        except asyncio.CancelledError as exc:
            user_tagged = bool(exc.args) and exc.args[0] == "LANGFLOW_USER_CANCELLED"
            if not user_tagged and not await self._stop_requested(job_id):
                raise
            await logger.adebug(f"Background job {job_id} stopped")
        except Exception as exc:  # noqa: BLE001
            await logger.aerror(f"Background job {job_id} runner error: {exc}", exc_info=True)
        finally:
            await self._stop_heartbeat(heartbeat_task)
            if not paused and not lease_lost:
                with contextlib.suppress(Exception):
                    if await asyncio.shield(self._reconcile_stop(job_id)):
                        await logger.adebug(f"Background job {job_id} reconciled to CANCELLED after a racing stop")
                finalized = False
                with contextlib.suppress(Exception):
                    finalized = await asyncio.shield(self._finalize_terminal_event(job_id))
                if finalized:
                    await self._bus.close(str(job_id))

    async def _suspend(self, job_id: UUID, exc: PauseRequested) -> None:
        """Suspend mechanics: durable pause event + SUSPENDED status, no finalization.

        Records the pending request id so resume (LE-1446) can enforce single use.
        Deliberately does NOT call ``set_result``/``set_error``, the terminal-event
        finalizer, or close the live bus — the run is resumable.
        """
        metadata: dict[str, Any] = {}
        if exc.request_id is not None:
            metadata["pending_request_id"] = exc.request_id
        if self._input_deadline_s is not None:
            deadline = datetime.now(timezone.utc) + timedelta(seconds=self._input_deadline_s)
            metadata["input_deadline_at"] = deadline.isoformat()
        if exc.output_events:
            # Durable stash of the pre-pause terminal outputs so the resumed pass can
            # pre-seed its capture list. Deduped so a resume-pause-resume cycle does
            # not accumulate duplicates (the pre-seed already folds the prior stash in).
            metadata["pre_pause_outputs"] = self._dedup_outputs(exc.output_events)
        # Publish SUSPENDED only when the resume guard and pre-pause captures are
        # visible in the same committed row. Otherwise a racing resume can claim
        # the job between separate status and metadata transactions.
        if await self._jobs.suspend_job(job_id, metadata, owner=self._owner, event_payload=exc.payload) is None:
            msg = f"Job {job_id} is no longer ours to suspend"
            raise JobNotClaimable(msg)

    async def _drive_with_lease(
        self, *, job_id: UUID, source_kwargs: dict[str, Any], heartbeat_task: asyncio.Task | None
    ) -> None:
        """Stop execution when renewal proves this process no longer owns the job."""
        if heartbeat_task is None:
            await self._drive(job_id=job_id, source_kwargs=source_kwargs)
            return
        drive_task = asyncio.create_task(self._drive(job_id=job_id, source_kwargs=source_kwargs))
        try:
            done, _pending = await asyncio.wait({drive_task, heartbeat_task}, return_when=asyncio.FIRST_COMPLETED)
            if heartbeat_task in done and heartbeat_task.result() is False:
                msg = f"Job {job_id} lost its lease while running"
                raise JobNotClaimable(msg)
            await drive_task
        finally:
            if not drive_task.done():
                drive_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await drive_task

    async def _finalize_terminal_event(self, job_id: UUID) -> bool:
        """Backfill the error blob + terminal event for TIMED_OUT / CANCELLED.

        ``execute_with_status`` writes the TIMED_OUT/CANCELLED status but no
        durable error blob or terminal ``job_events`` row, so a consumer keying
        on a terminal event TYPE (not just stream close) would not find one. This
        appends ``run_timed_out`` / ``run_cancelled`` and, for a CANCELLED row
        that a racing completion left with a populated ``result``, clears the
        result and sets ``error={type: cancelled}`` so the terminal state is
        internally consistent (no CANCELLED row carrying a completed-run result).
        Returns False when a newer owner must finalize the run and close its bus.
        """
        job = await self._jobs.get_job_by_job_id(job_id)
        if job is None:
            return True
        if self._owner is not None and (job.job_metadata or {}).get("owner") not in (None, self._owner):
            return False
        if job.status == JobStatus.TIMED_OUT:
            if job.error is None:
                await self._jobs.set_error(job_id, {"type": "timed_out"})
            await self._jobs.append_event(job_id, "run_timed_out", {"type": "timed_out"})
        elif job.status == JobStatus.CANCELLED:
            # A late stop that won over a genuine completion may have left a
            # completed-run result behind — overwrite it so the row is consistent.
            if job.result is not None:
                await self._jobs.set_result(job_id, None)
            if job.error is None:
                await self._jobs.set_error(job_id, {"type": "cancelled"})
            await self._jobs.append_event(job_id, "run_cancelled", {"type": "cancelled"})
        return True

    def _start_heartbeat(self, job_id: UUID) -> asyncio.Task | None:
        """Spawn the periodic heartbeat task for a run (None when owner unset).

        The task renews the lease immediately, then on the interval until stopped.
        A rejected renewal returns False so the drive stops without finalizing
        another owner's run. A transient DB error does not end the heartbeat.
        """
        if self._owner is None:
            return None

        async def _beat() -> bool:
            while True:
                with contextlib.suppress(Exception):
                    renewal = asyncio.create_task(self._jobs.heartbeat(job_id, self._owner))
                    try:
                        renewed = await asyncio.shield(renewal)
                    except asyncio.CancelledError:
                        # A pause writes the same metadata immediately after stopping
                        # the heartbeat. Let its DB transaction settle before that
                        # write. Canceling a driver call can leave its writer active.
                        while not renewal.done():
                            with contextlib.suppress(asyncio.CancelledError, Exception):
                                await asyncio.shield(renewal)
                        if not renewal.cancelled():
                            renewal.exception()
                        raise
                    if renewed is False:
                        return False
                await asyncio.sleep(self._heartbeat_interval_s)

        return asyncio.create_task(_beat())

    @staticmethod
    async def _stop_heartbeat(task: asyncio.Task | None) -> None:
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task

    async def _reconcile_stop(self, job_id: UUID) -> bool:
        """Force CANCELLED when a STOP signal exists. Returns True if it acted.

        Also stamps the STOP signal ``consumed_at`` so it does not linger: an
        unconsumed STOP would grow the signals table and make a later re-enqueued
        run of the same job self-cancel off the stale signal. This runs in the
        runner's ``finally`` (shielded), so it is the single point where a stop is
        finalized — the right place to mark it consumed.
        """
        return await self._jobs.cancel_job_for_stop(job_id, owner=self._owner)

    async def _drive(self, *, job_id: UUID, source_kwargs: dict[str, Any]) -> None:
        """The wrapped coroutine: stream frames, persist, publish, finalize result/error."""
        resume = await self._maybe_resume(job_id)
        if resume is not None:
            source_kwargs = {**source_kwargs, "resume": resume}
        last_durable_seq = 0
        errored_payload: dict[str, Any] | None = None
        # Terminal outputs the run produced, captured so GET status can return
        # the result without forcing a /events re-attach. The frame source emits
        # a protocol-neutral off-wire capture for both langflow and AG-UI. The
        # public langflow ``output`` event is also accepted as a fallback for
        # injected/exported FrameSource implementations that do not emit the
        # private capture; final deduplication keeps the two paths from doubling.
        #
        # A resumed run starts a FRESH frame stream and the output loop skips
        # re-emitting checkpoint-restored vertices, so any terminal output the
        # pre-pause pass produced would be lost. Pre-seed from the stash _suspend
        # wrote to job_metadata; _dedup_outputs lets a re-emitted vertex overwrite
        # its stale entry at finalize (resumed pass wins).
        output_events: list[dict[str, Any]] = await self._load_pre_pause_outputs(job_id) if resume is not None else []
        async for frame_bytes, event_type in self._frame_source(**source_kwargs):
            if event_type == WORKFLOW_OUTPUT_CAPTURE_EVENT:
                # Off-wire terminal-output capture (both protocols): record it into
                # the in-memory result ONLY. Deliberately no ``append_event`` (never
                # in ``job_events``) and no ``publish`` (never on the live bus), so the
                # wire is unchanged and both protocols populate ``Job.result``.
                payload = self._decode_payload(frame_bytes)
                output_data = payload.get("data")
                if isinstance(output_data, dict):
                    output_events.append(output_data)
                continue
            if event_type == WORKFLOW_STOP_CHECKPOINT_EVENT:
                # Off-wire vertex boundary, emitted only when the per-vertex
                # frames this loop would otherwise poll on are suppressed. Poll
                # STOP and drop it: no append_event, no publish, so a narrowed
                # run stays as cancellable as a full one without putting graph
                # data on the wire or in the durable log.
                if await self._stop_requested(job_id):
                    raise self._user_cancelled()
                continue
            if event_type == HUMAN_INPUT_REQUIRED_EVENT:
                from langflow.services.jobs.service import _unwrap_pause_payload

                payload = self._decode_payload(frame_bytes)
                request = _unwrap_pause_payload(payload) or {}
                # Carry the pre-pause captures out with the exception so _suspend can
                # stash them; without this the resumed pass starts empty and the final
                # result drops every terminal output produced before the pause.
                raise PauseRequested(
                    payload=payload,
                    request_id=request.get("request_id"),
                    output_events=output_events,
                )
            if self._adapter.is_durable(event_type):
                # Vertex/milestone-boundary cooperative cancel: a STOP written to
                # the durable signal table flips the job at the next durable
                # frame. Poll only here (not on every ephemeral token): a stop is
                # honored at boundaries anyway, so a per-token DB read is wasted
                # work that scales with the token stream.
                if await self._stop_requested(job_id):
                    raise self._user_cancelled()
                payload = self._decode_payload(frame_bytes)
                seq = await self._jobs.append_event(job_id, event_type, payload)
                last_durable_seq = seq
                await self._bus.publish(str(job_id), LiveFrame(seq=seq, data=self._restamp_id(frame_bytes, seq)))
                if event_type == "output":
                    # Fallback for custom frame sources that emit the standard
                    # adapter event but not WORKFLOW_OUTPUT_CAPTURE_EVENT.
                    output_data = payload.get("data")
                    if isinstance(output_data, dict):
                        output_events.append(output_data)
                if event_type == self._adapter.terminal_error_type:
                    # Only a FATAL error terminates the run. A component may emit an
                    # ``error`` event that is a non-fatal notice (``data.error`` falsy);
                    # treating that as terminal recorded a completed run as FAILED while
                    # the stream still ended with ``end`` (BUG-01). Default to fatal when
                    # the shape is unexpected so a real error is never swallowed.
                    err_data = payload.get("data") if isinstance(payload, dict) else None
                    # Fatal unless ``data.error`` is explicitly present and falsy. A dict with
                    # no ``error`` key is an unexpected shape, so it defaults to fatal too — a
                    # real error is never swallowed.
                    is_fatal = not (isinstance(err_data, dict) and "error" in err_data and not err_data["error"])
                    if is_fatal:
                        errored_payload = payload
            else:
                await self._bus.publish(
                    str(job_id),
                    LiveFrame(
                        seq=last_durable_seq,
                        data=self._restamp_id(frame_bytes, last_durable_seq),
                        durable=False,
                    ),
                )

        # Final cooperative-stop check: a STOP that lands after the last frame
        # (or while a fast flow was finishing) must still win over a clean
        # completion, so a user's stop intent is never silently overwritten with
        # COMPLETED. Mirrors the old _finalize_job_status "never overwrite
        # CANCELLED" guard.
        if await self._stop_requested(job_id):
            raise self._user_cancelled()

        if errored_payload is not None:
            if not await self._jobs.set_live_error(
                job_id, errored_payload.get("data", errored_payload), owner=self._owner
            ):
                msg = f"Job {job_id} is no longer ours to fail"
                raise JobNotClaimable(msg)
            # Surface as a failure so execute_with_status writes FAILED.
            msg = "Background job emitted a terminal error event"
            raise RuntimeError(msg)
        if not await self._jobs.set_live_result(
            job_id, {"status": "completed", "outputs": self._dedup_outputs(output_events)}, owner=self._owner
        ):
            msg = f"Job {job_id} is no longer ours to complete"
            raise JobNotClaimable(msg)

    async def _load_pre_pause_outputs(self, job_id: UUID) -> list[dict[str, Any]]:
        """Return terminal outputs a prior suspend stashed in job_metadata, or [].

        Read once at the top of a resumed ``_drive`` to seed the capture list so
        outputs produced before the pause survive into the completed-run result.
        """
        job = await self._jobs.get_job_by_job_id(job_id)
        prior = (job.job_metadata or {}).get("pre_pause_outputs") if job else None
        if isinstance(prior, list):
            return [event for event in prior if isinstance(event, dict)]
        return []

    @staticmethod
    def _dedup_outputs(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Merge pre-pause and resumed-pass captures keyed by ``component_id``.

        A resumed run re-emits the branch vertices it had to rebuild, so one
        ``component_id`` can appear both in the pre-seeded pre-pause outputs and in
        the fresh captures. Keep each component's FIRST position (pre-pause outputs
        stay ahead of ones produced after resume) but its LATEST value (the resumed
        pass wins for anything it re-emitted). Events without a ``component_id`` are
        passed through untouched, in order.
        """
        index: dict[str, int] = {}
        merged: list[dict[str, Any]] = []
        for event in events:
            cid = event.get("component_id")
            if cid is not None and cid in index:
                merged[index[cid]] = event
                continue
            if cid is not None:
                index[cid] = len(merged)
            merged.append(event)
        return merged

    async def _maybe_resume(self, job_id: UUID) -> dict[str, Any] | None:
        data = await self._pending_resume(job_id)
        if data is None:
            return None
        checkpoint = await self._load_checkpoint(job_id)
        await self._resume_hook(checkpoint, data.get("decision"))
        await self._jobs.consume_signals(job_id, SignalType.RESUME)
        return {"request_id": data.get("request_id"), "decision": data.get("decision")}

    async def _pending_resume(self, job_id: UUID) -> dict[str, Any] | None:
        for signal in await self._jobs.unconsumed_signals(job_id):
            if signal.signal_type == SignalType.RESUME:
                return signal.data or {}
        return None

    async def _load_checkpoint(self, job_id: UUID) -> Any:
        store = self._checkpoint_store
        if store is None:
            from lfx.services.deps import get_checkpoint_service

            store = get_checkpoint_service()
        return await store.load_by_run_id(str(job_id))

    async def _stop_requested(self, job_id: UUID) -> bool:
        signals = await self._jobs.unconsumed_signals(job_id)
        return any(s.signal_type == SignalType.STOP for s in signals)

    @staticmethod
    def _user_cancelled() -> asyncio.CancelledError:
        exc = asyncio.CancelledError()
        exc.args = ("LANGFLOW_USER_CANCELLED",)
        return exc

    @staticmethod
    def _restamp_id(frame_bytes: bytes, seq: int) -> bytes:
        r"""Rewrite the SSE ``id:`` line so the live id == the durable ``seq``.

        The frame source (``_stream_event_frames``) bakes its OWN per-frame stream
        counter into ``id:`` — counting ephemeral tokens and initial frames too —
        so those ids live in a DIFFERENT namespace than ``job_events.seq``. A
        client's ``Last-Event-ID`` (a live id) is later fed to
        ``read_events(after_seq=...)`` (a durable seq), so the two MUST share one
        namespace or a reattach gaps/duplicates milestones. We re-stamp every live
        frame's id with its durable cursor (the row seq for a milestone, the last
        milestone's seq for an ephemeral token) so live ids and durable replay ids
        are one cursor. ``_row_to_frame`` already stamps replayed rows with
        ``id=row.seq``, so live and replay now agree byte-for-byte on the id line.

        Bare-JSON frames (scripted tests, no ``id:`` line) get one appended; a
        frame that already carries an ``id:`` line has it replaced.
        """
        from fastapi.sse import format_sse_event

        text = frame_bytes.decode("utf-8", errors="replace")
        data_str: str | None = None
        for line in text.splitlines():
            if line.startswith("data:"):
                data_str = line[len("data:") :].strip()
                break
        if data_str is None:
            # Not SSE-framed (bare JSON from scripted tests): frame it now with id.
            data_str = text.strip()
        return format_sse_event(data_str=data_str, id=str(seq))

    @staticmethod
    def _decode_payload(frame_bytes: bytes) -> dict[str, Any]:
        r"""Extract the durable JSON payload from a frame.

        The frame may be either a plain JSON object (scripted tests) or a real
        SSE-framed body from ``_stream_event_frames`` shaped like
        ``b"data: {...}\nid: 3\n\n"``. We pull the ``data:`` line's JSON when
        present, else parse the whole frame as JSON. On the off chance a frame
        is neither, persist a string fallback rather than crash the run.
        """
        text = frame_bytes.decode("utf-8", errors="replace")
        data_str = text
        if "data:" in text:
            for line in text.splitlines():
                if line.startswith("data:"):
                    data_str = line[len("data:") :].strip()
                    break
        try:
            return json.loads(data_str)
        except (ValueError, TypeError):
            return {"raw": text}
