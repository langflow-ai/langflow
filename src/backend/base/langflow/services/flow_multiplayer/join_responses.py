"""Share a v2 join's snapshot read and response bytes for the same flow state."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlmodel import select

from langflow.services.database.models.flow.model import Flow
from langflow.services.deps import session_scope
from langflow.services.flow_multiplayer import bench, config, oplog, reads
from langflow.services.flow_multiplayer.cache import CACHE, EntryGoneError, entry_at_head

if TYPE_CHECKING:
    from collections.abc import Callable
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession

_TTL = 2.0
_MAX_RESPONSES = 64
_MAX_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class JoinState:
    flow_id: UUID
    owner: UUID | None
    checkpoint: int
    version_token: UUID | None
    head: int | None
    redact: bool

    @property
    def persisted(self) -> tuple[UUID | None, int, UUID | None]:
        return self.owner, self.checkpoint, self.version_token


async def identify(session: AsyncSession, flow: Flow, caller: UUID) -> JoinState:
    """Use the caller's freshly authorized metadata and, for a warm graph, the log head."""
    head = None
    if config.uses_cache() and CACHE.get(flow.id) is not None:
        with bench.timed("head"):
            current_head = await oplog.read_head(session, flow.id)
        if current_head > flow.current_revision:
            head = current_head
    return JoinState(flow.id, flow.user_id, flow.current_revision, flow.version_token, head, flow.user_id != caller)


async def _build(state: JoinState, redact: Callable[[str | bytes], str]) -> bytes | None:
    # The task owns its session. A cancelled HTTP caller must not close it.
    async with session_scope() as session:
        if state.head is None:
            data = await oplog.read_flow_data(session, state.flow_id, as_bytes=True)
            if data is None or (data.user_id, data.current_revision, data.version_token) != state.persisted:
                return None
            revision, text = data.current_revision, data.data or reads.EMPTY_GRAPH
        else:
            entry = await entry_at_head(session, state.flow_id, state.head)
            if entry is None:
                return None
            try:
                async with await entry.serialized() as serialized:
                    revision, text = serialized.revision, serialized.text
            except EntryGoneError:
                return None
            # A replacement or checkpoint can commit while catch-up takes place.
            statement = select(Flow.user_id, Flow.current_revision, Flow.version_token).where(Flow.id == state.flow_id)
            persisted = (await session.exec(statement)).first()
            if revision < state.head or persisted != state.persisted:
                return None
    if state.redact:
        text = redact(text)
    body = text if isinstance(text, bytes) else text.encode()
    return b'{"revision":%d,"data":%s}' % (revision, body)


@dataclass(slots=True)
class _Response:
    body: bytes
    expires: float
    timer: asyncio.TimerHandle


class JoinResponses:
    def __init__(self) -> None:
        self._pending: dict[JoinState, asyncio.Task[bytes | None]] = {}
        self._responses: OrderedDict[JoinState, _Response] = OrderedDict()
        self._bytes = 0

    def _evict(self, state: JoinState) -> None:
        entry = self._responses.pop(state, None)
        if entry is not None:
            self._bytes -= len(entry.body)
            entry.timer.cancel()

    def _complete(self, state: JoinState, task: asyncio.Task[bytes | None]) -> None:
        del self._pending[state]
        if task.cancelled() or task.exception() is not None:
            return
        body = task.result()
        if body is None or len(body) > _MAX_BYTES:
            return
        while self._bytes + len(body) > _MAX_BYTES or len(self._responses) >= _MAX_RESPONSES:
            self._evict(next(iter(self._responses)))
        loop = asyncio.get_running_loop()
        timer = loop.call_later(_TTL, self._evict, state)
        self._responses[state] = _Response(body, loop.time() + _TTL, timer)
        self._bytes += len(body)

    async def get(self, state: JoinState, redact: Callable[[str | bytes], str]) -> bytes | None:
        entry = self._responses.get(state)
        if entry is not None:
            if entry.expires > asyncio.get_running_loop().time():
                self._responses.move_to_end(state)
                bench.put("join_response_cache", "hit")
                return entry.body
            self._evict(state)
        task = self._pending.get(state)
        if task is not None:
            bench.put("join_response_cache", "shared")
        else:
            if len(self._pending) >= _MAX_RESPONSES:
                bench.put("join_response_cache", "bypass")
                return await _build(state, redact)
            bench.put("join_response_cache", "miss")
            task = bench.spawn(_build(state, redact))
            self._pending[state] = task
            task.add_done_callback(lambda done: self._complete(state, done))
        return await asyncio.shield(task)


RESPONSES = JoinResponses()
