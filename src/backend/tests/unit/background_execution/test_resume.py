"""Resume-by-re-enqueue (LE-1446) against a real JobService + facade.

Slice 1 — the service-layer ``resume_job``: validate SUSPENDED, atomic single-flight
flip, write a RESUME signal carrying the human decision, re-enqueue. Staleness and
non-SUSPENDED resumes are rejected before any signal/re-enqueue.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langflow.services.background_execution.live_bus import InMemoryLiveBus
from langflow.services.background_execution.runner import HUMAN_INPUT_REQUIRED_EVENT, JobRunner
from langflow.services.database.models.jobs.model import JobStatus, SignalType
from lfx.workflow.adapters import StreamAdapterContext, get_stream_adapter


def _frame(event_type: str, data: dict) -> tuple[bytes, str]:
    return (json.dumps({"event": event_type, "data": data}).encode(), event_type)


def _pause_source(payload: dict):
    async def _source(**_kwargs):
        yield _frame("add_message", {"text": "working…"})
        yield (json.dumps(payload).encode(), HUMAN_INPUT_REQUIRED_EVENT)

    return _source


def _noop_factory(**_kwargs):
    async def _source(**_kw):
        yield _frame("end", {})

    return _source


class _StubUser:
    def __init__(self, user_id):
        self.id = user_id


class _RecordingBackend:
    """Scaled-shaped backend double: records dispatches, never runs anything."""

    external_workers = True

    def __init__(self) -> None:
        self.enqueued: list[str] = []

    async def start(self) -> None:
        """Nothing to start: no workers behind the double."""

    async def teardown(self) -> None:
        """Nothing to close."""

    async def enqueue(self, job_id: str) -> None:
        self.enqueued.append(job_id)

    async def dispatch(self, job_id, *, flow_id, request, user) -> None:  # noqa: ARG002
        await self.enqueue(str(job_id))


def _runner(job_service, job_id, source):
    adapter = get_stream_adapter("langflow", StreamAdapterContext(run_id=str(job_id), thread_id="t"))
    return JobRunner(job_service=job_service, live_bus=InMemoryLiveBus(), adapter=adapter, frame_source=source)


async def _suspend_a_job(job_service, *, request_id="req-1", owner=None):
    user_id, flow_id, job_id = uuid4(), uuid4(), uuid4()
    await job_service.create_job(job_id=job_id, flow_id=flow_id, user_id=user_id)
    if owner is not None:
        assert await job_service.heartbeat(job_id, owner)
    await job_service.update_job_metadata(job_id, {"request": {"flow_id": str(flow_id), "stream_protocol": "langflow"}})
    payload = {"reason": "human_input_required", "request_id": request_id, "options": ["approve", "reject"]}
    await _runner(job_service, job_id, _pause_source(payload)).run(job_id=job_id, source_kwargs={})
    return user_id, job_id


def _resume_facade(job_service, *, scaled):
    """Inspect the committed hand-off before a runner can consume its decision."""
    from langflow.services.background_execution.db_backend import DBBackgroundQueue
    from langflow.services.background_execution.service import BackgroundExecutionService
    from langflow.services.deps import get_settings_service

    return BackgroundExecutionService(
        settings_service=get_settings_service(),
        frame_source_factory=_noop_factory,
        backend=DBBackgroundQueue(job_service=job_service, owner="api:test") if scaled else None,
    )


@pytest.mark.real_services
@pytest.mark.no_blockbuster
async def test_pending_request_unwraps_agui_custom_event_envelope(real_services_job_service) -> None:
    """get_pending unwraps the AG-UI CustomEvent wire frame to the raw request (top-level fields)."""
    job_service = real_services_job_service
    user_id, flow_id, job_id = uuid4(), uuid4(), uuid4()
    await job_service.create_job(job_id=job_id, flow_id=flow_id, user_id=user_id)
    raw = {
        "request_id": "node:run",
        "kind": "node_input",
        "timeout_seconds": 60,
        "fallback_action": "fallback",
        "paused_at": "2026-06-22T00:00:00+00:00",
        "allowed_decisions": ["approve", "reject", "fallback"],
    }
    envelope = {"type": "CUSTOM", "name": "langflow.human_input_required", "value": raw}
    await _runner(job_service, job_id, _pause_source(envelope)).run(job_id=job_id, source_kwargs={})

    pending = await job_service.get_pending_human_request(job_id)
    assert pending["request_id"] == "node:run"
    assert pending["timeout_seconds"] == 60
    assert pending["fallback_action"] == "fallback"


@pytest.mark.real_services
@pytest.mark.no_blockbuster
async def test_resume_job_writes_resume_signal_with_decision(real_services_job_service) -> None:
    job_service = real_services_job_service
    user_id, job_id = await _suspend_a_job(job_service, request_id="req-a")

    svc = _resume_facade(job_service, scaled=False)
    try:
        decision = {"choice": "approve", "note": "looks good"}
        accepted = await svc.resume_job(job_id, _StubUser(user_id), request_id="req-a", decision=decision)
        assert accepted is True
    finally:
        await svc.stop()

    signals = await job_service.unconsumed_signals(job_id)
    resume = [s for s in signals if s.signal_type == SignalType.RESUME]
    assert len(resume) == 1
    assert resume[0].data["decision"] == decision
    assert resume[0].data["request_id"] == "req-a"


@pytest.mark.real_services
@pytest.mark.no_blockbuster
async def test_resume_flips_out_of_suspended(real_services_job_service) -> None:
    job_service = real_services_job_service
    user_id, job_id = await _suspend_a_job(job_service, request_id="req-b")

    svc = await _facade_with(_noop_factory)
    try:
        await svc.resume_job(job_id, _StubUser(user_id), request_id="req-b", decision={"choice": "x"})
    finally:
        await svc.stop()

    job = await job_service.get_job_by_job_id(job_id)
    assert job.status != JobStatus.SUSPENDED


@pytest.mark.real_services
@pytest.mark.no_blockbuster
async def test_second_resume_for_same_request_is_rejected(real_services_job_service) -> None:
    job_service = real_services_job_service
    user_id, job_id = await _suspend_a_job(job_service, request_id="req-c")

    svc = _resume_facade(job_service, scaled=False)
    try:
        first = await svc.resume_job(job_id, _StubUser(user_id), request_id="req-c", decision={"choice": "a"})
        second = await svc.resume_job(job_id, _StubUser(user_id), request_id="req-c", decision={"choice": "b"})
        assert first is True
        assert second is False  # no longer SUSPENDED → rejected
    finally:
        await svc.stop()

    signals = await job_service.unconsumed_signals(job_id)
    assert [s.data for s in signals if s.signal_type == SignalType.RESUME] == [
        {"request_id": "req-c", "decision": {"choice": "a"}}
    ]


@pytest.mark.real_services
@pytest.mark.no_blockbuster
async def test_stale_request_id_is_rejected(real_services_job_service) -> None:
    job_service = real_services_job_service
    user_id, job_id = await _suspend_a_job(job_service, request_id="req-real")

    svc = await _facade_with(_noop_factory)
    try:
        accepted = await svc.resume_job(job_id, _StubUser(user_id), request_id="req-WRONG", decision={"choice": "a"})
        assert accepted is False
    finally:
        await svc.stop()

    signals = await job_service.unconsumed_signals(job_id)
    assert not [s for s in signals if s.signal_type == SignalType.RESUME]  # no signal written for a stale id
    job = await job_service.get_job_by_job_id(job_id)
    assert job.status == JobStatus.SUSPENDED  # untouched


@pytest.mark.real_services
@pytest.mark.no_blockbuster
@pytest.mark.parametrize("damage", ["wrong-key", "null-token"])
async def test_resume_checks_encrypted_overrides_before_claiming_or_writing_decision(
    real_services_job_service,
    damage,
) -> None:
    """Unavailable ciphertext leaves the paused run and its decision seam untouched."""
    from cryptography.fernet import Fernet
    from langflow.services.background_execution.service import (
        BackgroundExecutionService,
        RequestOverridesUnavailableError,
    )
    from langflow.services.deps import get_settings_service
    from pydantic import SecretStr

    job_service = real_services_job_service
    settings_service = get_settings_service()
    backend = _RecordingBackend()
    user_id, flow_id = uuid4(), uuid4()
    submitter = BackgroundExecutionService(
        settings_service=settings_service,
        frame_source_factory=_noop_factory,
        backend=backend,
    )
    job_id = await submitter.submit(
        flow_id=flow_id,
        request={
            "flow_id": str(flow_id),
            "mode": "background",
            "stream_protocol": "langflow",
            "input_value": "pause",
            "tweaks": {"Node-x": {"api_key": "resume-secret"}},  # pragma: allowlist secret
        },
        user=_StubUser(user_id),
    )
    await job_service.update_job_metadata(job_id, {"pending_request_id": "req-encrypted"})
    await job_service.update_job_status(job_id, JobStatus.SUSPENDED)

    resume_settings = settings_service
    if damage == "wrong-key":
        wrong_auth = settings_service.auth_settings.model_copy(
            update={"SECRET_KEY": SecretStr(Fernet.generate_key().decode())}
        )
        resume_settings = SimpleNamespace(settings=settings_service.settings, auth_settings=wrong_auth)
    else:
        job = await job_service.get_job_by_job_id(job_id)
        null_metadata = dict(job.job_metadata)
        null_metadata["request_overrides"] = None
        await job_service.update_job_metadata(job_id, null_metadata, replace=True)

    resume_service = BackgroundExecutionService(
        settings_service=resume_settings,
        frame_source_factory=_noop_factory,
    )
    with pytest.raises(RequestOverridesUnavailableError, match="Background request overrides are unavailable"):
        await resume_service.resume_job(
            job_id,
            _StubUser(user_id),
            request_id="req-encrypted",
            decision={  # pragma: allowlist secret
                "choice": "approve",
                "secret": "decision-must-not-be-written",  # pragma: allowlist secret
            },
        )

    job = await job_service.get_job_by_job_id(job_id)
    assert job.status == JobStatus.SUSPENDED
    assert (job.job_metadata or {}).get("pending_request_id") == "req-encrypted"
    assert await job_service.unconsumed_signals(job_id) == []
    assert "decision-must-not-be-written" not in json.dumps(job.job_metadata)


@pytest.mark.real_services
@pytest.mark.no_blockbuster
async def test_resume_rehydrates_original_encrypted_overrides(real_services_job_service) -> None:
    """A successful HITL resume receives the same overrides as the initial run."""
    from langflow.services.background_execution.service import BackgroundExecutionService
    from langflow.services.deps import get_settings_service

    job_service = real_services_job_service
    settings_service = get_settings_service()
    backend = _RecordingBackend()
    user_id, flow_id = uuid4(), uuid4()
    request = {
        "flow_id": str(flow_id),
        "mode": "background",
        "stream_protocol": "langflow",
        "input_value": "resume-with-overrides",
        "tweaks": {"Node-x": {"api_key": "resume-replay-secret"}},  # pragma: allowlist secret
    }
    submitter = BackgroundExecutionService(
        settings_service=settings_service,
        frame_source_factory=_noop_factory,
        backend=backend,
    )
    job_id = await submitter.submit(flow_id=flow_id, request=request, user=_StubUser(user_id))
    await job_service.update_job_metadata(job_id, {"pending_request_id": "req-replay"})
    await job_service.update_job_status(job_id, JobStatus.SUSPENDED)

    captured: list[dict] = []

    def _capture_factory(*, request, **_kwargs):
        captured.append(request)
        return _noop_factory()

    resume_service = BackgroundExecutionService(
        settings_service=settings_service,
        frame_source_factory=_capture_factory,
    )
    try:
        accepted = await resume_service.resume_job(
            job_id,
            _StubUser(user_id),
            request_id="req-replay",
            decision={"choice": "approve"},
        )
        assert accepted is True
        # The factory is called synchronously while building the re-enqueued
        # runner, before the executor starts consuming the resume checkpoint.
        assert captured == [request]
    finally:
        await resume_service.stop()


@pytest.mark.real_services
@pytest.mark.no_blockbuster
async def test_resume_accepts_legacy_empty_overrides(real_services_job_service) -> None:
    """A suspended pre-fix v2 row drops empty override defaults and resumes safely."""
    from langflow.services.background_execution.service import BackgroundExecutionService
    from langflow.services.deps import get_settings_service

    job_service = real_services_job_service
    user_id, flow_id, job_id = uuid4(), uuid4(), uuid4()
    safe_request = {
        "flow_id": str(flow_id),
        "mode": "background",
        "stream_protocol": "langflow",
        "input_value": "legacy-empty-resume",
    }
    await job_service.create_job(
        job_id=job_id,
        flow_id=flow_id,
        user_id=user_id,
        initial_metadata={
            "request": {**safe_request, "globals": {}, "tweaks": {}},
            "pending_request_id": "req-legacy-empty",
        },
    )
    await job_service.update_job_status(job_id, JobStatus.SUSPENDED)

    captured: list[dict] = []

    def _capture_factory(*, request, **_kwargs):
        captured.append(request)
        return _noop_factory()

    resume_service = BackgroundExecutionService(
        settings_service=get_settings_service(),
        frame_source_factory=_capture_factory,
    )
    try:
        accepted = await resume_service.resume_job(
            job_id,
            _StubUser(user_id),
            request_id="req-legacy-empty",
            decision={"choice": "approve"},
        )
        assert accepted is True
        assert captured == [safe_request]
    finally:
        await resume_service.stop()


# --------------------------------------------------------------------------- #
# Slice 3 — runner RESUME consume + checkpoint load + injected resume hook.
# --------------------------------------------------------------------------- #


def _durable_store(job_service):
    from langflow.services.checkpoint.store import JobScopedCheckpointStore

    return JobScopedCheckpointStore(job_service)


def _graph_checkpoint(job_id):
    from lfx.graph.checkpoint.schema import GraphCheckpoint

    return GraphCheckpoint(
        run_id=str(job_id),
        job_id=str(job_id),
        flow_id="flow-1",
        session_id="sess-1",
        flow_payload={"nodes": [], "edges": []},
        vertices_to_run={"a"},
    )


def _post_resume_source():
    async def _source(**_kwargs):
        yield _frame("add_message", {"text": "resumed"})
        yield _frame("end", {})

    return _source


def _resume_runner(job_service, job_id, *, resume_hook, store, source=None):
    adapter = get_stream_adapter("langflow", StreamAdapterContext(run_id=str(job_id), thread_id="t"))
    return JobRunner(
        job_service=job_service,
        live_bus=InMemoryLiveBus(),
        adapter=adapter,
        frame_source=source or _post_resume_source(),
        resume_hook=resume_hook,
        checkpoint_store=store,
    )


@pytest.mark.real_services
@pytest.mark.no_blockbuster
async def test_runner_consumes_resume_and_hands_checkpoint_and_decision_to_hook(real_services_job_service) -> None:
    from langflow.services.database.models.jobs.model import SignalType

    job_service = real_services_job_service
    job_id, flow_id = uuid4(), uuid4()
    await job_service.create_job(job_id=job_id, flow_id=flow_id, user_id=uuid4())
    store = _durable_store(job_service)
    await store.save(_graph_checkpoint(job_id))
    decision = {"choice": "approve"}
    await job_service.write_signal(job_id, SignalType.RESUME, {"decision": decision, "request_id": "req-h"})

    received: list[tuple] = []

    async def hook(checkpoint, decision_arg):
        received.append((checkpoint, decision_arg))

    await _resume_runner(job_service, job_id, resume_hook=hook, store=store).run(job_id=job_id, source_kwargs={})

    assert len(received) == 1
    checkpoint, decision_arg = received[0]
    assert checkpoint is not None
    assert str(checkpoint.job_id) == str(job_id)  # loaded by job_id (run_id carries it)
    assert decision_arg == decision


@pytest.mark.real_services
@pytest.mark.no_blockbuster
async def test_resume_signal_consumed_exactly_once(real_services_job_service) -> None:
    from langflow.services.database.models.jobs.model import SignalType

    job_service = real_services_job_service
    job_id, flow_id = uuid4(), uuid4()
    await job_service.create_job(job_id=job_id, flow_id=flow_id, user_id=uuid4())
    store = _durable_store(job_service)
    await store.save(_graph_checkpoint(job_id))
    await job_service.write_signal(job_id, SignalType.RESUME, {"decision": {"x": 1}, "request_id": "req-once"})

    async def hook(_checkpoint, _decision):
        pass

    await _resume_runner(job_service, job_id, resume_hook=hook, store=store).run(job_id=job_id, source_kwargs={})

    unconsumed = await job_service.unconsumed_signals(job_id)
    assert not [s for s in unconsumed if s.signal_type == SignalType.RESUME]


@pytest.mark.real_services
@pytest.mark.no_blockbuster
async def test_fresh_run_does_not_call_resume_hook(real_services_job_service) -> None:
    job_service = real_services_job_service
    job_id, flow_id = uuid4(), uuid4()
    await job_service.create_job(job_id=job_id, flow_id=flow_id, user_id=uuid4())
    store = _durable_store(job_service)

    called = []

    async def hook(_checkpoint, _decision):
        called.append(1)

    await _resume_runner(job_service, job_id, resume_hook=hook, store=store).run(job_id=job_id, source_kwargs={})

    assert called == []


# --------------------------------------------------------------------------- #
# Slice 4 — same-stream seq continuation + no orphan-sweep double-run.
# --------------------------------------------------------------------------- #


def _resumed_add_message_factory(**_kwargs):
    async def _source(**_kw):
        yield _frame("add_message", {"text": "post-resume"})
        yield _frame("end", {})

    return _source


async def _facade_with(factory):
    from langflow.services.background_execution.service import BackgroundExecutionService
    from langflow.services.deps import get_settings_service

    svc = BackgroundExecutionService(settings_service=get_settings_service(), frame_source_factory=factory)
    await svc.start()
    return svc


async def _wait_for_seq_gt(job_service, job_id, threshold, *, attempts=100):
    import asyncio

    for _ in range(attempts):
        events = await job_service.read_events(job_id, after_seq=0)
        if events and max(e.seq for e in events) > threshold:
            return events
        await asyncio.sleep(0.05)
    return await job_service.read_events(job_id, after_seq=0)


@pytest.mark.real_services
@pytest.mark.no_blockbuster
async def test_resume_continues_same_event_stream(real_services_job_service) -> None:
    """Post-resume frames extend the same (job_id, seq) sequence: strictly greater, no reset."""
    job_service = real_services_job_service
    user_id, job_id = await _suspend_a_job(job_service, request_id="req-seq")
    pre = await job_service.read_events(job_id, after_seq=0)
    pre_max = max(e.seq for e in pre)

    svc = await _facade_with(_resumed_add_message_factory)
    try:
        await svc.resume_job(job_id, _StubUser(user_id), request_id="req-seq", decision={"choice": "go"})
        events = await _wait_for_seq_gt(job_service, job_id, pre_max)
    finally:
        await svc.stop()

    seqs = sorted(e.seq for e in events)
    assert seqs == list(range(1, len(seqs) + 1))  # gap-free, no reset
    assert max(seqs) > pre_max  # post-resume frames strictly extend the stream
    post = [e for e in events if e.seq > pre_max and e.event_type == "add_message"]
    assert post
    assert post[0].payload["data"]["text"] == "post-resume"


@pytest.mark.real_services
@pytest.mark.no_blockbuster
async def test_resume_does_not_leave_a_queued_row_for_the_sweep(real_services_job_service) -> None:
    """Resume flips SUSPENDED->IN_PROGRESS, so the startup QUEUED re-enqueue can't double-run it."""
    job_service = real_services_job_service
    user_id, job_id = await _suspend_a_job(job_service, request_id="req-nosweep")

    svc = _resume_facade(job_service, scaled=False)
    try:
        assert await svc.resume_job(job_id, _StubUser(user_id), request_id="req-nosweep", decision={"choice": "go"})
        assert (await job_service.get_job_by_job_id(job_id)).status == JobStatus.IN_PROGRESS
        # The sweep only re-enqueues QUEUED workflow rows; a resumed row must not appear there.
        queued_ids = await job_service.queued_workflow_job_ids()
        assert job_id not in queued_ids
    finally:
        await svc.stop()


@pytest.mark.real_services
@pytest.mark.no_blockbuster
async def test_scaled_resume_requeues_for_a_worker_instead_of_running_in_process(real_services_job_service) -> None:
    """The API must leave the decision and a claimable row for a worker."""
    job_service = real_services_job_service
    user_id, job_id = await _suspend_a_job(job_service, request_id="req-scaled", owner="worker:old")
    paused = await job_service.get_job_by_job_id(job_id)
    assert paused.lease_heartbeat_at is not None
    assert paused.job_metadata["owner"] == "worker:old"
    assert paused.job_metadata["heartbeat_at"]
    svc = _resume_facade(job_service, scaled=True)
    accepted = await svc.resume_job(job_id, _StubUser(user_id), request_id="req-scaled", decision={"choice": "approve"})
    assert accepted is True

    # The previous worker's lease must not delay the next claim.
    job = await job_service.get_job_by_job_id(job_id)
    assert job.status == JobStatus.QUEUED
    assert job.lease_heartbeat_at is None
    meta = job.job_metadata or {}
    assert "owner" not in meta
    assert "heartbeat_at" not in meta
    # ...the decision is durable ahead of any worker claim...
    resume = [s for s in await job_service.unconsumed_signals(job_id) if s.signal_type == SignalType.RESUME]
    assert len(resume) == 1
    assert resume[0].data["decision"] == {"choice": "approve"}
    # ...and a worker can claim it. Target the row directly: the FIFO pick
    # (claim_next_queued_lease) may find older QUEUED rows left by sibling
    # tests sharing the fixture database.
    assert await job_service.claim_queued_lease(job_id, owner="worker:test", lease_ttl_s=45.0) is True


@pytest.mark.real_services
@pytest.mark.no_blockbuster
@pytest.mark.parametrize("scaled", [True, False], ids=["scaled", "local"])
async def test_resume_failed_signal_insert_leaves_pause_retryable(real_services_job_service, scaled) -> None:
    """A failed decision transaction must not leave the API holding a worker lease."""
    from langflow.services.database.models.jobs.model import ExecutionSignal
    from sqlalchemy import event

    jobs = real_services_job_service
    user_id, job_id = await _suspend_a_job(jobs)
    svc = _resume_facade(jobs, scaled=scaled)

    def fail_after_insert(_mapper, _connection, signal):
        if signal.job_id == job_id and signal.signal_type == SignalType.RESUME:
            msg = "failed to persist decision"
            raise RuntimeError(msg)

    event.listen(ExecutionSignal, "after_insert", fail_after_insert)
    try:
        with pytest.raises(RuntimeError, match="failed to persist decision"):
            await svc.resume_job(job_id, _StubUser(user_id), request_id="req-1", decision="reject")
    finally:
        event.remove(ExecutionSignal, "after_insert", fail_after_insert)

    assert (await jobs.get_job_by_job_id(job_id)).status == JobStatus.SUSPENDED
    assert not await jobs.unconsumed_signals(job_id)
    assert await svc.resume_job(job_id, _StubUser(user_id), request_id="req-1", decision="approve")
    signals = await jobs.unconsumed_signals(job_id)
    assert [s.data for s in signals] == [{"request_id": "req-1", "decision": "approve"}]


@pytest.mark.real_services
@pytest.mark.no_blockbuster
@pytest.mark.parametrize("scaled", [True, False], ids=["scaled", "local"])
async def test_resume_replaces_only_a_stale_decision(real_services_job_service, scaled) -> None:
    """A failed dispatch on an older API can leave a decision on a retryable pause."""
    jobs = real_services_job_service
    user_id, job_id = await _suspend_a_job(jobs)
    await jobs.write_signal(job_id, SignalType.RESUME, {"request_id": "req-1", "decision": "approve"})
    stop = await jobs.write_signal(job_id, SignalType.STOP)
    svc = _resume_facade(jobs, scaled=scaled)
    assert await svc.resume_job(job_id, _StubUser(user_id), request_id="req-1", decision="reject")
    signals = await jobs.unconsumed_signals(job_id)
    assert [s.id for s in signals if s.signal_type == SignalType.STOP] == [stop.id]
    assert [s.data for s in signals if s.signal_type == SignalType.RESUME] == [
        {"request_id": "req-1", "decision": "reject"}
    ]


@pytest.mark.real_services
@pytest.mark.no_blockbuster
@pytest.mark.parametrize("ownerless", [False, True], ids=["default", "injected"])
async def test_local_resume_dispatch_failure_allows_a_new_decision(real_services_job_service, ownerless) -> None:
    from langflow.services.background_execution.executor import InProcessExecutor
    from langflow.services.background_execution.in_process_backend import InProcessBackend
    from langflow.services.background_execution.live_bus import InMemoryLiveBus
    from langflow.services.background_execution.service import BackgroundExecutionService
    from langflow.services.deps import get_settings_service

    jobs = real_services_job_service
    user_id, job_id = await _suspend_a_job(jobs)

    def local_service():
        if not ownerless:
            return _resume_facade(jobs, scaled=False)
        settings = get_settings_service()
        backend = InProcessBackend(
            executor=InProcessExecutor(max_concurrency=1),
            bus=InMemoryLiveBus(),
            settings=settings.settings,
            owner=None,
            get_frame_source_factory=lambda: _noop_factory,
        )
        return BackgroundExecutionService(settings_service=settings, backend=backend)

    svc = local_service()
    await svc.stop()
    with pytest.raises(RuntimeError, match="Executor is closed"):
        await svc.resume_job(job_id, _StubUser(user_id), request_id="req-1", decision="approve")
    paused = await jobs.get_job_by_job_id(job_id)
    assert paused.status == JobStatus.SUSPENDED
    assert "owner" not in paused.job_metadata
    assert paused.lease_heartbeat_at is None
    assert not await jobs.unconsumed_signals(job_id)

    retry = local_service()
    assert await retry.resume_job(job_id, _StubUser(user_id), request_id="req-1", decision="reject")
    assert (await jobs.get_job_by_job_id(job_id)).status == JobStatus.IN_PROGRESS
    assert [s.data for s in await jobs.unconsumed_signals(job_id)] == [{"request_id": "req-1", "decision": "reject"}]


@pytest.mark.real_services
@pytest.mark.no_blockbuster
async def test_late_dispatch_failure_cannot_undo_another_resume(real_services_job_service) -> None:
    jobs = real_services_job_service
    _, job_id = await _suspend_a_job(jobs)
    first = await jobs.publish_suspended_resume(job_id, request_id="req-1", decision="approve", owner="api")
    assert first is not None
    assert not await jobs.rollback_local_resume(job_id, owner="other", signal_id=first)
    assert await jobs.rollback_local_resume(job_id, owner="api", signal_id=first)
    second = await jobs.publish_suspended_resume(job_id, request_id="req-1", decision="reject", owner="api")
    assert second is not None
    assert not await jobs.rollback_local_resume(job_id, owner="api", signal_id=first)
    assert (await jobs.get_job_by_job_id(job_id)).status == JobStatus.IN_PROGRESS
    assert [s.id for s in await jobs.unconsumed_signals(job_id)] == [second]


@pytest.mark.real_services
@pytest.mark.no_blockbuster
async def test_scaled_resume_lost_reply_preserves_worker_claim(real_services_job_service, monkeypatch) -> None:
    """A worker can claim a committed resume before the API receives its reply."""
    jobs = real_services_job_service
    user_id, job_id = await _suspend_a_job(jobs)
    svc = _resume_facade(jobs, scaled=True)
    backend = svc._backend
    hand_back = backend.hand_back

    async def lose_reply(*args, **kwargs):
        assert await hand_back(*args, **kwargs)
        assert await jobs.claim_queued_lease(job_id, owner="worker:new", lease_ttl_s=45.0)
        msg = "lost resume reply"
        raise RuntimeError(msg)

    with monkeypatch.context() as patch:
        patch.setattr(backend, "hand_back", lose_reply)
        with pytest.raises(RuntimeError, match="lost resume reply"):
            await svc.resume_job(job_id, _StubUser(user_id), request_id="req-1", decision="approve")

    assert not await svc.resume_job(job_id, _StubUser(user_id), request_id="req-1", decision="reject")
    job = await jobs.get_job_by_job_id(job_id)
    assert job.status == JobStatus.QUEUED
    assert job.job_metadata["owner"] == "worker:new"
    signals = await jobs.unconsumed_signals(job_id)
    assert [s.data for s in signals] == [{"request_id": "req-1", "decision": "approve"}]


@pytest.mark.real_services
@pytest.mark.no_blockbuster
@pytest.mark.parametrize("scaled", [True, False], ids=["scaled", "local"])
async def test_resume_rechecks_request_after_another_pause(real_services_job_service, monkeypatch, scaled) -> None:
    """A delayed request must not consume a later pause on the same job."""
    from langflow.services.deps import get_job_service

    jobs = real_services_job_service
    user_id, job_id = await _suspend_a_job(jobs)
    svc = _resume_facade(jobs, scaled=scaled)
    reader = get_job_service()
    read_job = reader.get_job_by_job_id

    async def pause_again(key):
        snapshot = await read_job(key)
        await jobs.update_job_metadata(key, {"pending_request_id": "req-2"})
        return snapshot

    with monkeypatch.context() as patch:
        patch.setattr(reader, "get_job_by_job_id", pause_again)
        assert not await svc.resume_job(job_id, _StubUser(user_id), request_id="req-1", decision="approve")

    assert not await jobs.unconsumed_signals(job_id)
    assert await svc.resume_job(job_id, _StubUser(user_id), request_id="req-2", decision="reject")
