"""Python process that groups WAL writes for one assigned flow at a time."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from langflow.services.flow_multiplayer import config
from langflow.services.flow_multiplayer.batch_transaction import (
    BatchRefusal,
    apply_group,
    checkpoint_group,
    reset_worker_flow,
)
from langflow.services.flow_multiplayer.batch_wire import encode_frame, read_frame
from langflow.services.flow_multiplayer.write_request import OpsRequest

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


@dataclass
class Incoming:
    header: dict[str, Any]
    body: bytes
    at: float


async def _read_requests(queue: asyncio.Queue[Incoming | None]) -> None:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    transport, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer)
    try:
        while (frame := await read_frame(reader)) is not None:
            header, body = frame
            await queue.put(Incoming(header, body, loop.time()))
    finally:
        transport.close()
        await queue.put(None)


async def _groups(
    queue: asyncio.Queue[Incoming | None], bytes_limit: int
) -> AsyncIterator[tuple[list[Incoming], float]]:
    """Group the queued writes for one flow.

    The batch window runs from the start of the previous group, so writes collect while
    that group's transaction runs. A group starts when the window has passed and a write
    is waiting; a worker that was idle for longer than the window starts at once.
    """
    loop = asyncio.get_running_loop()
    last_start: float | None = None
    carry = await queue.get()
    while carry is not None:
        first = carry
        carry = None
        if first.header["type"] == "reset":
            reset_worker_flow()
            carry = await queue.get()
            continue
        group = [first]
        size = len(first.body)
        window = config.batch_window_ms()
        deadline = loop.time() if last_start is None else last_start + window / 1000
        eof = False
        linger_ms = 0.0
        yielded = False
        while len(group) < config.batch_group_max() and size < bytes_limit:
            if queue.empty():
                left = deadline - loop.time()
                if not window or left <= 0:
                    if yielded:
                        break
                    # Let the reader queue the frames already in the pipe.
                    yielded = True
                    await asyncio.sleep(0)
                    continue
                wait_started = loop.time()
                try:
                    next_request = await asyncio.wait_for(queue.get(), left)
                except asyncio.TimeoutError:
                    break
                finally:
                    linger_ms += (loop.time() - wait_started) * 1000
            else:
                next_request = queue.get_nowait()
            if next_request is None:
                eof = True
                break
            if (
                next_request.header["type"] != "write"
                or next_request.header["flow_id"] != first.header["flow_id"]
                or size + len(next_request.body) > bytes_limit
            ):
                carry = next_request
                break
            group.append(next_request)
            size += len(next_request.body)
        last_start = loop.time()
        yield group, linger_ms
        if eof:
            return
        if carry is None:
            carry = await queue.get()


def _rss_bytes() -> int | None:
    with suppress(OSError, ValueError):
        return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    return None


def _reply(header: dict[str, Any]) -> None:
    sys.stdout.buffer.write(encode_frame(header))
    sys.stdout.buffer.flush()


async def _run_groups(sessions: async_sessionmaker[AsyncSession], queue: asyncio.Queue[Incoming | None]) -> None:
    loop = asyncio.get_running_loop()
    op_limit = int(os.environ["LANGFLOW_FLOW_OP_LOG_ROW_OPS_LIMIT"])
    bytes_limit = int(os.environ["LANGFLOW_FLOW_OP_LOG_ROW_BYTES_LIMIT"])
    cadence = int(os.environ["LANGFLOW_FLOW_REVISION_CHECKPOINT_CADENCE"])
    min_interval = float(os.environ.get("LANGFLOW_FLOW_CHECKPOINT_MIN_INTERVAL_SECONDS", "0"))
    retention = int(os.environ["LANGFLOW_FLOW_REVISION_RETENTION_WINDOW"])
    compaction_step = int(os.environ["LANGFLOW_FLOW_REVISION_COMPACTION_STEP"])
    async for batch, linger_ms in _groups(queue, bytes_limit):
        start = loop.time()
        flow_id = UUID(batch[0].header["flow_id"])
        requests = [
            (
                UUID(item.header["actor_id"]),
                OpsRequest(item.header["request_id"], item.header["base_revision"], item.body, item.header["count"]),
            )
            for item in batch
        ]
        async with sessions() as session:
            transaction_start = loop.time()
            cpu_start = time.process_time()
            results = await apply_group(session, flow_id, requests, row_ops_limit=op_limit, row_bytes_limit=bytes_limit)
            transaction_ms = (loop.time() - transaction_start) * 1000
            cpu_ms = (time.process_time() - cpu_start) * 1000
        answers = []
        refused = 0
        for item, result in zip(batch, results, strict=True):
            status, body = 200, result
            if isinstance(result, BatchRefusal):
                status, body = result.status, result.detail
                refused += 1
            answers.append(
                {"id": item.header["id"], "wait_ms": (start - item.at) * 1000, "status": status, "body": body}
            )
        _reply(
            {
                "type": "group",
                "flow_id": str(flow_id),
                "size": len(batch),
                "accepted": len(batch) - refused,
                "refused": refused,
                "transaction_ms": transaction_ms,
                "linger_ms": linger_ms,
                "cpu_ms": cpu_ms,
                "rss_bytes": _rss_bytes(),
                "db_transactions": 1,
                "results": answers,
            }
        )
        try:
            async with sessions() as session:
                await checkpoint_group(
                    session,
                    flow_id,
                    results,
                    cadence=cadence,
                    min_interval=min_interval,
                    retention_window=retention,
                    compaction_step=compaction_step,
                )
        except Exception as exc:  # noqa: BLE001 -- the write reply has already been sent
            sys.stderr.write(f"Flow write worker checkpoint failed: {type(exc).__name__}\n")


async def main() -> None:
    engine = create_async_engine(
        os.environ["LANGFLOW_DATABASE_URL"],
        pool_size=1,
        max_overflow=0,
        connect_args={"options": "-c timezone=utc", "prepare_threshold": None},
    )
    queue: asyncio.Queue[Incoming | None] = asyncio.Queue()
    try:
        async with engine.connect():
            pass
        config.engine()
        _reply({"type": "ready", "rss_bytes": _rss_bytes()})
        sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        tasks = [asyncio.create_task(_read_requests(queue)), asyncio.create_task(_run_groups(sessions, queue))]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:  # noqa: BLE001 -- restart from the log and avoid printing database credentials
        sys.exit(f"Flow write worker failed: {type(exc).__name__}")
