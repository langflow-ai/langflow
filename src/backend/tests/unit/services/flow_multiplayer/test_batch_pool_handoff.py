from __future__ import annotations

import asyncio
from types import SimpleNamespace
from uuid import UUID

import pytest
from langflow.services.flow_multiplayer import batch_pool, bench, config
from langflow.services.flow_multiplayer.batch_wire import encode_frame
from langflow.services.flow_multiplayer.write_request import OpsRequest

_FLOW_ID = UUID(int=1)
_ACTOR_ID = UUID(int=2)
_REQUEST = OpsRequest(str(UUID(int=3)), None, b"[]", 0)


@pytest.fixture
def isolated_worker(monkeypatch):
    async def idle(_self):
        await asyncio.Future()

    monkeypatch.setattr(batch_pool.BatchWorker, "_run", idle)
    monkeypatch.setattr(config, "bench_enabled", lambda: True)
    monkeypatch.setattr(bench, "event", lambda *_args, **_kwargs: None)


def reply(*tickets):
    return encode_frame(
        {
            "type": "group",
            "flow_id": str(_FLOW_ID),
            "size": len(tickets),
            "results": [
                {"id": ticket, "wait_ms": 1, "status": 200, "body": {"status": "applied"}} for ticket in tickets
            ],
        }
    )


async def receive_reply(worker, *tickets):
    reader = asyncio.StreamReader()
    reader.feed_data(reply(*tickets))
    reader.feed_eof()
    with pytest.raises(batch_pool.WorkerUnavailableError, match="closed its output pipe"):
        await worker._receive(reader, pid=1)


@pytest.mark.asyncio
@pytest.mark.usefixtures("isolated_worker")
@pytest.mark.parametrize("direct", [False, True])
async def test_cancelled_write_is_retained_until_worker_reply(monkeypatch, direct):
    monkeypatch.setenv("LANGFLOW_OPS_BENCH_DIRECT_WORKER_AWAIT", str(int(direct)))
    pool = batch_pool.BatchPool(("test-worker",), {}, slots=1, queue_max=10)
    worker = pool.workers[0]
    worker.ready = True
    try:
        abandoned = asyncio.create_task(pool.apply(_FLOW_ID, _ACTOR_ID, _REQUEST))
        await asyncio.sleep(0)
        ticket, (future, _) = next(iter(worker.pending.items()))
        abandoned.cancel()
        with pytest.raises(asyncio.CancelledError):
            await abandoned
        assert ticket in worker.pending
        assert future.cancelled() == direct

        active = asyncio.create_task(pool.apply(_FLOW_ID, _ACTOR_ID, _REQUEST))
        await asyncio.sleep(0)
        await receive_reply(worker, *worker.pending)
        assert await active == {"status": "applied"}
        assert not worker.pending
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_worker_exit_clears_cancelled_and_active_futures(monkeypatch):
    monkeypatch.setenv("LANGFLOW_OPS_BENCH_DIRECT_WORKER_AWAIT", "1")
    monkeypatch.setattr(config, "bench_enabled", lambda: True)
    monkeypatch.setattr(bench, "event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(batch_pool.CACHE, "evict", lambda _flow_id: None)
    reader = asyncio.StreamReader()
    reader.feed_data(encode_frame({"type": "ready"}))

    async def drain():
        return

    async def spawn(*_args, **_kwargs):
        return SimpleNamespace(
            stdin=SimpleNamespace(write=lambda _frame: None, drain=drain),
            stdout=reader,
            pid=1,
            returncode=0,
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    pool = batch_pool.BatchPool(("test-worker",), {}, slots=1, queue_max=10)
    worker = pool.workers[0]
    try:
        await asyncio.wait_for(pool.wait_ready(), timeout=1)
        abandoned = asyncio.create_task(pool.apply(_FLOW_ID, _ACTOR_ID, _REQUEST))
        active = asyncio.create_task(pool.apply(_FLOW_ID, _ACTOR_ID, _REQUEST))
        await asyncio.sleep(0)
        assert len(worker.pending) == 2
        abandoned.cancel()
        with pytest.raises(asyncio.CancelledError):
            await abandoned

        reader.feed_eof()
        with pytest.raises(batch_pool.WorkerUnavailableError):
            await asyncio.wait_for(active, timeout=1)
        assert not worker.pending
    finally:
        await pool.close()


@pytest.mark.asyncio
@pytest.mark.usefixtures("isolated_worker")
async def test_request_reports_pipe_and_resume_timestamps(monkeypatch):
    measured: dict[str, int | float] = {}
    monkeypatch.setattr(bench, "record", lambda: measured)
    monkeypatch.setattr(bench, "put", lambda key, value: measured.update({key: value}))
    monkeypatch.setattr(bench, "add", lambda key, value: measured.update({key: value}))
    pool = batch_pool.BatchPool(("test-worker",), {}, slots=1, queue_max=10)
    worker = pool.workers[0]
    worker.ready = True
    written = asyncio.Event()

    async def drain():
        written.set()

    sender = asyncio.create_task(worker._send(SimpleNamespace(write=lambda _frame: None, drain=drain)))
    try:
        request = asyncio.create_task(pool.apply(_FLOW_ID, _ACTOR_ID, _REQUEST))
        await asyncio.wait_for(written.wait(), timeout=1)
        await receive_reply(worker, *worker.pending)
        assert await request == {"status": "applied"}
        events = [
            measured[name]
            for name in (
                "editor_ipc_submit_ns",
                "editor_ipc_enqueue_ns",
                "editor_ipc_write_ns",
                "editor_ipc_decode_start_ns",
                "editor_ipc_decoded_ns",
                "editor_ipc_set_result_ns",
                "editor_ipc_resume_ns",
            )
        ]
        assert events == sorted(events)
        for metric, start, stop in batch_pool._IPC_DURATIONS:
            if start in measured and stop in measured:
                assert measured[metric] == (measured[stop] - measured[start]) / 1_000_000
    finally:
        sender.cancel()
        await asyncio.gather(sender, return_exceptions=True)
        await pool.close()


def flow_reply(flow_id, *tickets):
    return encode_frame(
        {
            "type": "group",
            "flow_id": str(flow_id),
            "size": len(tickets),
            "results": [
                {"id": ticket, "wait_ms": 1, "status": 200, "body": {"status": "applied"}} for ticket in tickets
            ],
        }
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("isolated_worker")
async def test_new_flow_takes_least_recently_used_worker_with_pending_writes():
    first, second, third = UUID(int=11), UUID(int=12), UUID(int=13)
    pool = batch_pool.BatchPool(("test-worker",), {}, slots=2, queue_max=10)
    for worker in pool.workers:
        worker.ready = True
    try:
        writes = [asyncio.create_task(pool.apply(flow, _ACTOR_ID, _REQUEST)) for flow in (first, second)]
        await asyncio.sleep(0)
        assert all(worker.pending for worker in pool.workers)

        # Both workers are busy. The new flow takes the least recently used one
        # instead of being refused.
        writes.append(asyncio.create_task(pool.apply(third, _ACTOR_ID, _REQUEST)))
        await asyncio.sleep(0)
        lru = pool.workers[0]
        assert lru.flow_id == third
        assert set(lru.pending_flows.values()) == {first, third}
        old_ticket, new_ticket = lru.pending

        # The worker answers the earlier flow first, then the new one.
        reader = asyncio.StreamReader()
        reader.feed_data(flow_reply(first, old_ticket) + flow_reply(third, new_ticket))
        reader.feed_eof()
        with pytest.raises(batch_pool.WorkerUnavailableError, match="closed its output pipe"):
            await lru._receive(reader, pid=1)
        assert await writes[0] == {"status": "applied"}
        assert await writes[2] == {"status": "applied"}
        assert not lru.pending
        assert not lru.pending_flows
        assert not writes[1].done()
    finally:
        await pool.close()


@pytest.mark.asyncio
@pytest.mark.usefixtures("isolated_worker")
async def test_reply_for_a_flow_the_request_did_not_use_is_rejected():
    pool = batch_pool.BatchPool(("test-worker",), {}, slots=1, queue_max=10)
    worker = pool.workers[0]
    worker.ready = True
    try:
        write = asyncio.create_task(pool.apply(_FLOW_ID, _ACTOR_ID, _REQUEST))
        await asyncio.sleep(0)
        (ticket,) = worker.pending
        reader = asyncio.StreamReader()
        reader.feed_data(flow_reply(UUID(int=99), ticket))
        reader.feed_eof()
        with pytest.raises(batch_pool.WorkerUnavailableError, match="Unexpected flow write worker response"):
            await worker._receive(reader, pid=1)
        write.cancel()
    finally:
        await pool.close()
