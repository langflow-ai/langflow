"""A new background run supersedes the flow's stale suspended pause.

Re-running a flow while a previous run sits SUSPENDED left both pauses alive: the
pending list piled up, every surface (badge, cards, trace bar) kept offering a
decision nobody could meaningfully answer, and the old checkpoint lingered forever.
Submitting a new run for the same flow + user + effective session now cancels the
stale suspended runs first — running jobs are untouched (parallel runs stay
supported), and other flows, users, or SESSIONS are never affected (#14599: a
second caller's background run must not cancel the first caller's pause).
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from langflow.services.background_execution.live_bus import InMemoryLiveBus
from langflow.services.background_execution.runner import HUMAN_INPUT_REQUIRED_EVENT, JobRunner
from langflow.services.background_execution.service import BackgroundExecutionService
from langflow.services.database.models.jobs.model import JobStatus
from langflow.services.deps import get_settings_service
from langflow.services.triggers.constants import FAMILY_TRIGGER_LISTENER, FAMILY_TRIGGER_PUSH
from lfx.workflow.adapters import StreamAdapterContext, get_stream_adapter

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

pytestmark = [pytest.mark.real_services, pytest.mark.no_blockbuster]


def _frame(event_type: str, data: dict) -> tuple[bytes, str]:
    return (json.dumps({"event": event_type, "data": data}).encode(), event_type)


def _pause_source(request_id: str):
    async def _source(**_kwargs):
        payload = {"reason": "human_input_required", "request_id": request_id, "options": ["approve"]}
        yield (json.dumps(payload).encode(), HUMAN_INPUT_REQUIRED_EVENT)

    return _source


async def _suspend_a_job(job_service, *, flow_id, user_id, request_id="req-1", session_id=None, legacy_session_id=None):
    job_id = uuid4()
    await job_service.create_job(job_id=job_id, flow_id=flow_id, user_id=user_id)
    if legacy_session_id is not None:
        # Row shape from before ``submit`` persisted the request: no ``request`` blob,
        # just the flat session key ``_reconstruct_request`` falls back to.
        await job_service.update_job_metadata(job_id, {"session_id": legacy_session_id}, replace=True)
    else:
        request = {"flow_id": str(flow_id), "stream_protocol": "langflow"}
        if session_id is not None:
            request["session_id"] = session_id
        await job_service.update_job_metadata(job_id, {"request": request})
    adapter = get_stream_adapter("langflow", StreamAdapterContext(run_id=str(job_id), thread_id="t"))
    runner = JobRunner(
        job_service=job_service,
        live_bus=InMemoryLiveBus(),
        adapter=adapter,
        frame_source=_pause_source(request_id),
    )
    await runner.run(job_id=job_id, source_kwargs={})
    job = await job_service.get_job_by_job_id(job_id)
    assert job.status == JobStatus.SUSPENDED
    return job_id


@pytest.fixture
async def background_service(
    real_services_job_service,  # noqa: ARG001
) -> AsyncGenerator[BackgroundExecutionService, None]:
    """Stop executor workers before their database and event loop are closed."""

    def _end_source(**_kwargs):
        async def _source(**_inner):
            yield _frame("end", {})

        return _source

    service = BackgroundExecutionService(get_settings_service(), frame_source_factory=_end_source)
    try:
        yield service
    finally:
        await service.teardown()


async def _wait_for_completed(job_service, job_id):
    for _ in range(100):
        job = await job_service.get_job_by_job_id(job_id)
        if job.status == JobStatus.COMPLETED:
            return job
        await asyncio.sleep(0.05)
    return job


async def test_supersede_cancels_suspended_runs_of_same_flow_and_user(real_services_job_service, background_service):
    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    stale_job_id = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id)

    superseded = await background_service.supersede_suspended_runs(
        flow_id=flow_id, user_id=user_id, session_id=str(flow_id)
    )

    assert stale_job_id in superseded
    job = await job_service.get_job_by_job_id(stale_job_id)
    assert job.status == JobStatus.CANCELLED
    assert (job.job_metadata or {}).get("pending_request_id") is None


async def test_supersede_leaves_other_flows_and_users_alone(real_services_job_service, background_service):
    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    other_flow_job = await _suspend_a_job(job_service, flow_id=uuid4(), user_id=user_id)
    other_user_job = await _suspend_a_job(job_service, flow_id=flow_id, user_id=uuid4())

    superseded = await background_service.supersede_suspended_runs(
        flow_id=flow_id, user_id=user_id, session_id=str(flow_id)
    )

    assert superseded == []
    for untouched in (other_flow_job, other_user_job):
        job = await job_service.get_job_by_job_id(untouched)
        assert job.status == JobStatus.SUSPENDED


async def test_supersede_does_not_clobber_a_run_claimed_for_resume(real_services_job_service, background_service):
    """A resume that wins the flip between supersede's select and cancel keeps its run.

    No CANCELLED write, no checkpoint delete, no metadata clear, no run_cancelled event.
    """
    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    job_id = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id)
    await job_service.update_job_metadata(job_id, {"pending_request_id": "req-1"})
    await job_service.save_checkpoint(job_id, "graph", "{}")

    assert await job_service.claim_suspended_for_resume(job_id) is True

    cancelled = await background_service._cancel_suspended(job_id, job_service)

    assert cancelled is False
    job = await job_service.get_job_by_job_id(job_id)
    assert job.status == JobStatus.IN_PROGRESS
    assert (job.job_metadata or {}).get("pending_request_id") == "req-1"
    assert await job_service.load_checkpoint(job_id, "graph") is not None
    events = await job_service.read_events(job_id)
    assert all(e.event_type != "run_cancelled" for e in events)


async def test_supersede_returns_only_jobs_it_actually_cancelled(real_services_job_service, background_service):
    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    stale_job_id = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id)
    resumed_job_id = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id, request_id="req-2")
    assert await job_service.claim_suspended_for_resume(resumed_job_id) is True

    superseded = await background_service.supersede_suspended_runs(
        flow_id=flow_id, user_id=user_id, session_id=str(flow_id)
    )

    assert superseded == [stale_job_id]
    resumed = await job_service.get_job_by_job_id(resumed_job_id)
    assert resumed.status == JobStatus.IN_PROGRESS


async def test_supersede_resolves_the_persisted_human_input_card(real_services_job_service, background_service):
    """The chat card persisted for the pause must close when its run is superseded.

    Cancellation used to clear only ``pending_request_id``; after a history reload
    the card (no ``submitted_action``) turned interactive again and every click
    409'd against the cancelled job.
    """
    from langflow.services.database.models.message.model import MessageTable
    from lfx.services.deps import session_scope

    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    job_id = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id)

    card = MessageTable(
        text="",
        sender="Machine",
        sender_name="AI",
        session_id="session-1",
        flow_id=flow_id,
        files=[],
        content_blocks=[
            {
                "title": "Human input required",
                "contents": [{"type": "human_input", "request_id": "req-1", "options": [], "allowed_decisions": []}],
            }
        ],
    )
    async with session_scope() as session:
        session.add(card)
        await session.flush()
        card_id = card.id
    await job_service.update_job_metadata(job_id, {"card_message_id": str(card_id)})

    superseded = await background_service.supersede_suspended_runs(
        flow_id=flow_id, user_id=user_id, session_id=str(flow_id)
    )
    assert job_id in superseded

    async with session_scope() as session:
        reloaded = await session.get(MessageTable, card_id)
        content = reloaded.content_blocks[0]["contents"][0]
        assert content.get("superseded") is True
        assert content.get("submitted_action") is None


async def test_submit_supersedes_the_previous_suspended_run(real_services_job_service, background_service):
    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    stale_job_id = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id)

    service = background_service
    new_job_id = await service.submit(
        flow_id=flow_id,
        request={"flow_id": str(flow_id), "stream_protocol": "langflow"},
        user=SimpleNamespace(id=user_id),
    )

    stale = await job_service.get_job_by_job_id(stale_job_id)
    assert stale.status == JobStatus.CANCELLED
    for _ in range(100):
        new = await job_service.get_job_by_job_id(new_job_id)
        if new.status == JobStatus.COMPLETED:
            break
        await asyncio.sleep(0.05)
    assert new.status == JobStatus.COMPLETED


async def test_submit_does_not_supersede_suspended_run_of_a_different_session(
    real_services_job_service, background_service
):
    """Submitting for session-b must leave a SUSPENDED run of session-a alone (issue #14599)."""
    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    stale_job_id = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id, session_id="session-a")

    service = background_service
    new_job_id = await service.submit(
        flow_id=flow_id,
        request={"flow_id": str(flow_id), "session_id": "session-b", "stream_protocol": "langflow"},
        user=SimpleNamespace(id=user_id),
    )

    stale = await job_service.get_job_by_job_id(stale_job_id)
    assert stale.status == JobStatus.SUSPENDED
    assert (stale.job_metadata or {}).get("pending_request_id") is not None
    new = await _wait_for_completed(job_service, new_job_id)
    assert new.status == JobStatus.COMPLETED


@pytest.mark.parametrize(
    ("family", "session_id"),
    [(FAMILY_TRIGGER_LISTENER, "trigger:shared"), (FAMILY_TRIGGER_PUSH, "provider:conversation:1")],
)
async def test_trigger_event_preserves_pending_decision_in_same_session(
    real_services_job_service, background_service, family, session_id
):
    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    user = SimpleNamespace(id=user_id)
    waiting_id = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id, session_id=session_id)

    next_id = await background_service.submit(
        flow_id=flow_id,
        request={"flow_id": str(flow_id), "session_id": session_id, "execution_family": family},
        user=user,
    )

    assert (await _wait_for_completed(job_service, next_id)).status == JobStatus.COMPLETED
    waiting = await job_service.get_job_by_job_id(waiting_id)
    assert waiting.status == JobStatus.SUSPENDED
    assert waiting.job_metadata["pending_request_id"] == "req-1"
    assert await background_service.resume_job(waiting_id, user, request_id="req-1", decision="approve")
    assert (await _wait_for_completed(job_service, waiting_id)).status == JobStatus.COMPLETED


async def test_submit_supersedes_suspended_run_of_same_session(real_services_job_service, background_service):
    """Re-running the SAME session replaces its own stale pause, as before."""
    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    stale_job_id = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id, session_id="session-a")

    new_job_id = await background_service.submit(
        flow_id=flow_id,
        request={"flow_id": str(flow_id), "session_id": "session-a", "stream_protocol": "langflow"},
        user=SimpleNamespace(id=user_id),
    )

    stale = await job_service.get_job_by_job_id(stale_job_id)
    assert stale.status == JobStatus.CANCELLED
    assert (await _wait_for_completed(job_service, new_job_id)).status == JobStatus.COMPLETED


async def test_submit_supersedes_suspended_run_when_both_have_no_session(real_services_job_service, background_service):
    """Canvas reruns (no session on either side) fall back to flow_id and still replace."""
    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    stale_job_id = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id)

    new_job_id = await background_service.submit(
        flow_id=flow_id,
        request={"flow_id": str(flow_id), "stream_protocol": "langflow"},
        user=SimpleNamespace(id=user_id),
    )

    stale = await job_service.get_job_by_job_id(stale_job_id)
    assert stale.status == JobStatus.CANCELLED
    assert (await _wait_for_completed(job_service, new_job_id)).status == JobStatus.COMPLETED


async def test_supersede_only_targets_matching_session(real_services_job_service, background_service):
    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    job_a = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id, session_id="session-a")
    job_b = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id, session_id="session-b")

    superseded = await background_service.supersede_suspended_runs(
        flow_id=flow_id, user_id=user_id, session_id="session-b"
    )

    assert superseded == [job_b]
    job_a_after = await job_service.get_job_by_job_id(job_a)
    assert job_a_after.status == JobStatus.SUSPENDED
    job_b_after = await job_service.get_job_by_job_id(job_b)
    assert job_b_after.status == JobStatus.CANCELLED


async def test_supersede_suspended_run_of_different_session_not_cancelled_when_legacy(
    real_services_job_service, background_service
):
    """A legacy suspended run (no session, effective flow_id) is not cancelled by a sessioned submit."""
    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    stale_job_id = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id)

    new_job_id = await background_service.submit(
        flow_id=flow_id,
        request={"flow_id": str(flow_id), "session_id": "session-b", "stream_protocol": "langflow"},
        user=SimpleNamespace(id=user_id),
    )

    stale = await job_service.get_job_by_job_id(stale_job_id)
    assert stale.status == JobStatus.SUSPENDED
    assert (await _wait_for_completed(job_service, new_job_id)).status == JobStatus.COMPLETED


async def test_supersede_reads_the_session_off_legacy_flat_metadata(real_services_job_service, background_service):
    """A legacy row carrying a flat ``job_metadata['session_id']`` is scoped by that session."""
    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    stale_job_id = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id, legacy_session_id="session-a")

    untouched = await background_service.supersede_suspended_runs(
        flow_id=flow_id, user_id=user_id, session_id="session-b"
    )
    assert untouched == []
    assert (await job_service.get_job_by_job_id(stale_job_id)).status == JobStatus.SUSPENDED

    superseded = await background_service.supersede_suspended_runs(
        flow_id=flow_id, user_id=user_id, session_id="session-a"
    )
    assert superseded == [stale_job_id]
    assert (await job_service.get_job_by_job_id(stale_job_id)).status == JobStatus.CANCELLED


def _scaled_service(job_service) -> BackgroundExecutionService:
    from langflow.services.background_execution.db_backend import DBBackgroundQueue

    def _end_source(**_kwargs):
        async def _source(**_inner):
            yield _frame("end", {})

        return _source

    return BackgroundExecutionService(
        get_settings_service(),
        frame_source_factory=_end_source,
        backend=DBBackgroundQueue(job_service=job_service, owner="api:test"),
    )


async def test_scaled_supersede_actually_cancels_the_suspended_run(real_services_job_service):
    """Scaled mode must cancel a SUSPENDED run directly, not write a STOP signal.

    A SUSPENDED job has no live runner in any mode, so a durable STOP signal is
    never consumed: the row stayed SUSPENDED forever, the pause kept cluttering
    every pending surface, and a later resume self-cancelled on the stale STOP.
    """
    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    stale_job_id = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id)

    svc = _scaled_service(job_service)
    superseded = await svc.supersede_suspended_runs(flow_id=flow_id, user_id=user_id, session_id=str(flow_id))

    assert stale_job_id in superseded
    job = await job_service.get_job_by_job_id(stale_job_id)
    assert job.status == JobStatus.CANCELLED
    # No stale STOP may survive to poison a later run of this job id.
    from langflow.services.database.models.jobs.model import SignalType

    assert [s for s in await job_service.unconsumed_signals(stale_job_id) if s.signal_type == SignalType.STOP] == []


async def test_scaled_supersede_reports_only_wins(real_services_job_service):
    """A run claimed for resume mid-supersede must not be reported as cancelled."""
    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    job_id = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id)
    # A resume wins the flip first (row leaves SUSPENDED).
    assert await job_service.claim_suspended_for_resume(job_id, owner="api:other") is True

    svc = _scaled_service(job_service)
    superseded = await svc.supersede_suspended_runs(flow_id=flow_id, user_id=user_id, session_id=str(flow_id))

    assert superseded == []


async def test_scaled_stop_job_cancels_a_suspended_run(real_services_job_service):
    """stop_job on a SUSPENDED job in scaled mode must cancel it, not no-op."""
    job_service = real_services_job_service
    flow_id, user_id = uuid4(), uuid4()
    job_id = await _suspend_a_job(job_service, flow_id=flow_id, user_id=user_id)

    svc = _scaled_service(job_service)
    await svc.stop_job(job_id, SimpleNamespace(id=user_id))

    job = await job_service.get_job_by_job_id(job_id)
    assert job.status == JobStatus.CANCELLED
    events = await job_service.read_events(job_id)
    assert any(e.event_type == "run_cancelled" for e in events)
    from langflow.services.database.models.jobs.model import SignalType

    assert [s for s in await job_service.unconsumed_signals(job_id) if s.signal_type == SignalType.STOP] == []
