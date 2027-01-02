"""BUG-01 Part A: an ``error`` event is terminal only when it is a real failure.

Drives the REAL JobRunner with a langflow frame source. A component may emit an
``error`` event that is a non-fatal notice (``data.error`` False) and the run still
completes and ends with ``end``; that must NOT record the job FAILED. A genuine
failure (``data.error`` truthy) still fails the job. The runner used to key terminal
failure purely on ``event_type == adapter.terminal_error_type`` (runner.py), ignoring
``data.error``, so a completed run was recorded FAILED while the stream sent ``end``.
"""

from __future__ import annotations

import contextlib
import json
from uuid import uuid4

import pytest
from langflow.services.background_execution.live_bus import InMemoryLiveBus
from langflow.services.background_execution.runner import JobRunner
from langflow.services.database.models.jobs.model import JobStatus, JobType
from lfx.workflow.adapters import StreamAdapterContext, get_stream_adapter


def _frame(event_type: str, data: dict) -> tuple[bytes, str]:
    return (json.dumps({"event": event_type, "data": data}).encode(), event_type)


def _source(*frames):
    async def _gen(**_kwargs):
        for f in frames:
            yield f

    return _gen


async def _run(job_service, frames) -> JobStatus:
    job_id = uuid4()
    await job_service.create_job(
        job_id=job_id, flow_id=uuid4(), user_id=uuid4(), job_type=JobType.WORKFLOW, status=JobStatus.IN_PROGRESS
    )
    adapter = get_stream_adapter("langflow", StreamAdapterContext(run_id=str(job_id), thread_id="t"))
    runner = JobRunner(
        job_service=job_service, live_bus=InMemoryLiveBus(), adapter=adapter, frame_source=_source(*frames)
    )
    # The runner surfaces a fatal terminal error as RuntimeError so FAILED is written.
    with contextlib.suppress(RuntimeError):
        await runner.run(job_id=job_id, source_kwargs={})
    return (await job_service.get_job_by_job_id(job_id)).status


@pytest.mark.real_services
async def test_non_fatal_error_event_completes(real_services_job_service):
    """A falsy error flag is a component notice, not a run failure -> COMPLETED."""
    status = await _run(
        real_services_job_service,
        [
            _frame("add_message", {"text": "working…"}),
            _frame("error", {"error": False, "text": "non-fatal notice"}),
            _frame("end", {"build_duration": 0.01}),
        ],
    )
    assert status == JobStatus.COMPLETED


@pytest.mark.real_services
async def test_fatal_error_event_still_fails(real_services_job_service):
    """A truthy error is a genuine failure -> FAILED (backwards compatible)."""
    status = await _run(
        real_services_job_service,
        [
            _frame("add_message", {"text": "working…"}),
            _frame("error", {"error": True, "text": "real failure"}),
        ],
    )
    assert status == JobStatus.FAILED


@pytest.mark.real_services
async def test_error_event_without_error_key_is_fatal(real_services_job_service):
    """An error event with no ``error`` key is an unexpected shape -> fatal.

    This keeps a real error from being silently swallowed as COMPLETED.
    """
    status = await _run(
        real_services_job_service,
        [
            _frame("add_message", {"text": "working…"}),
            _frame("error", {"text": "error with no error flag"}),
        ],
    )
    assert status == JobStatus.FAILED
