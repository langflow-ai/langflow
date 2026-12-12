"""Coalesce revision reads: one shared view per flow of its newest log rows on this Editor.

The view is a run of consecutive rows. Polls for a flow take the flow's lock one at a time;
a poll waiting for the lock answers from the view the read before it left. The view counts
as current for ``_WINDOW_SECONDS`` after the read that last extended it at the top. Within
that window a poll does no query for newer rows; after it, the poll holding the lock reads
only the rows past the newest row held. A poll older than the view reads only the missing
rows below it, and the view keeps them.

So each Editor runs at most one revisions query per flow at a time and reads each row once.
The cost is the same window as coalesced payload reads: a poll can miss revisions up to
``_WINDOW_SECONDS`` old, and receives them on its next poll.
"""

from __future__ import annotations

import asyncio
import bisect
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING

import orjson

from langflow.services.flow_multiplayer import bench, oplog

if TYPE_CHECKING:
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession

_WINDOW_SECONDS = 2.0
_MAX_FLOWS = 16
_MAX_ROWS_PER_FLOW = 4096
_MAX_BYTES_PER_FLOW = 16 * 1024 * 1024
# Rows read longer ago than this are released, so an idle flow keeps no memory.
_IDLE_SECONDS = 30.0
_MISS = object()


@dataclass(frozen=True)
class _EncodedRow:
    start: int
    end: int
    parts: tuple[bytes, ...]
    size: int
    read_at: float


def _encode(row: oplog.LogRow) -> tuple[bytes, ...]:
    revisions = oplog.revisions_of([row], row.start - 1)
    return tuple(b'{"revision":%d,"operations":[%s]}' % (revision, orjson.dumps(op)) for revision, op in revisions)


def _gap(head: int) -> bytes:
    return b'{"latest_revision":%d,"retention_gap":true,"revisions":[]}' % head


def _answer(head: int, chunks: list[bytes]) -> bytes:
    bench.put("revisions_n", len(chunks))
    return b'{"latest_revision":%d,"retention_gap":false,"revisions":[%s]}' % (head, b",".join(chunks))


class _FlowLog:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        # Consecutive rows: each starts one past the end of the row before it.
        self.rows: list[_EncodedRow] = []
        self.size = 0
        # When the newest finished read began: the rows held are current as of then.
        self.read_started = float("-inf")
        # With no rows held: the revision the newest read found no rows after.
        self.empty_after: int | None = None

    def clear(self) -> None:
        self.rows.clear()
        self.size = 0
        self.empty_after = None

    def _drop_front(self, count: int) -> None:
        self.size -= sum(row.size for row in self.rows[:count])
        del self.rows[:count]

    def prune(self, now: float) -> None:
        stale = 0
        while stale < len(self.rows) and self.rows[stale].read_at + _IDLE_SECONDS <= now:
            stale += 1
        self._drop_front(stale)

    def _append(self, row: _EncodedRow) -> None:
        excess = 0
        size = self.size + row.size
        while excess < len(self.rows) and (len(self.rows) - excess >= _MAX_ROWS_PER_FLOW or size > _MAX_BYTES_PER_FLOW):
            size -= self.rows[excess].size
            excess += 1
        self._drop_front(excess)
        self.rows.append(row)
        self.size += row.size

    def current(self, now: float) -> bool:
        return now < self.read_started + _WINDOW_SECONDS

    def _store(self, rows: list[oplog.LogRow], now: float) -> list[_EncodedRow] | None:
        """Encode consecutive rows; None when they skip a revision."""
        encoded = []
        with bench.timed("encode_part"):
            for row in rows:
                if encoded and row.start != encoded[-1].end + 1:
                    return None
                try:
                    parts = _encode(row)
                except oplog.LogGapError:
                    return None
                encoded.append(_EncodedRow(row.start, row.end, parts, sum(map(len, parts)), now))
        return encoded

    async def read_newer(self, session: AsyncSession, flow_id: UUID, after: int) -> None:
        """Extend the view with the rows past its newest row (past ``after`` when it holds none)."""
        started = time.monotonic()
        tip = self.rows[-1].end if self.rows else None
        since = after if tip is None else tip
        rows = await _read(session, flow_id, since)
        if rows and tip is not None and rows[0].start != tip + 1:
            # The log no longer continues the view (its history was reset): start again.
            self.clear()
            since = after
            rows = await _read(session, flow_id, since)
        encoded = self._store(rows, time.monotonic())
        if encoded is None:
            self.clear()
        else:
            for row in encoded:
                self._append(row)
        self.empty_after = since if not self.rows and not rows else None
        self.read_started = started

    async def read_older(self, session: AsyncSession, flow_id: UUID, after: int) -> bytes | None | object:
        """Read only the rows between ``after`` and the view, and keep them in the view.

        Returns the gap response when the log no longer has them, _MISS when they do not join
        the view, or None when they are now in the view.
        """
        low = self.rows[0].start
        head = self.rows[-1].end
        rows = await _read(session, flow_id, after, through=low - 1)
        if not rows or rows[0].start > after + 1:
            return _gap(head)
        encoded = self._store(rows, time.monotonic())
        if encoded is None or encoded[-1].end != low - 1:
            return _MISS
        size = sum(row.size for row in encoded)
        if len(self.rows) + len(encoded) > _MAX_ROWS_PER_FLOW or self.size + size > _MAX_BYTES_PER_FLOW:
            # Too far behind to keep: answer this poll without growing the view.
            chunks = list(encoded[0].parts[after + 1 - encoded[0].start :])
            for row in encoded[1:] + self.rows:
                chunks.extend(row.parts)
            return _answer(head, chunks)
        self.rows[:0] = encoded
        self.size += size
        return None

    def answer(self, after: int) -> bytes | None | object:
        """The poll's response from the view; None when the log has no rows after ``after``; or _MISS."""
        if not self.rows:
            return None if self.empty_after is not None and after >= self.empty_after else _MISS
        head = self.rows[-1].end
        if after >= head:
            return _answer(head, [])
        if after + 1 < self.rows[0].start:
            return _MISS
        first = bisect.bisect_right(self.rows, after, key=lambda row: row.end)
        chunks = list(self.rows[first].parts[after + 1 - self.rows[first].start :])
        for row in self.rows[first + 1 :]:
            chunks.extend(row.parts)
        return _answer(head, chunks)


async def _read(session: AsyncSession, flow_id: UUID, after: int, through: int | None = None) -> list[oplog.LogRow]:
    with bench.timed("rows_db"):
        rows = await oplog.rows_after(session, flow_id, after, through)
    bench.add("poll_reads", 1)
    bench.add("poll_rows_read", len(rows))
    bench.add("poll_body_bytes", sum(len(row.ops) for row in rows))
    return rows


_flows: OrderedDict[UUID, _FlowLog] = OrderedDict()


def _flow_log(flow_id: UUID) -> _FlowLog:
    flow = _flows.get(flow_id)
    if flow is None:
        if len(_flows) >= _MAX_FLOWS:
            # The evicted flow's lock holder, if any, finishes on its own object.
            _flows.popitem(last=False)
        flow = _flows[flow_id] = _FlowLog()
    else:
        _flows.move_to_end(flow_id)
    return flow


async def _direct(session: AsyncSession, flow_id: UUID, after: int) -> bytes | None:
    """Read and encode the rows after ``after`` for this poll only."""
    rows = await _read(session, flow_id, after)
    if not rows:
        return None
    head = rows[-1].end
    try:
        if rows[0].start > after + 1:
            raise oplog.LogGapError(after + 1)
        revisions = oplog.revisions_of(rows, after)
    except oplog.LogGapError:
        return _gap(head)
    with bench.timed("encode_part"):
        chunks = [b'{"revision":%d,"operations":[%s]}' % (revision, orjson.dumps(op)) for revision, op in revisions]
    return _answer(head, chunks)


async def body(session: AsyncSession, flow_id: UUID, after: int) -> bytes | None:
    """The poll's response body, or None when the log has no rows after ``after``."""
    flow = _flow_log(flow_id)
    with bench.timed("poll_lock_wait"):
        await flow.lock.acquire()
    try:
        now = time.monotonic()
        flow.prune(now)
        if not flow.current(now):
            await flow.read_newer(session, flow_id, after)
        if flow.rows and after + 1 < flow.rows[0].start:
            response = await flow.read_older(session, flow_id, after)
            if response is None:
                response = flow.answer(after)
        else:
            response = flow.answer(after)
    finally:
        flow.lock.release()
    if response is not _MISS:
        return response
    bench.put("poll_direct", 1)
    return await _direct(session, flow_id, after)
