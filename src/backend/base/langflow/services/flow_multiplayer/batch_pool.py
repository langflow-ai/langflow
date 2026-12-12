"""Fixed process pool for WAL write batching."""

from __future__ import annotations

import asyncio
import os
import sys
from contextlib import suppress
from http import HTTPStatus
from itertools import count
from time import monotonic_ns
from typing import TYPE_CHECKING, Any

from lfx.log.logger import logger

from langflow.services.deps import get_db_service, get_settings_service, session_scope
from langflow.services.flow_multiplayer import admission_checkout, bench, config
from langflow.services.flow_multiplayer.batch_wire import encode_frame, read_frame
from langflow.services.flow_multiplayer.cache import CACHE
from langflow.services.flow_multiplayer.writes import OpsRefusedError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.services.flow_multiplayer.write_request import OpsRequest

_STARTUP_TIMEOUT = 45
_STOP_TIMEOUT = 5
_RESET = encode_frame({"type": "reset"})
_IpcTiming = dict[str, int] | None
_RequestResult = tuple[dict[str, Any], int, _IpcTiming] | None
_IPC_DURATIONS = (
    ("ipc_submit_to_enqueue_ms", "editor_ipc_submit_ns", "editor_ipc_enqueue_ns"),
    ("ipc_enqueue_to_write_ms", "editor_ipc_enqueue_ns", "editor_ipc_write_ns"),
    ("ipc_frame_decode_ms", "editor_ipc_decode_start_ns", "editor_ipc_decoded_ns"),
    ("ipc_decode_to_dispatch_ms", "editor_ipc_decoded_ns", "editor_ipc_set_result_ns"),
    ("ipc_result_to_resume_ms", "editor_ipc_set_result_ns", "editor_ipc_resume_ns"),
    ("ipc_write_to_rust_arrival_ms", "editor_ipc_write_ns", "rust_request_arrived_ns"),
    ("ipc_rust_finish_to_decode_ms", "rust_transaction_finished_ns", "editor_ipc_decoded_ns"),
)
_RUST_GROUP_CLOCKS = ("group_started_ns", "transaction_finished_ns", "previous_reply_flushed_ns")


class WorkerUnavailableError(RuntimeError):
    """A worker exited before returning the outcome of a write."""


class BatchQueueFullError(RuntimeError):
    """The flow already has the maximum number of pending requests."""


class BatchWorker:
    def __init__(self, command: tuple[str, ...], env: dict[str, str]) -> None:
        self.command = command
        self.env = env
        self.flow_id: UUID | None = None
        self.ready = False
        self.last_used = 0
        self.pending: dict[int, tuple[asyncio.Future[_RequestResult], _IpcTiming]] = {}
        # A worker can switch flows while earlier requests are still pending, so each
        # reply is checked against the flow of its own request.
        self.pending_flows: dict[int, UUID] = {}
        self.outgoing: asyncio.Queue[tuple[bytes, _IpcTiming]] = asyncio.Queue()
        self.initialized: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self.task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while True:
            process = None
            try:
                process = await asyncio.create_subprocess_exec(
                    *self.command,
                    env=self.env,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                )
                if process.stdin is None or process.stdout is None:
                    msg = "Missing flow write worker pipes"
                    raise WorkerUnavailableError(msg)
                header = await asyncio.wait_for(read_frame(process.stdout), _STARTUP_TIMEOUT)
                if header is None or header[0].get("type") != "ready":
                    msg = "Flow write worker did not start"
                    raise WorkerUnavailableError(msg)
                self.ready = True
                if not self.initialized.done():
                    self.initialized.set_result(None)
                bench.event("write_worker_ready", worker_pid=process.pid, rss_bytes=header[0].get("rss_bytes"))
                sender = asyncio.create_task(self._send(process.stdin))
                receiver = asyncio.create_task(self._receive(process.stdout, process.pid))
                try:
                    done, _ = await asyncio.wait((sender, receiver), return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                finally:
                    for task in (sender, receiver):
                        task.cancel()
                    await asyncio.gather(sender, receiver, return_exceptions=True)
            except Exception as error:  # noqa: BLE001 -- a new process reloads committed state
                if not self.initialized.done():
                    self.initialized.set_exception(WorkerUnavailableError(type(error).__name__))
                    return
                logger.warning("Flow write worker stopped", error_type=type(error).__name__)
            finally:
                self.ready = False
                for flow_id in set(self.pending_flows.values()):
                    CACHE.evict(flow_id)
                self.flow_id = None
                for future, _ in self.pending.values():
                    if not future.done():
                        future.set_result(None)
                self.pending.clear()
                self.pending_flows.clear()
                self.outgoing = asyncio.Queue()
                if process is not None and process.returncode is None:
                    if process.stdin is not None:
                        process.stdin.close()
                    try:
                        await asyncio.wait_for(process.wait(), _STOP_TIMEOUT)
                    except asyncio.TimeoutError:
                        with suppress(ProcessLookupError):
                            process.kill()
                        await process.wait()
            await asyncio.sleep(0.1)

    async def _send(self, writer: asyncio.StreamWriter) -> None:
        while True:
            frame, timing = await self.outgoing.get()
            if timing is not None:
                timing["editor_ipc_write_ns"] = monotonic_ns()
            writer.write(frame)
            await writer.drain()

    async def _receive(self, reader: asyncio.StreamReader, pid: int) -> None:
        measure = config.bench_enabled()
        while True:
            decode_timing: dict[str, int] | None = {} if measure else None
            frame = await read_frame(reader, timing=decode_timing)
            if frame is None:
                break
            header, _ = frame
            if header.get("type") != "group" or any(
                str(self.pending_flows.get(result["id"])) != header["flow_id"] for result in header["results"]
            ):
                msg = "Unexpected flow write worker response"
                raise WorkerUnavailableError(msg)
            results = header.pop("results")
            bench.event(
                "write_group",
                worker_pid=pid,
                **{key: value for key, value in header.items() if key != "type"},
                **(decode_timing or {}),
            )
            for result in results:
                future, timing = self.pending.pop(result["id"])
                del self.pending_flows[result["id"]]
                if future.done():
                    # The request can disconnect after submission. The worker
                    # still finishes the write and the slot keeps it until this reply.
                    continue
                if timing is not None:
                    if decode_timing is not None:
                        timing.update(decode_timing)
                    for key in _RUST_GROUP_CLOCKS:
                        if header.get(key) is not None:
                            timing[f"rust_{key}"] = header[key]
                    if result.get("request_arrived_ns") is not None:
                        timing["rust_request_arrived_ns"] = result["request_arrived_ns"]
                    timing["editor_ipc_set_result_ns"] = monotonic_ns()
                future.set_result((result, header["size"], timing))
        msg = "Flow write worker closed its output pipe"
        raise WorkerUnavailableError(msg)

    def submit(self, flow_id: UUID, actor_id: UUID, request: OpsRequest, ticket: int) -> asyncio.Future[_RequestResult]:
        timing = {"editor_ipc_submit_ns": monotonic_ns()} if bench.record() is not None else None
        if self.flow_id is not None and self.flow_id != flow_id:
            self.outgoing.put_nowait((_RESET, None))
        self.flow_id = flow_id
        self.last_used = ticket
        frame = encode_frame(
            {
                "type": "write",
                "id": ticket,
                "flow_id": str(flow_id),
                "actor_id": str(actor_id),
                "request_id": request.request_id,
                "base_revision": None if request.base_revision is None else min(int(request.base_revision), 2**63 - 1),
                "count": request.count,
            },
            request.operations_json,
        )
        future: asyncio.Future[_RequestResult] = asyncio.get_running_loop().create_future()
        self.pending[ticket] = (future, timing)
        self.pending_flows[ticket] = flow_id
        if timing is not None:
            timing["editor_ipc_enqueue_ns"] = monotonic_ns()
        self.outgoing.put_nowait((frame, timing))
        return future


class BatchPool:
    def __init__(self, command: tuple[str, ...], env: dict[str, str], slots: int, queue_max: int) -> None:
        self.workers = [BatchWorker(command, env) for _ in range(slots)]
        self.queue_max = queue_max
        self.direct_await = config.bench_enabled() and os.environ.get("LANGFLOW_OPS_BENCH_DIRECT_WORKER_AWAIT") == "1"
        self._tickets = count(1)

    async def wait_ready(self) -> None:
        await asyncio.gather(*(worker.initialized for worker in self.workers))

    async def close(self) -> None:
        for worker in self.workers:
            worker.task.cancel()
        await asyncio.gather(*(worker.task for worker in self.workers), return_exceptions=True)

    async def apply(self, flow_id: UUID, actor_id: UUID, request: OpsRequest) -> dict[str, Any]:
        worker = next((slot for slot in self.workers if slot.flow_id == flow_id), None)
        if worker is None:
            # Plain LRU: take the least recently used worker even when it still has
            # pending requests. The worker finishes them in order before it switches flows.
            worker = min(
                (slot for slot in self.workers if slot.ready),
                key=lambda slot: slot.last_used,
                default=None,
            )
        if worker is None or len(worker.pending) >= self.queue_max:
            raise BatchQueueFullError
        future = worker.submit(flow_id, actor_id, request, next(self._tickets))
        result = await future if self.direct_await else await asyncio.shield(future)
        if result is None:
            raise WorkerUnavailableError
        answer, group_size, timing = result
        if timing is not None:
            timing["editor_ipc_resume_ns"] = monotonic_ns()
            bench.put("worker_ticket", answer["id"])
            for name, value in timing.items():
                bench.put(name, value)
            for metric, started, finished in _IPC_DURATIONS:
                if started in timing and finished in timing:
                    bench.add(metric, (timing[finished] - timing[started]) / 1_000_000)
        bench.add("group_wait", answer["wait_ms"])
        bench.put("group_size", group_size)
        if answer["status"] != HTTPStatus.OK:
            raise OpsRefusedError(answer["status"], answer["body"])
        bench.put("result", answer["body"]["status"])
        return answer["body"]


_pool: BatchPool | None = None


async def start() -> bool:
    global _pool  # noqa: PLW0603
    if not config.batching_enabled():
        return False
    if config.write_mode() != "wal":
        msg = "Flow write batching requires LANGFLOW_FLOW_WRITE_MODE=wal"
        raise ValueError(msg)
    settings = get_settings_service().settings
    env = dict(os.environ)
    env.update(
        LANGFLOW_DATABASE_URL=get_db_service().database_url,
        LANGFLOW_FLOW_OP_LOG_ROW_OPS_LIMIT=str(settings.flow_op_log_row_ops_limit),
        LANGFLOW_FLOW_OP_LOG_ROW_BYTES_LIMIT=str(settings.flow_op_log_row_bytes_limit),
        LANGFLOW_FLOW_REVISION_CHECKPOINT_CADENCE=str(settings.flow_revision_checkpoint_cadence),
        LANGFLOW_FLOW_CHECKPOINT_MIN_INTERVAL_SECONDS=str(settings.flow_checkpoint_min_interval_seconds),
        LANGFLOW_FLOW_REVISION_RETENTION_WINDOW=str(settings.flow_revision_retention_window),
        LANGFLOW_FLOW_REVISION_COMPACTION_STEP=str(config.compaction_step()),
        LANGFLOW_INTERNAL_FLOW_WRITE_CHILD="1",
    )
    worker = os.environ.get("LANGFLOW_FLOW_WRITE_WORKER", "python")
    if worker == "python":
        command = (sys.executable, "-m", "langflow.services.flow_multiplayer.batch_worker")
    elif worker == "rust":
        command = ("lfx-ops-worker",)
    else:
        msg = "LANGFLOW_FLOW_WRITE_WORKER must be python or rust"
        raise ValueError(msg)
    config.batch_window_ms()
    config.batch_group_max()
    pool = BatchPool(command, env, config.cache_max_flows(), config.batch_queue_max())
    try:
        await pool.wait_ready()
    except BaseException:
        await pool.close()
        raise
    _pool = pool
    return True


async def stop() -> None:
    global _pool  # noqa: PLW0603
    if _pool is not None:
        pool = _pool
        _pool = None
        await pool.close()


async def apply_batched_ops(
    flow_id: UUID,
    actor_id: UUID,
    request: OpsRequest,
    authorize: Callable[[AsyncSession], Awaitable[None]],
) -> dict[str, Any]:
    if _pool is None:
        raise WorkerUnavailableError
    checkout = admission_checkout.session if admission_checkout.active() else session_scope
    bench.put("admission_db_phase", "permission")
    try:
        async with checkout() as session:
            await authorize(session)
    finally:
        await admission_checkout.release()
        bench.put("admission_db_phase", None)
    return await _pool.apply(flow_id, actor_id, request)
