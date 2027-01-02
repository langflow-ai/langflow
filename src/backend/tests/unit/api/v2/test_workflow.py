"""Unit tests for the V2 Workflow status, stop, and IDOR-protection endpoints.

The AG-UI request contract for ``POST /workflows`` is covered, no-mocks, in
``test_workflow_agui.py``. This module covers the ``GET /workflows`` status
endpoint, ``POST /workflows/stop``, and cross-user ownership enforcement.

Test Organization:
    - TestWorkflowDeveloperAPIProtection: endpoint reachability (status, stop)
    - TestWorkflowStatus: workflow status retrieval
    - TestWorkflowStop: stopping a running workflow
    - TestWorkflowIDORProtection: cross-user ownership enforcement
"""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.jobs.model import Job, JobType
from langflow.services.task.service import TaskService
from lfx.schema.workflow import JobStatus, WorkflowExecutionResponse
from lfx.services.deps import session_scope
from sqlalchemy.exc import OperationalError


class TestWorkflowDeveloperAPIProtection:
    """Test developer API protection for workflow endpoints."""

    async def test_get_workflow_allowed_when_dev_api_enabled_job_not_found(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """Test GET workflow endpoint is allowed when developer API is enabled - job not found."""
        headers = {"x-api-key": created_api_key.api_key}
        response = await client.get(
            "api/v2/workflows?job_id=550e8400-e29b-41d4-a716-446655440001",  # Non-existent job ID
            headers=headers,
        )

        assert response.status_code == 404
        result = response.json()
        assert result["code"] == "JOB_NOT_FOUND"
        assert "550e8400-e29b-41d4-a716-446655440001" in result["job_id"]
        assert "This endpoint is not available" not in response.text

    async def test_run_rejects_legacy_global_var_header(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """GA: a v2 run carrying a legacy X-LANGFLOW-GLOBAL-VAR-* header is rejected at the router.

        Hits the mounted route so the injected guard dependency is exercised, not
        just the guard function in isolation. The guard runs before the flow is
        fetched, so a non-existent flow_id still 400s on the header.
        """
        headers = {
            "x-api-key": created_api_key.api_key,
            "X-LANGFLOW-GLOBAL-VAR-OPENAI_API_KEY": "sk-should-not-be-accepted",  # pragma: allowlist secret
        }
        response = await client.post(
            "api/v2/workflows",
            json={"flow_id": str(uuid4()), "mode": "sync", "input_value": "hi"},
            headers=headers,
        )

        assert response.status_code == 400
        assert "globals" in response.text
        assert "sk-should-not-be-accepted" not in response.text

    async def test_stop_workflow_allowed_when_dev_api_enabled_job_not_found(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """Test POST workflow/stop endpoint is allowed when developer API is enabled - job not found."""
        request_data = {
            "job_id": "550e8400-e29b-41d4-a716-446655440001"  # Non-existent job ID
        }

        headers = {"x-api-key": created_api_key.api_key}
        response = await client.post(
            "api/v2/workflows/stop",
            json=request_data,
            headers=headers,
        )

        # Should return 404 because job doesn't exist, NOT because endpoint is disabled
        assert response.status_code == 404
        result = response.json()
        assert result["code"] == "JOB_NOT_FOUND"
        assert "550e8400-e29b-41d4-a716-446655440001" in result["job_id"]
        assert "This endpoint is not available" not in response.text

    async def test_get_workflow_allowed_when_dev_api_enabled_job_exists(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """Test GET /workflow allowed when dev API enabled - job exists (501 not implemented)."""
        # Since job management isn't implemented, we'll test with any job_id
        # The endpoint should return 501 regardless of whether the job exists
        headers = {"x-api-key": created_api_key.api_key}
        response = await client.get(
            "api/v2/workflows?job_id=550e8400-e29b-41d4-a716-446655440002",
            headers=headers,
        )

        assert response.status_code == 404
        result = response.json()
        assert result["code"] == "JOB_NOT_FOUND"
        assert "This endpoint is not available" not in response.text

    async def test_stop_workflow_allowed_when_dev_api_enabled_job_exists(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """Test POST /workflow/stop allowed when dev API enabled - job exists (501 not implemented)."""
        # Since job management isn't implemented, we'll test with any job_id
        # The endpoint should return 501 regardless of whether the job exists
        request_data = {"job_id": "550e8400-e29b-41d4-a716-446655440002"}

        headers = {"x-api-key": created_api_key.api_key}
        response = await client.post(
            "api/v2/workflows/stop",
            json=request_data,
            headers=headers,
        )

        assert response.status_code == 404
        result = response.json()
        assert result["code"] == "JOB_NOT_FOUND"
        assert "This endpoint is not available" not in response.text


class TestWorkflowStatus:
    """Test workflow status retrieval endpoints."""

    async def test_get_status_queued(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """Test GET /workflow returns 200 for a queued job."""
        job_id = uuid4()
        flow_id = uuid4()

        mock_job = MagicMock()
        mock_job.job_id = job_id
        mock_job.flow_id = flow_id
        mock_job.status = JobStatus.QUEUED
        mock_job.type = JobType.WORKFLOW
        mock_job.user_id = None
        mock_job.created_timestamp = datetime.now(timezone.utc)

        with patch("langflow.api.v2.workflow.get_job_service") as mock_get_job_service:
            mock_service = MagicMock()
            mock_service.get_job_by_job_id = AsyncMock(return_value=mock_job)
            mock_get_job_service.return_value = mock_service

            headers = {"x-api-key": created_api_key.api_key}
            response = await client.get(f"api/v2/workflows?job_id={job_id}", headers=headers)

            assert response.status_code == 200
            result = response.json()
            assert result["job_id"] == str(job_id)
            assert result["status"] == "queued"
            assert result["flow_id"] == str(flow_id)

    async def test_get_status_gives_a_naive_created_timestamp_a_utc_offset(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """SQLite returns created_timestamp without tzinfo; the poll must still say it is UTC."""
        mock_job = MagicMock()
        mock_job.job_id = uuid4()
        mock_job.flow_id = uuid4()
        mock_job.status = JobStatus.QUEUED
        mock_job.type = JobType.WORKFLOW
        mock_job.user_id = None
        mock_job.created_timestamp = datetime(2026, 12, 4, 13, 24, 59, 584217)  # noqa: DTZ001 - naive, as SQLite returns it

        with patch("langflow.api.v2.workflow.get_job_service") as mock_get_job_service:
            mock_service = MagicMock()
            mock_service.get_job_by_job_id = AsyncMock(return_value=mock_job)
            mock_get_job_service.return_value = mock_service

            response = await client.get(
                f"api/v2/workflows?job_id={mock_job.job_id}", headers={"x-api-key": created_api_key.api_key}
            )

        assert response.status_code == 200
        assert response.json()["created_timestamp"] == "2026-12-04T13:24:59.584217+00:00"

    async def test_job_not_found_is_top_level_and_keeps_a_detail_copy(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """Backend-only (the test client serves no frontend): documented top level, plus `detail` for old clients."""
        with patch("langflow.api.v2.workflow.get_job_service") as mock_get_job_service:
            mock_service = MagicMock()
            mock_service.get_job_by_job_id = AsyncMock(return_value=None)
            mock_get_job_service.return_value = mock_service

            response = await client.get(
                f"api/v2/workflows?job_id={uuid4()}", headers={"x-api-key": created_api_key.api_key}
            )

        assert response.status_code == 404
        body = response.json()
        assert body["code"] == "JOB_NOT_FOUND"
        assert {"error", "message"} <= body.keys()
        assert body["detail"]["code"] == "JOB_NOT_FOUND"

    async def test_other_api_404s_keep_the_detail_wrapper(self, client: AsyncClient):
        response = await client.get("api/v1/no-such-route")

        assert response.status_code == 404
        assert response.json() == {"detail": "Not Found"}

    async def test_get_status_not_found(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """Test GET /workflow returns 404 for a non-existent job."""
        job_id = uuid4()

        with patch("langflow.api.v2.workflow.get_job_service") as mock_get_job_service:
            mock_service = MagicMock()
            mock_service.get_job_by_job_id = AsyncMock(return_value=None)
            mock_get_job_service.return_value = mock_service

            headers = {"x-api-key": created_api_key.api_key}
            response = await client.get(f"api/v2/workflows?job_id={job_id}", headers=headers)

            assert response.status_code == 404
            result = response.json()
            assert result["code"] == "JOB_NOT_FOUND"

    async def test_get_status_failed(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """Test GET /workflow returns 500 for a failed job."""
        job_id = uuid4()

        mock_job = MagicMock()
        mock_job.job_id = job_id
        mock_job.status = JobStatus.FAILED
        mock_job.type = JobType.WORKFLOW
        mock_job.user_id = None
        # The FAILED branch now surfaces the durable Job.error additively under
        # ``error_detail``; give the mock a realistic serializable error blob.
        mock_job.error = {"type": "build_error", "error": "boom"}

        with patch("langflow.api.v2.workflow.get_job_service") as mock_get_job_service:
            mock_service = MagicMock()
            mock_service.get_job_by_job_id = AsyncMock(return_value=mock_job)
            mock_get_job_service.return_value = mock_service

            headers = {"x-api-key": created_api_key.api_key}
            response = await client.get(f"api/v2/workflows?job_id={job_id}", headers=headers)

            assert response.status_code == 500
            result = response.json()
            assert result["detail"]["code"] == "JOB_FAILED"
            assert result["detail"]["job_id"] == str(job_id)
            # Additive durable error blob; top-level error string unchanged.
            assert result["detail"]["error"] == "Job failed"
            assert result["detail"]["error_detail"] == {"type": "build_error", "error": "boom"}

    async def test_get_status_completed_reconstruction(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """Vertex-build fallback keeps the submitted session for a data-only result."""
        job_id = uuid4()

        flow_id = uuid4()
        mock_job = MagicMock()
        mock_job.job_id = job_id
        mock_job.flow_id = flow_id
        mock_job.status = JobStatus.COMPLETED
        mock_job.type = JobType.WORKFLOW
        mock_job.user_id = None
        mock_job.result = None
        mock_job.job_metadata = {"request": {"session_id": "submitted-session"}}

        with (
            patch("langflow.api.v2.workflow.get_job_service") as mock_get_job_service,
            patch("langflow.api.v2.workflow.get_flow_by_id_or_endpoint_name") as mock_get_flow,
            patch("langflow.api.v2.workflow.reconstruct_workflow_response_from_job_id") as mock_reconstruct,
        ):
            mock_service = MagicMock()
            mock_service.get_job_by_job_id = AsyncMock(return_value=mock_job)
            mock_get_job_service.return_value = mock_service

            mock_flow = MagicMock()
            mock_flow.id = flow_id
            mock_get_flow.return_value = mock_flow

            mock_reconstruct.return_value = WorkflowExecutionResponse(
                flow_id=str(flow_id),
                status=JobStatus.COMPLETED,
                outputs={},
                session_id=None,
            )

            headers = {"x-api-key": created_api_key.api_key}
            response = await client.get(f"api/v2/workflows?job_id={job_id}", headers=headers)

            assert response.status_code == 200
            result = response.json()
            assert result["status"] == "completed"
            assert result["session_id"] == "submitted-session"
            mock_reconstruct.assert_called_once()

    async def test_get_status_malformed_stored_output_falls_back_to_vertex_builds(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """A truthy but incomplete Job.result must not suppress valid vertex-build recovery."""
        job_id = uuid4()
        flow_id = uuid4()
        mock_job = MagicMock(
            job_id=job_id,
            flow_id=flow_id,
            status=JobStatus.COMPLETED,
            type=JobType.WORKFLOW,
            user_id=None,
            result={
                "outputs": [
                    {"component_id": 123, "type": "message", "status": "completed", "content": "ignored"},
                    {"component_id": [], "type": "message", "status": "completed", "content": "ignored"},
                ]
            },
            job_metadata={"request": {"session_id": "submitted-session"}},
        )

        with (
            patch("langflow.api.v2.workflow.get_job_service") as mock_get_job_service,
            patch("langflow.api.v2.workflow.get_flow_by_id_or_endpoint_name") as mock_get_flow,
            patch("langflow.api.v2.workflow.reconstruct_workflow_response_from_job_id") as mock_reconstruct,
        ):
            mock_service = MagicMock()
            mock_service.get_job_by_job_id = AsyncMock(return_value=mock_job)
            mock_get_job_service.return_value = mock_service

            mock_flow = MagicMock(id=flow_id)
            mock_get_flow.return_value = mock_flow
            mock_reconstruct.return_value = WorkflowExecutionResponse(
                flow_id=str(flow_id),
                status=JobStatus.COMPLETED,
                outputs={
                    "DataOutput-1": {
                        "type": "data",
                        "status": JobStatus.COMPLETED,
                        "content": {"ok": True},
                    }
                },
            )

            response = await client.get(
                f"api/v2/workflows?job_id={job_id}",
                headers={"x-api-key": created_api_key.api_key},
            )

        assert response.status_code == 200
        assert response.json()["outputs"] == {
            "DataOutput-1": {
                "type": "data",
                "status": "completed",
                "display_name": None,
                "content": {"ok": True},
                "metadata": None,
            }
        }
        assert response.json()["session_id"] == "submitted-session"
        mock_reconstruct.assert_awaited_once()

    async def test_get_status_timed_out(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """Test GET /workflow returns 408 for a timed out job."""
        job_id = uuid4()
        flow_id = uuid4()

        mock_job = MagicMock()
        mock_job.job_id = job_id
        mock_job.flow_id = flow_id
        mock_job.status = JobStatus.TIMED_OUT
        mock_job.type = JobType.WORKFLOW
        mock_job.user_id = None

        with patch("langflow.api.v2.workflow.get_job_service") as mock_get_job_service:
            mock_service = MagicMock()
            mock_service.get_job_by_job_id = AsyncMock(return_value=mock_job)
            mock_get_job_service.return_value = mock_service

            headers = {"x-api-key": created_api_key.api_key}
            # Add timeout to client.get to avoid hanging if something goes wrong
            response = await client.get(f"api/v2/workflows?job_id={job_id}", headers=headers)

            assert response.status_code == 408
            result = response.json()
            assert result["detail"]["code"] == "EXECUTION_TIMEOUT"
            assert result["detail"]["job_id"] == str(job_id)
            assert result["detail"]["flow_id"] == str(flow_id)


class TestWorkflowStop:
    """Test workflow stop endpoints."""

    async def test_stop_workflow_success(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """Test POST /workflow/stop cancels a running job."""
        job_id = str(uuid4())

        mock_job = MagicMock()
        mock_job.job_id = job_id
        mock_job.status = JobStatus.IN_PROGRESS
        mock_job.type = JobType.WORKFLOW
        mock_job.user_id = None
        mock_job.job_metadata = {"request": {"mode": "background"}}

        with (
            patch("langflow.api.v2.workflow.get_job_service") as mock_get_job_service,
            patch("langflow.api.v2.workflow.get_task_service") as mock_get_task_service,
            patch("langflow.api.v2.workflow.get_background_execution_service") as mock_get_bg_service,
        ):
            mock_job_service = MagicMock()
            mock_job_service.get_job_by_job_id = AsyncMock(return_value=mock_job)
            mock_job_service.update_job_status = AsyncMock()
            mock_get_job_service.return_value = mock_job_service

            # Durable stop: revoke the in-flight task, write the STOP signal, flip CANCELLED.
            mock_task_service = MagicMock()
            mock_task_service.revoke_task = AsyncMock(return_value=True)
            mock_get_task_service.return_value = mock_task_service
            mock_bg_service = MagicMock()
            mock_bg_service.stop_job = AsyncMock()
            mock_get_bg_service.return_value = mock_bg_service

            headers = {"x-api-key": created_api_key.api_key}
            response = await client.post("api/v2/workflows/stop", json={"job_id": job_id}, headers=headers)

            assert response.status_code == 200
            result = response.json()
            assert result["job_id"] == job_id
            assert "cancelled successfully" in result["message"]
            mock_task_service.revoke_task.assert_awaited_once_with(UUID(job_id))
            mock_bg_service.stop_job.assert_awaited_once()
            mock_job_service.update_job_status.assert_awaited_once_with(
                UUID(job_id), JobStatus.CANCELLED, finished_timestamp=True
            )

    async def test_stop_workflow_with_celery_task_service(
        self,
        client: AsyncClient,
        created_api_key,
        monkeypatch,
    ):
        """Celery mode must reach the stop signal and CANCELLED update (#14943).

        The other stop tests replace TaskService with an AsyncMock, which hides
        that CeleryBackend.revoke_task is synchronous.
        """
        job_id = uuid4()
        mock_job = MagicMock(
            job_id=job_id,
            status=JobStatus.IN_PROGRESS,
            type=JobType.WORKFLOW,
            user_id=None,
            job_metadata={"request": {"mode": "background"}},
        )
        celery_backend = MagicMock(name="CeleryBackend")
        celery_backend.revoke_task.return_value = True
        monkeypatch.setattr("langflow.services.task.service.CeleryBackend", lambda: celery_backend)
        task_service = TaskService(SimpleNamespace(settings=SimpleNamespace(celery_enabled=True)))

        with (
            patch("langflow.api.v2.workflow.get_job_service") as mock_get_job_service,
            patch("langflow.api.v2.workflow.get_task_service", return_value=task_service),
            patch("langflow.api.v2.workflow.get_background_execution_service") as mock_get_bg_service,
        ):
            mock_job_service = MagicMock()
            mock_job_service.get_job_by_job_id = AsyncMock(return_value=mock_job)
            mock_job_service.update_job_status = AsyncMock()
            mock_get_job_service.return_value = mock_job_service
            mock_bg_service = MagicMock()
            mock_bg_service.stop_job = AsyncMock()
            mock_get_bg_service.return_value = mock_bg_service

            response = await client.post(
                "api/v2/workflows/stop",
                json={"job_id": str(job_id)},
                headers={"x-api-key": created_api_key.api_key},
            )

        assert response.status_code == 200, response.text
        assert "cancelled successfully" in response.json()["message"]
        celery_backend.revoke_task.assert_called_once_with(str(job_id))
        mock_bg_service.stop_job.assert_awaited_once()
        mock_job_service.update_job_status.assert_awaited_once_with(
            job_id, JobStatus.CANCELLED, finished_timestamp=True
        )

    @pytest.mark.parametrize(
        ("job_metadata", "job_status", "expected_mode"),
        [
            ({"request": {"mode": "sync"}}, JobStatus.IN_PROGRESS, "sync"),
            ({"request": {"mode": "stream"}}, JobStatus.IN_PROGRESS, "stream"),
            (None, JobStatus.IN_PROGRESS, "unknown"),
            (None, JobStatus.CANCELLED, "unknown"),
            ({"request": {"mode": "sync"}}, JobStatus.COMPLETED, "sync"),
            ({"request": {"mode": "stream"}}, JobStatus.FAILED, "stream"),
            ({"request": {"mode": "sync"}}, JobStatus.TIMED_OUT, "sync"),
        ],
    )
    async def test_stop_workflow_rejects_non_background_jobs(
        self,
        client: AsyncClient,
        created_api_key,
        job_metadata,
        job_status,
        expected_mode,
    ):
        """Jobs not owned by the background executor must not report cancellation."""
        job_id = uuid4()
        mock_job = MagicMock(
            job_id=job_id,
            status=job_status,
            type=JobType.WORKFLOW,
            user_id=None,
            job_metadata=job_metadata,
        )

        with (
            patch("langflow.api.v2.workflow.get_job_service") as mock_get_job_service,
            patch("langflow.api.v2.workflow.get_task_service") as mock_get_task_service,
            patch("langflow.api.v2.workflow.get_background_execution_service") as mock_get_bg_service,
        ):
            mock_job_service = MagicMock()
            mock_job_service.get_job_by_job_id = AsyncMock(return_value=mock_job)
            mock_job_service.update_job_status = AsyncMock()
            mock_get_job_service.return_value = mock_job_service
            mock_task_service = MagicMock()
            mock_task_service.revoke_task = AsyncMock()
            mock_get_task_service.return_value = mock_task_service
            mock_bg_service = MagicMock()
            mock_bg_service.stop_job = AsyncMock()
            mock_get_bg_service.return_value = mock_bg_service

            response = await client.post(
                "api/v2/workflows/stop",
                json={"job_id": str(job_id)},
                headers={"x-api-key": created_api_key.api_key},
            )

        assert response.status_code == 409
        assert response.json()["detail"] == {
            "error": "Job cannot be stopped",
            "code": "JOB_NOT_CANCELLABLE",
            "message": "Only background workflow jobs can be stopped.",
            "job_id": str(job_id),
            "mode": expected_mode,
        }
        mock_task_service.revoke_task.assert_not_awaited()
        mock_bg_service.stop_job.assert_not_awaited()
        mock_job_service.update_job_status.assert_not_awaited()

    async def test_stop_workflow_not_found(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """Test POST /workflow/stop returns 404 for non-existent job."""
        job_id = str(uuid4())

        with patch("langflow.api.v2.workflow.get_job_service") as mock_get_job_service:
            mock_service = MagicMock()
            mock_service.get_job_by_job_id = AsyncMock(return_value=None)
            mock_get_job_service.return_value = mock_service

            headers = {"x-api-key": created_api_key.api_key}
            response = await client.post("api/v2/workflows/stop", json={"job_id": job_id}, headers=headers)

            assert response.status_code == 404
            result = response.json()
            assert result["code"] == "JOB_NOT_FOUND"

    async def test_stop_workflow_already_cancelled(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """Test POST /workflow/stop handles already cancelled jobs."""
        job_id = str(uuid4())

        mock_job = MagicMock()
        mock_job.job_id = job_id
        mock_job.status = JobStatus.CANCELLED
        mock_job.type = JobType.WORKFLOW
        mock_job.user_id = None
        mock_job.job_metadata = {"request": {"mode": "background"}}

        with patch("langflow.api.v2.workflow.get_job_service") as mock_get_job_service:
            mock_service = MagicMock()
            mock_service.get_job_by_job_id = AsyncMock(return_value=mock_job)
            mock_get_job_service.return_value = mock_service

            headers = {"x-api-key": created_api_key.api_key}
            response = await client.post("api/v2/workflows/stop", json={"job_id": job_id}, headers=headers)

            assert response.status_code == 200
            result = response.json()
            assert result["job_id"] == job_id
            assert "already cancelled" in result["message"]


@pytest.mark.security
class TestWorkflowIDORProtection:
    """Security regression tests for IDOR on workflow job endpoints.

    Covers GHSA-qfw4-cjhf-3g3q: background workflow jobs are queryable and
    cancellable cross-user unless an ownership check is enforced.
    """

    @pytest.mark.security
    async def test_get_workflow_status_forbidden_for_other_user_job(
        self,
        client: AsyncClient,
        created_api_key,
        created_user_two_api_key,
    ):
        """GET /api/v2/workflows returns 404 when the job belongs to a different user.

        GHSA-qfw4-cjhf-3g3q: job status must not be visible cross-user.
        Ownership is enforced at the SQL level — unauthorized access returns 404.
        """
        job_id = uuid4()
        other_user_id = created_user_two_api_key.user_id

        async with session_scope() as session:
            job = Job(
                job_id=job_id,
                flow_id=uuid4(),
                status=JobStatus.QUEUED,
                type=JobType.WORKFLOW,
                user_id=other_user_id,
            )
            session.add(job)
            await session.flush()

        try:
            headers = {"x-api-key": created_api_key.api_key}
            response = await client.get(f"api/v2/workflows?job_id={job_id}", headers=headers)

            assert response.status_code == 404
            result = response.json()
            assert result["code"] == "JOB_NOT_FOUND"
            assert result["job_id"] == str(job_id)
        finally:
            async with session_scope() as session:
                db_job = await session.get(Job, job_id)
                if db_job:
                    await session.delete(db_job)

    @pytest.mark.security
    async def test_get_workflow_status_allowed_for_own_job(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """GET /api/v2/workflows returns 200 when the job belongs to the requesting user."""
        job_id = uuid4()
        owner_user_id = created_api_key.user_id

        async with session_scope() as session:
            job = Job(
                job_id=job_id,
                flow_id=uuid4(),
                status=JobStatus.QUEUED,
                type=JobType.WORKFLOW,
                user_id=owner_user_id,
            )
            session.add(job)
            await session.flush()

        try:
            headers = {"x-api-key": created_api_key.api_key}
            response = await client.get(f"api/v2/workflows?job_id={job_id}", headers=headers)

            assert response.status_code == 200
            result = response.json()
            assert result["job_id"] == str(job_id)
        finally:
            async with session_scope() as session:
                db_job = await session.get(Job, job_id)
                if db_job:
                    await session.delete(db_job)

    @pytest.mark.security
    async def test_stop_workflow_forbidden_for_other_user_job(
        self,
        client: AsyncClient,
        created_api_key,
        created_user_two_api_key,
    ):
        """POST /api/v2/workflows/stop returns 404 when the job belongs to a different user.

        GHSA-qfw4-cjhf-3g3q: job cancellation must not be allowed cross-user.
        Ownership is enforced at the SQL level — unauthorized access returns 404.
        """
        job_id = uuid4()
        other_user_id = created_user_two_api_key.user_id

        async with session_scope() as session:
            job = Job(
                job_id=job_id,
                flow_id=uuid4(),
                status=JobStatus.IN_PROGRESS,
                type=JobType.WORKFLOW,
                user_id=other_user_id,
            )
            session.add(job)
            await session.flush()

        try:
            headers = {"x-api-key": created_api_key.api_key}
            response = await client.post(
                "api/v2/workflows/stop",
                json={"job_id": str(job_id)},
                headers=headers,
            )

            assert response.status_code == 404
            result = response.json()
            assert result["code"] == "JOB_NOT_FOUND"
            assert result["job_id"] == str(job_id)
        finally:
            async with session_scope() as session:
                db_job = await session.get(Job, job_id)
                if db_job:
                    await session.delete(db_job)

    @pytest.mark.security
    async def test_stop_workflow_allowed_for_own_job(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """POST /api/v2/workflows/stop succeeds when the job belongs to the requesting user."""
        job_id = uuid4()
        owner_user_id = created_api_key.user_id

        async with session_scope() as session:
            job = Job(
                job_id=job_id,
                flow_id=uuid4(),
                status=JobStatus.CANCELLED,
                type=JobType.WORKFLOW,
                user_id=owner_user_id,
                job_metadata={"request": {"mode": "background"}},
            )
            session.add(job)
            await session.flush()

        try:
            headers = {"x-api-key": created_api_key.api_key}
            response = await client.post(
                "api/v2/workflows/stop",
                json={"job_id": str(job_id)},
                headers=headers,
            )

            assert response.status_code == 200
        finally:
            async with session_scope() as session:
                db_job = await session.get(Job, job_id)
                if db_job:
                    await session.delete(db_job)

    @pytest.mark.security
    async def test_get_workflow_status_allowed_for_legacy_job_with_no_user_id(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """GET /api/v2/workflows does NOT block legacy jobs where user_id is NULL.

        Jobs created before the fix have user_id=None and must not be broken.
        """
        job_id = uuid4()

        async with session_scope() as session:
            job = Job(
                job_id=job_id,
                flow_id=uuid4(),
                status=JobStatus.QUEUED,
                type=JobType.WORKFLOW,
                user_id=None,
            )
            session.add(job)
            await session.flush()

        try:
            headers = {"x-api-key": created_api_key.api_key}
            response = await client.get(f"api/v2/workflows?job_id={job_id}", headers=headers)

            assert response.status_code == 200
            result = response.json()
            assert result["job_id"] == str(job_id)
        finally:
            async with session_scope() as session:
                db_job = await session.get(Job, job_id)
                if db_job:
                    await session.delete(db_job)

    @pytest.mark.security
    async def test_stop_workflow_allowed_for_legacy_job_with_no_user_id(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """POST /api/v2/workflows/stop does NOT block legacy jobs where user_id is NULL.

        Jobs created before the ownership fix have user_id=None and must not be
        broken by the ownership check (parity with the equivalent GET test).
        """
        job_id = uuid4()

        async with session_scope() as session:
            job = Job(
                job_id=job_id,
                flow_id=uuid4(),
                status=JobStatus.IN_PROGRESS,
                type=JobType.WORKFLOW,
                user_id=None,
                job_metadata={"request": {"mode": "background"}},
            )
            session.add(job)
            await session.flush()

        try:
            headers = {"x-api-key": created_api_key.api_key}
            # Patch the durable stop's side effects so the test exercises only the
            # ownership path against the real legacy row (user_id=None).
            with (
                patch("langflow.api.v2.workflow.get_task_service") as mock_get_task_service,
                patch("langflow.api.v2.workflow.get_background_execution_service") as mock_get_bg_service,
            ):
                mock_task_service = MagicMock()
                mock_task_service.revoke_task = AsyncMock(return_value=True)
                mock_get_task_service.return_value = mock_task_service
                mock_bg_service = MagicMock()
                mock_bg_service.stop_job = AsyncMock()
                mock_get_bg_service.return_value = mock_bg_service
                response = await client.post(
                    "api/v2/workflows/stop",
                    json={"job_id": str(job_id)},
                    headers=headers,
                )

            assert response.status_code == 200, (
                "Legacy jobs with user_id=None must not be blocked by the ownership check"
            )
            # The stop proceeded against the real legacy row (ownership did not block).
            mock_task_service.revoke_task.assert_awaited_once_with(job_id)
        finally:
            async with session_scope() as session:
                db_job = await session.get(Job, job_id)
                if db_job:
                    await session.delete(db_job)

    @pytest.mark.security
    async def test_stop_workflow_returns_404_for_non_workflow_job_type(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """POST /api/v2/workflows/stop returns 404 for non-WORKFLOW job types.

        Prevents stop endpoint from cancelling ingestion or evaluation jobs.
        """
        job_id = uuid4()

        async with session_scope() as session:
            job = Job(
                job_id=job_id,
                flow_id=uuid4(),
                status=JobStatus.IN_PROGRESS,
                type=JobType.INGESTION,
                user_id=None,
            )
            session.add(job)
            await session.flush()

        try:
            headers = {"x-api-key": created_api_key.api_key}
            response = await client.post(
                "api/v2/workflows/stop",
                json={"job_id": str(job_id)},
                headers=headers,
            )

            assert response.status_code == 404
            result = response.json()
            assert result["code"] == "JOB_NOT_FOUND"
        finally:
            async with session_scope() as session:
                db_job = await session.get(Job, job_id)
                if db_job:
                    await session.delete(db_job)

    @pytest.mark.security
    async def test_get_workflow_status_returns_404_for_non_workflow_job_type(
        self,
        client: AsyncClient,
        created_api_key,
    ):
        """GET /api/v2/workflows returns 404 for non-WORKFLOW job types.

        Prevents status endpoint from exposing ingestion or evaluation jobs.
        """
        job_id = uuid4()

        async with session_scope() as session:
            job = Job(
                job_id=job_id,
                flow_id=uuid4(),
                status=JobStatus.IN_PROGRESS,
                type=JobType.INGESTION,
                user_id=None,
            )
            session.add(job)
            await session.flush()

        try:
            headers = {"x-api-key": created_api_key.api_key}
            response = await client.get(f"api/v2/workflows?job_id={job_id}", headers=headers)

            assert response.status_code == 404
            result = response.json()
            assert result["code"] == "JOB_NOT_FOUND"
        finally:
            async with session_scope() as session:
                db_job = await session.get(Job, job_id)
                if db_job:
                    await session.delete(db_job)

    @pytest.mark.security
    async def test_background_job_stores_user_id_and_blocks_cross_user_access(
        self,
        client: AsyncClient,
        created_api_key,
        created_user_two_api_key,
    ):
        """End-to-end: POST /workflows (background=true) stores user_id and blocks cross-user GET.

        This test exercises the real create_job code path to catch regressions
        where user_id is not passed to create_job (causing user_id=NULL and
        bypassing the ownership check — the exact bug found in Postman).

        Steps:
          1. Alice creates a background job via the real endpoint (no mock on create_job)
          2. Bob queries the job_id returned — must get 404 (ownership enforced at SQL level)
        """
        flow_id = uuid4()
        job_id_str = None

        async with session_scope() as session:
            flow = Flow(
                id=flow_id,
                name="Alice End-to-End Flow",
                data={"nodes": [], "edges": []},
                user_id=created_api_key.user_id,
            )
            session.add(flow)
            await session.flush()

        try:
            # Mock only the task service to prevent real background execution
            with patch("langflow.api.v2.workflow_execution.get_task_service") as mock_task_svc:
                mock_task_service = MagicMock()
                mock_task_service.fire_and_forget_task = AsyncMock()
                mock_task_svc.return_value = mock_task_service

                alice_headers = {"x-api-key": created_api_key.api_key}
                response = await client.post(
                    "api/v2/workflows",
                    json={
                        "flow_id": str(flow_id),
                        "mode": "background",
                        "session_id": "idor-thread",
                    },
                    headers=alice_headers,
                )

            assert response.status_code in (200, 202), (
                f"Expected 200/202 from Alice's background job creation, got {response.status_code}: {response.text}"
            )
            job_id_str = response.json()["job_id"]

            # Bob queries Alice's job — must be 404 (ownership enforced at SQL level)
            bob_headers = {"x-api-key": created_user_two_api_key.api_key}
            response = await client.get(
                f"api/v2/workflows?job_id={job_id_str}",
                headers=bob_headers,
            )

            assert response.status_code == 404, (
                f"Expected 404 Not Found but got {response.status_code}. "
                "user_id is not being persisted in create_job — Bob can access Alice's job."
            )
            assert response.json()["code"] == "JOB_NOT_FOUND"

        finally:
            async with session_scope() as session:
                if job_id_str:
                    db_job = await session.get(Job, UUID(job_id_str))
                    if db_job:
                        await session.delete(db_job)
                db_flow = await session.get(Flow, flow_id)
                if db_flow:
                    await session.delete(db_flow)


class TestValidateOutputIds:
    """``output_ids`` is validated against the flow's outputs BEFORE the flow runs.

    The validator only ever sees the terminal node ids (known after graph build,
    before execution), so a bad id is rejected with 422 without spending any
    compute. This is the pure-function contract; the route places the call before
    execution.
    """

    def test_no_selection_is_a_noop(self):
        from langflow.api.v2.workflow_validation import _validate_output_ids

        # None and empty both mean "no selection" -> never raises.
        _validate_output_ids(None, ["ChatOutput-a"])
        _validate_output_ids([], ["ChatOutput-a"])

    def test_all_known_ids_pass(self):
        from langflow.api.v2.workflow_validation import _validate_output_ids

        _validate_output_ids(["ChatOutput-a"], ["ChatOutput-a", "ChatOutput-b"])

    def test_unknown_id_raises_422_listing_available(self):
        from fastapi import HTTPException
        from langflow.api.v2.workflow_validation import _validate_output_ids

        with pytest.raises(HTTPException) as exc:
            _validate_output_ids(["ChatOutput-z"], ["ChatOutput-a", "ChatOutput-b"])
        assert exc.value.status_code == 422
        detail = exc.value.detail
        assert "ChatOutput-z" in str(detail)
        assert detail["available"] == ["ChatOutput-a", "ChatOutput-b"]


class TestWorkflowErrorSanitization:
    """Internal exception text must not leak into client error bodies (I3).

    Each handler logs the full exception server-side and returns a generic,
    code-tagged message. ``SENTINEL`` stands in for a DSN / driver / stack
    string that must never reach the client.
    """

    SENTINEL = "internal-detail-xyzzy-must-not-leak"

    async def test_execute_workflow_db_error_is_generic(self, client: AsyncClient, created_api_key):
        with patch("langflow.api.v2.workflow.get_flow_by_id_or_endpoint_name") as mock_get_flow:
            mock_get_flow.side_effect = OperationalError("SELECT 1", {}, Exception(self.SENTINEL))
            headers = {"x-api-key": created_api_key.api_key}
            response = await client.post("api/v2/workflows", json={"flow_id": str(uuid4())}, headers=headers)
        assert response.status_code == 503
        result = response.json()
        assert result["detail"]["code"] == "DATABASE_ERROR"
        assert result["detail"]["message"] == "Failed to fetch flow. Please try again."
        assert self.SENTINEL not in str(result)

    async def test_execute_workflow_unexpected_error_is_generic(self, client: AsyncClient, created_api_key):
        with patch("langflow.api.v2.workflow.get_flow_by_id_or_endpoint_name") as mock_get_flow:
            mock_get_flow.side_effect = ValueError(self.SENTINEL)
            headers = {"x-api-key": created_api_key.api_key}
            response = await client.post("api/v2/workflows", json={"flow_id": str(uuid4())}, headers=headers)
        assert response.status_code == 500
        result = response.json()
        assert result["detail"]["code"] == "INTERNAL_SERVER_ERROR"
        assert result["detail"]["message"] == "An unexpected error occurred."
        assert self.SENTINEL not in str(result)

    async def test_get_status_db_error_is_generic(self, client: AsyncClient, created_api_key):
        with patch("langflow.api.v2.workflow.get_job_service") as mock_get_job_service:
            mock_service = MagicMock()
            mock_service.get_job_by_job_id = AsyncMock(side_effect=RuntimeError(self.SENTINEL))
            mock_get_job_service.return_value = mock_service
            headers = {"x-api-key": created_api_key.api_key}
            response = await client.get(f"api/v2/workflows?job_id={uuid4()}", headers=headers)
        assert response.status_code == 500
        result = response.json()
        assert result["detail"]["code"] == "INTERNAL_SERVER_ERROR"
        assert result["detail"]["message"] == "Failed to retrieve job. Please try again."
        assert self.SENTINEL not in str(result)

    async def test_stop_workflow_db_error_is_generic(self, client: AsyncClient, created_api_key):
        with patch("langflow.api.v2.workflow.get_job_service") as mock_get_job_service:
            mock_service = MagicMock()
            mock_service.get_job_by_job_id = AsyncMock(side_effect=RuntimeError(self.SENTINEL))
            mock_get_job_service.return_value = mock_service
            headers = {"x-api-key": created_api_key.api_key}
            response = await client.post("api/v2/workflows/stop", json={"job_id": str(uuid4())}, headers=headers)
        assert response.status_code == 500
        result = response.json()
        assert result["detail"]["code"] == "INTERNAL_SERVER_ERROR"
        assert result["detail"]["message"] == "Failed to retrieve job status. Please try again."
        assert self.SENTINEL not in str(result)


class TestBackendOnlyNotFoundHandler:
    """The 404 handler create_app registers; the frontend's own handler replaces it when served."""

    @staticmethod
    def _request(path: str):
        from starlette.requests import Request

        return Request(
            {"type": "http", "method": "GET", "path": path, "root_path": "", "headers": [], "query_string": b""}
        )

    async def test_keeps_a_starlette_404_message(self):
        from langflow.main import backend_only_not_found_handler
        from starlette.exceptions import HTTPException as StarletteHTTPException

        response = await backend_only_not_found_handler(
            self._request("/api/v1/files/abc"), StarletteHTTPException(404, detail="File abc not found")
        )

        assert json.loads(response.body) == {"detail": "File abc not found"}

    async def test_leaves_a_dict_detail_outside_the_workflow_api_wrapped(self):
        from fastapi import HTTPException
        from langflow.main import backend_only_not_found_handler

        detail = {"code": "SOMETHING_ELSE", "message": "m"}
        response = await backend_only_not_found_handler(
            self._request("/api/v1/other"), HTTPException(404, detail=detail)
        )

        assert json.loads(response.body) == {"detail": detail}

    async def test_route_not_found_says_not_found(self):
        from langflow.main import backend_only_not_found_handler

        response = await backend_only_not_found_handler(self._request("/api/v2/workflows/x/y"), LookupError())

        assert json.loads(response.body) == {"detail": "Not Found"}
