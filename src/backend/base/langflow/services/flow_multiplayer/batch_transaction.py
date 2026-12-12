"""WAL group transactions on a worker's single database connection.

The worker is the only consumer of its graph. It keeps each staged batch in
memory immediately so the next batch sees its changes. If the transaction
fails, the worker discards the graph and the caller restarts the process.
"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from langflow.services.flow_multiplayer import bench, config, oplog
from langflow.services.flow_multiplayer.cache import CACHE, FlowEntry, catch_up, text_hash

if TYPE_CHECKING:
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.services.flow_multiplayer.write_request import OpsRequest


@dataclass(frozen=True, slots=True)
class BatchRefusal:
    status: int
    detail: str | dict[str, Any]


BatchResult = dict[str, Any] | BatchRefusal

_MISSING = BatchRefusal(404, {"code": "FLOW_NOT_FOUND", "message": "Flow not found"})
_LOCKED = BatchRefusal(423, "Flow is locked. Unlock it before making changes.")
_UNOWNED = BatchRefusal(403, "You don't have permission to edit this flow.")
_EMPTY_GRAPH = b'{"nodes":[],"edges":[]}'
_checkpoint_revisions: dict[UUID, int] = {}
# When the newest checkpoint this worker knows of was written (time.monotonic()).
_checkpoint_times: dict[UUID, float] = {}


def reset_worker_flow() -> None:
    """Release the graph and checkpoint state when the slot changes flows."""
    CACHE.clear()
    _checkpoint_revisions.clear()
    _checkpoint_times.clear()


def _answer(status: str, start: int, end: int) -> dict[str, Any]:
    return {"status": status, "revision": end, "start_revision": start, "end_revision": end}


def _conflict(code: str, message: str, head: int) -> BatchRefusal:
    return BatchRefusal(409, {"code": code, "message": message, "latest_revision": head})


def _reused(head: int) -> BatchRefusal:
    return _conflict("REQUEST_ID_REUSED", "This request_id was already used for another batch.", head)


def _invalid(error: Exception, head: int) -> BatchRefusal:
    detail = dict(getattr(error, "details", None) or {})
    detail.setdefault("code", getattr(error, "code", "FLOW_OPERATION_ERROR"))
    detail.setdefault("message", str(error))
    detail.setdefault("violations", [])
    detail["latest_revision"] = head
    return BatchRefusal(422, detail)


@dataclass(slots=True)
class _Anchor:
    graph: bytes
    user_id: UUID | None
    revision: int
    move_flow: bool

    async def save(self, session: AsyncSession, flow_id: UUID) -> None:
        await oplog.start_history(
            session,
            flow_id,
            self.user_id,
            self.graph.decode(),
            revision=self.revision,
            graph_hash=text_hash(self.graph),
            move_flow=self.move_flow,
        )


async def _load_graph(
    session: AsyncSession, flow_id: UUID, read: oplog.GroupHeadRead, head: int
) -> tuple[FlowEntry | None, _Anchor | None]:
    if read.paused or (head == 0 and not read.has_anchor):
        data = await oplog.read_flow_data(session, flow_id, as_bytes=True)
        if data is None:
            return None, None
        graph = data.data if isinstance(data.data, bytes) and data.data else _EMPTY_GRAPH
        revision = max(head, read.latest) + 1 if read.paused else 0
        anchor = _Anchor(graph, data.user_id, revision, read.paused)
        state = config.engine().GraphState(graph)
        return FlowEntry(flow_id, state, revision), anchor

    # A previous checkpoint or compaction can leave the worker's graph behind the retained log.
    for _ in range(2):
        entry = await CACHE.load(session, flow_id)
        if entry is None:
            return None, None
        if entry.revision <= head:
            try:
                await catch_up(session, entry, head)
            except oplog.LogGapError:
                pass
            else:
                return entry, None
        CACHE.evict(flow_id, entry)
    msg = f"Could not load flow {flow_id} at revision {head}"
    raise RuntimeError(msg)


async def _commit_group(
    session: AsyncSession,
    flow_id: UUID,
    requests: list[tuple[UUID, OpsRequest]],
    *,
    read: oplog.GroupHeadRead,
    row_ops_limit: int,
    row_bytes_limit: int,
) -> list[BatchResult]:
    head = read.head if read.paused else max(read.head, read.latest)
    entry = None
    anchor = None
    accepted = False
    batches: list[oplog.BatchRows] = []
    seen: dict[str, tuple[str, BatchResult]] = {}
    results: list[BatchResult] = []
    engine = config.engine()

    for actor_id, request in requests:
        body_hash = oplog.body_hash(request.operations_json)
        previous = seen.get(request.request_id)
        if previous is not None:
            results.append(previous[1] if body_hash == previous[0] else _reused(head))
            continue

        match = oplog.find_retry(read.retry_rows, request.request_id)
        if match is not None:
            result = (
                _answer("already_applied", match.start_revision, match.end_revision)
                if match.body_sha256 == body_hash
                else _reused(head)
            )
            # Remember the stored hash so a batch with the original body can still retry.
            if match.body_sha256 == body_hash:
                seen[request.request_id] = (body_hash, result)
        elif request.base_revision is not None and request.base_revision > head:
            result = _conflict("BASE_REVISION_AHEAD", "base_revision is newer than the flow's latest revision.", head)
            seen[request.request_id] = (body_hash, result)
        else:
            if entry is None:
                entry, anchor = await _load_graph(session, flow_id, read, head)
                if entry is None:
                    await session.rollback()
                    return [_MISSING] * len(requests)
            try:
                forward = entry.state.stage_json(request.operations_json)
            except engine.EngineError as error:
                result = _invalid(error, entry.revision)
            else:
                start = entry.revision + 1
                rows = oplog.pack_rows(
                    forward, first_revision=start, ops_limit=row_ops_limit, bytes_limit=row_bytes_limit
                )
                if rows:
                    batches.append(oplog.BatchRows(rows, request.request_id, actor_id, body_hash))
                end = rows[-1][1] if rows else entry.revision
                entry.state.keep()
                entry.revision = head = end
                entry.invalidate_serialized()
                accepted = True
                result = _answer("applied", start, end)
            seen[request.request_id] = (body_hash, result)
        results.append(result)

    if accepted:
        if anchor is not None:
            await anchor.save(session, flow_id)
        if batches:
            await oplog.append_group_rows(session, flow_id, batches)
        await session.commit()
        if entry is not None and anchor is not None:
            CACHE.put(entry)
            _checkpoint_revisions[flow_id] = anchor.revision
            _checkpoint_times[flow_id] = time.monotonic()
    else:
        await session.rollback()

    return [{**result, "revision": head} if isinstance(result, dict) else result for result in results]


async def apply_group(
    session: AsyncSession,
    flow_id: UUID,
    requests: list[tuple[UUID, OpsRequest]],
    *,
    row_ops_limit: int = 100,
    row_bytes_limit: int = 204800,
) -> list[BatchResult]:
    """Apply batches in order and return one result per request after the transaction ends."""
    try:
        await oplog.lock_flow(session, flow_id)
        keys = list(dict.fromkeys(request.request_id for _, request in requests))
        read = await oplog.read_group_head_and_retries(session, flow_id, keys)
        refusal = _MISSING if read is None else _LOCKED if read.locked else _UNOWNED if read.user_id is None else None
        if read is None or refusal is not None:
            CACHE.evict(flow_id)
            await session.rollback()
            return [refusal or _MISSING] * len(requests)
        return await _commit_group(
            session, flow_id, requests, read=read, row_ops_limit=row_ops_limit, row_bytes_limit=row_bytes_limit
        )
    except BaseException:
        CACHE.evict(flow_id)
        await session.rollback()
        raise


async def checkpoint_group(
    session: AsyncSession,
    flow_id: UUID,
    results: list[BatchResult],
    *,
    cadence: int = 100,
    min_interval: float = 0.0,
    retention_window: int = 5000,
    compaction_step: int | None = None,
) -> None:
    """Checkpoint a committed group on the same connection, after it has answered.

    Due when ``cadence`` revisions and ``min_interval`` seconds have both passed since the
    newest checkpoint (``config.checkpoint_due``). The worker's own record of that checkpoint
    skips most groups without a query; the database's record decides.
    """
    entry = CACHE.get(flow_id)
    if entry is None or not any(
        isinstance(result, dict)
        and result["status"] == "applied"
        and result["start_revision"] <= result["end_revision"]
        for result in results
    ):
        return
    revision = entry.revision
    now = time.monotonic()
    known_at = _checkpoint_times.get(flow_id)
    if not config.checkpoint_due(
        revision - _checkpoint_revisions.get(flow_id, -cadence),
        None if known_at is None else now - known_at,
        cadence=cadence,
        min_interval=min_interval,
    ):
        return
    started = time.perf_counter()
    try:
        if not await oplog.claim_checkpoint(session, flow_id):
            # The holder is checkpointing this flow now.
            _checkpoint_revisions[flow_id] = revision
            _checkpoint_times[flow_id] = now
            return
        state = await oplog.checkpoint_state(session, flow_id)
        if state is None:
            return
        latest = state.newest or 0
        _checkpoint_revisions[flow_id] = latest
        if state.age_seconds is not None:
            _checkpoint_times[flow_id] = now - state.age_seconds
        if not config.checkpoint_due(revision - latest, state.age_seconds, cadence=cadence, min_interval=min_interval):
            return
        graph = entry.state.to_json()
        moved = await oplog.checkpoint_flow(session, flow_id, graph, revision=revision)
        inserted = await oplog.insert_checkpoint_row(
            session, flow_id, graph, revision=revision, graph_hash=text_hash(graph)
        )
        await session.commit()
        _checkpoint_revisions[flow_id] = revision
        _checkpoint_times[flow_id] = time.monotonic()
    finally:
        if session.in_transaction():
            await session.rollback()
    bench.event(
        "checkpoint",
        flow=str(flow_id),
        revision=revision,
        dur=(time.perf_counter() - started) * 1000,
        revisions_since=revision - latest,
        previous_age_s=state.age_seconds,
        flow_moved=moved,
        row_inserted=inserted,
        bytes=len(graph),
    )
    await _compact(session, flow_id, retention_window, compaction_step or cadence * 10)


async def _compact(session: AsyncSession, flow_id: UUID, window: int, step: int) -> None:
    from langflow.services.flow_multiplayer import compaction

    @asynccontextmanager
    async def worker_session():
        try:
            yield session
        finally:
            if session.in_transaction():
                await session.rollback()

    async with worker_session():
        first, last = await oplog.retained_range(session, flow_id)
    if last is not None and compaction.due(first, last, window=window, step=step):
        await compaction.compact(flow_id, last=last, window=window, open_session=worker_session)
