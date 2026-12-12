"""Snapshot identity, caller authorization, and lifetime of shared v2 join bodies."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langflow.api.v2 import flows
from langflow.services.flow_multiplayer import join_responses, oplog


async def test_join_shares_body_by_visibility_and_current_snapshot(monkeypatch):
    flow_id, owner, guest, token = (uuid4() for _ in range(4))
    flow = SimpleNamespace(id=flow_id, user_id=owner, current_revision=1, version_token=token)
    authorized = []
    bodies = []

    @asynccontextmanager
    async def session_scope():
        yield object()

    async def header(_session, _flow_id, caller, _action):
        authorized.append(caller.id)
        return flow

    async def load(_session, _flow_id, *, as_bytes):
        assert as_bytes
        bodies.append((flow.current_revision, flow.version_token))
        return oplog.FlowData(
            b'{"secret":42}',
            flow.current_revision,
            flow.current_revision,
            history_paused=False,
            user_id=owner,
            version_token=flow.version_token,
        )

    monkeypatch.setattr(flows, "session_scope", session_scope)
    monkeypatch.setattr(join_responses, "session_scope", session_scope)
    monkeypatch.setattr(flows, "multiplayer_available", lambda _session: True)
    monkeypatch.setattr(flows.config, "read_coalescing_enabled", lambda: True)
    monkeypatch.setattr(flows, "load_flow_header", header)
    monkeypatch.setattr(flows, "_strip_secrets", lambda _text: '{"public":true}')
    monkeypatch.setattr(oplog, "read_flow_data", load)
    monkeypatch.setattr(join_responses, "RESPONSES", join_responses.JoinResponses())

    first, second = await asyncio.gather(
        flows.join_flow(flow_id, SimpleNamespace(id=owner)),
        flows.join_flow(flow_id, SimpleNamespace(id=owner)),
    )
    assert first.body is second.body
    assert first.body == b'{"revision":1,"data":{"secret":42}}'
    assert authorized == [owner, owner]
    assert bodies == [(1, token)]

    public = await flows.join_flow(flow_id, SimpleNamespace(id=guest))
    assert public.body == b'{"revision":1,"data":{"public":true}}'
    assert authorized[-1] == guest
    assert bodies == [(1, token), (1, token)]

    flow.current_revision = 2
    advanced = await flows.join_flow(flow_id, SimpleNamespace(id=owner))
    assert advanced.body == b'{"revision":2,"data":{"secret":42}}'
    flow.version_token = uuid4()
    await flows.join_flow(flow_id, SimpleNamespace(id=owner))
    assert bodies[-2:] == [(2, token), (2, flow.version_token)]


async def test_cancelled_join_waiter_does_not_cancel_shared_build(monkeypatch):
    responses = join_responses.JoinResponses()
    state = join_responses.JoinState(uuid4(), uuid4(), 0, uuid4(), None, redact=False)
    started = asyncio.Event()
    release = asyncio.Event()
    builds = 0

    async def build(*_args):
        nonlocal builds
        builds += 1
        started.set()
        await release.wait()
        return b"body"

    monkeypatch.setattr(join_responses, "_build", build)
    first = asyncio.create_task(responses.get(state, str))
    await started.wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    release.set()
    assert await responses.get(state, str) == b"body"
    assert builds == 1


async def test_warm_join_checks_database_version_after_serializing(monkeypatch):
    state = join_responses.JoinState(uuid4(), uuid4(), 0, uuid4(), 5, redact=False)
    persisted = state.persisted

    class Session:
        async def exec(self, _statement):
            return SimpleNamespace(first=lambda: persisted)

    @asynccontextmanager
    async def session_scope():
        yield Session()

    class Lease:
        async def __aenter__(self):
            return SimpleNamespace(revision=5, text='{"nodes":[]}')

        async def __aexit__(self, *_args):
            return None

    async def serialized():
        return Lease()

    async def at_head(_session, flow_id, head):
        assert (flow_id, head) == (state.flow_id, 5)
        return SimpleNamespace(serialized=serialized)

    monkeypatch.setattr(join_responses, "session_scope", session_scope)
    monkeypatch.setattr(join_responses, "entry_at_head", at_head)
    assert await join_responses._build(state, str) == b'{"revision":5,"data":{"nodes":[]}}'
    persisted = (state.owner, state.checkpoint, uuid4())
    assert await join_responses._build(state, str) is None


async def test_join_expires_cached_body_and_does_not_cache_failure(monkeypatch):
    responses = join_responses.JoinResponses()
    state = join_responses.JoinState(uuid4(), None, 0, None, None, redact=True)
    attempts = 0

    async def build(*_args):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            message = "snapshot read failed"
            raise RuntimeError(message)
        return b"body"

    monkeypatch.setattr(join_responses, "_build", build)
    monkeypatch.setattr(join_responses, "_TTL", 0.01)
    with pytest.raises(RuntimeError, match="snapshot read failed"):
        await responses.get(state, str)
    assert await responses.get(state, str) == b"body"
    assert await responses.get(state, str) == b"body"
    assert attempts == 2
    await asyncio.sleep(0.03)
    assert not responses._responses
    assert await responses.get(state, str) == b"body"
    assert attempts == 3
