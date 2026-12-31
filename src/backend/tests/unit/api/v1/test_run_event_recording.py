import io
import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from langflow.api.v1 import endpoints, openai_responses
from langflow.api.v1.endpoints import simple_run_flow
from langflow.exceptions.api import APIException
from langflow.schema import OpenAIResponsesRequest
from langflow.services.telemetry import run_event_store
from langflow.services.telemetry import service as telemetry_module
from langflow.services.telemetry.service import TelemetryService
from structlog import PrintLogger, make_filtering_bound_logger, wrap_logger
from structlog.dev import ConsoleRenderer


@pytest.fixture(params=["enabled", "opted_out", "keyless"])
def telemetry_service(request, monkeypatch, tmp_path):
    """Exercise local metering with each outbound telemetry configuration."""
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    settings = SimpleNamespace(
        segment_api_url="https://api.segment.test/v1/track",
        segment_write_key="segment-test-key" if request.param != "keyless" else "",
        do_not_track=request.param == "opted_out",
        config_dir=str(tmp_path),
        prometheus_enabled=False,
        edition="opensource",
    )
    service = TelemetryService(SimpleNamespace(settings=settings))
    run_event_store.pop_all()
    yield service
    run_event_store.pop_all()


def _assert_recorded_run(telemetry_service, *, success, completed_at):
    """Verify one local completion and consent-gated outbound delivery."""
    events = run_event_store.pop_all()
    assert len(events) == 1
    event = events[0]
    assert event.run_success is success
    assert event.run_completed_at == completed_at
    if telemetry_service.transport.do_not_track or not telemetry_service.transport.write_key:
        assert telemetry_service.transport.queue.empty()
    else:
        assert telemetry_service.transport.queue.qsize() == 1
        queued_payload, path, _ = telemetry_service.transport.queue.get_nowait()
        telemetry_service.transport.queue.task_done()
        assert queued_payload is event
        assert path == "run"
    # Completion timestamps belong to local metering, not outbound analytics.
    assert "run_completed_at" not in event.model_dump()


@pytest.fixture
def v1_run_app(monkeypatch, telemetry_service):
    """Serve the real v1 router while controlling the flow execution outcome."""
    flow = SimpleNamespace(id=uuid4(), user_id=uuid4(), workspace_id=None, folder_id=None, data=None)
    user = SimpleNamespace(id=flow.user_id)
    run = AsyncMock(return_value=object())
    monkeypatch.setattr(endpoints, "get_telemetry_service", lambda: telemetry_service)
    monkeypatch.setattr(endpoints, "resolve_serving_scope", lambda **_: None)
    monkeypatch.setattr(endpoints, "simple_run_flow", run)
    monkeypatch.setattr(endpoints, "_v1_run_response", lambda _: JSONResponse({"status": "ok"}))
    monkeypatch.setattr(endpoints, "ensure_flow_permission", AsyncMock())
    app = FastAPI()
    app.include_router(endpoints.router, prefix="/api/v1")
    app.dependency_overrides[endpoints.get_flow_for_api_key_user] = lambda: flow
    app.dependency_overrides[endpoints.api_key_security] = lambda: user
    return app, flow, run


@pytest.mark.parametrize("failure_type", [None, ValueError, RuntimeError, APIException])
async def test_served_v1_run_records_success_and_failure(monkeypatch, telemetry_service, v1_run_app, failure_type):
    """Record completions even when FastAPI returns an exception response."""
    completed_at = datetime(2026, 10, 28, 23, 59, 59, tzinfo=timezone.utc)

    class CompletionClock(datetime):
        @classmethod
        def now(cls, tz=None):
            """Freeze completion time while preserving timezone conversion."""
            return completed_at if tz is None else completed_at.astimezone(tz)

    app, flow, run = v1_run_app
    if failure_type:
        error = ValueError("flow run failed")
        run.side_effect = failure_type(error if failure_type is APIException else str(error))
    monkeypatch.setattr(run_event_store, "datetime", CompletionClock)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"/api/v1/run/{flow.id}", json={})

    assert response.status_code == (500 if failure_type else 200)
    if failure_type:
        assert "flow run failed" in response.text
    else:
        assert response.json() == {"status": "ok"}
    run.assert_awaited_once()
    _assert_recorded_run(telemetry_service, success=failure_type is None, completed_at=completed_at)


@pytest.mark.parametrize("owner", [True, False])
async def test_served_v1_run_records_wrapped_job_failure(monkeypatch, telemetry_service, v1_run_app, owner):
    """Exercise the wrapper that converts component failures into HTTP exceptions."""
    app, flow, run = v1_run_app
    flow.name = "failing flow"
    flow.data = {"nodes": [], "edges": []}
    if not owner:
        flow.user_id = uuid4()
    graph = SimpleNamespace(vertices=[], set_run_id=Mock())
    job_service = SimpleNamespace(
        create_job=AsyncMock(),
        execute_with_status=AsyncMock(side_effect=ValueError("forced component failure")),
    )
    run.side_effect = simple_run_flow
    monkeypatch.setattr(endpoints, "prepare_flow_build_for_user", AsyncMock(return_value=None))
    monkeypatch.setattr(endpoints, "try_warm_run_graph", AsyncMock(return_value=graph))
    monkeypatch.setattr(endpoints, "get_job_service", lambda: job_service)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"/api/v1/run/{flow.id}", json={})

    assert response.status_code == 500
    assert ("forced component failure" in response.text) is owner
    job_service.execute_with_status.assert_awaited_once()
    events = run_event_store.peek_all()
    assert len(events) == 1
    assert events[0].run_id == run.await_args.kwargs["run_id"]
    assert events[0].run_seconds >= 0
    _assert_recorded_run(telemetry_service, success=False, completed_at=events[0].run_completed_at)


@pytest.mark.parametrize("telemetry_service", ["enabled"], indirect=True)
@pytest.mark.parametrize("status_code", [400, 401, 403, 404, 422])
async def test_rejected_v1_request_does_not_record_run(telemetry_service, v1_run_app, status_code):
    """Keep existing request-rejection behavior outside execution-failure telemetry."""
    app, flow, run = v1_run_app
    run.side_effect = HTTPException(status_code=status_code, detail="request rejected", headers={"X-Rejected": "true"})

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"/api/v1/run/{flow.id}", json={})

    assert response.status_code == status_code
    assert response.json()["detail"] == "request rejected"
    assert response.headers["X-Rejected"] == "true"
    assert run_event_store.peek_all() == []
    assert telemetry_service.transport.queue.empty()


@pytest.mark.parametrize("telemetry_service", ["enabled"], indirect=True)
@pytest.mark.parametrize("failure_stage", ["append", "queue"])
@pytest.mark.parametrize(
    ("run_error", "status_code"),
    [
        (None, 200),
        (ValueError("flow not found"), 404),
        (RuntimeError("flow run failed"), 500),
        (APIException(ValueError("flow run failed")), 500),
    ],
)
async def test_telemetry_failure_preserves_http_result(
    monkeypatch, telemetry_service, v1_run_app, failure_stage, run_error, status_code
):
    """A recording failure must not retry, reclassify a run, or mask its error."""
    app, flow, run = v1_run_app
    run.side_effect = run_error
    recording_error = RuntimeError("private telemetry failure detail")
    if failure_stage == "append":
        failing_step = Mock(side_effect=recording_error)
        monkeypatch.setattr(telemetry_module, "append_run_event", failing_step)
    else:
        failing_step = AsyncMock(side_effect=recording_error)
        monkeypatch.setattr(telemetry_service.transport.queue, "put", failing_step)
    # Keep structlog's real argument formatting; mocking awarning would hide a bad template.
    sink = io.StringIO()
    warning_logger = wrap_logger(
        PrintLogger(file=sink),
        processors=[ConsoleRenderer(colors=False)],
        wrapper_class=make_filtering_bound_logger(logging.WARNING),
    )
    monkeypatch.setattr(endpoints, "logger", warning_logger)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"/api/v1/run/{flow.id}", json={})

    assert response.status_code == status_code
    if isinstance(run_error, HTTPException):
        assert response.json()["detail"] == run_error.detail
    elif run_error:
        assert str(run_error) in response.text
    else:
        assert response.json() == {"status": "ok"}
    assert str(recording_error) not in response.text
    run.assert_awaited_once()
    failing_step.assert_called_once()
    logged = sink.getvalue()
    assert logged.count("Failed to record run telemetry") == 1
    assert run.await_args.kwargs["run_id"] in logged
    assert "RuntimeError" in logged
    assert str(recording_error) not in logged
    assert telemetry_service.transport.queue.empty()
    events = run_event_store.pop_all()
    if failure_stage == "append":
        assert events == []
    else:
        [event] = events
        assert event.run_success is (run_error is None)
        assert event.run_id == run.await_args.kwargs["run_id"]


@pytest.mark.parametrize("failure_type", [None, RuntimeError])
async def test_openai_completion_keeps_run_day_when_recording_is_deferred(monkeypatch, telemetry_service, failure_type):
    """Attribute deferred completions to the run day, across a UTC midnight."""
    completed_at = datetime(2026, 10, 28, 23, 59, 59, tzinfo=timezone.utc)
    recorded_at = datetime(2026, 10, 29, 0, 0, 1, tzinfo=timezone.utc)

    class CompletionClock(datetime):
        @classmethod
        def now(cls, tz=None):
            """Freeze the route clock before midnight."""
            return completed_at if tz is None else completed_at.astimezone(tz)

    class RecordingClock(datetime):
        @classmethod
        def now(cls, tz=None):
            """Freeze the store clock after midnight."""
            return recorded_at if tz is None else recorded_at.astimezone(tz)

    flow = SimpleNamespace(id=uuid4(), user_id=uuid4(), workspace_id=None, folder_id=None, data=None)
    result = object()
    run = AsyncMock(return_value=result)
    if failure_type:
        run.side_effect = failure_type("flow run failed")
    monkeypatch.setattr(openai_responses, "datetime", CompletionClock)
    monkeypatch.setattr(run_event_store, "datetime", RecordingClock)
    monkeypatch.setattr(openai_responses, "get_flow_by_id_or_endpoint_name", AsyncMock(return_value=flow))
    monkeypatch.setattr(openai_responses, "ensure_flow_permission", AsyncMock())
    monkeypatch.setattr(openai_responses, "resolve_serving_scope", lambda **_: None)
    monkeypatch.setattr(openai_responses, "run_flow_for_openai_responses", run)
    background_tasks = BackgroundTasks()

    response = await openai_responses.create_response(
        request=OpenAIResponsesRequest(model=str(flow.id), input="hello"),
        background_tasks=background_tasks,
        api_key_user=SimpleNamespace(id=flow.user_id),
        telemetry_service=telemetry_service,
        http_request=Request({"type": "http", "headers": []}),
    )

    if failure_type:
        assert response.error["type"] == "processing_error"
        assert "flow run failed" in response.error["message"]
    else:
        assert response is result
    run.assert_awaited_once()
    assert run_event_store.peek_all() == []
    await background_tasks()
    _assert_recorded_run(telemetry_service, success=failure_type is None, completed_at=completed_at)
