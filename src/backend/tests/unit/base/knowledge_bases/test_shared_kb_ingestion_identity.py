"""Ingestion into a shared knowledge base must follow the knowledge base owner.

Remote backends name their storage from the owner id plus the knowledge base
name, so the ``user_id`` handed to ``create_backend`` decides where chunks land.
When an authorization plugin lets a collaborator ingest into another user's
knowledge base, the routes resolve the owner through ``_guard_kb_action``; these
tests pin that storage routing, the knowledge base row, and rollback cleanup
follow that owner, while embedding credentials and the ingestion source stay
with the collaborator who started the run.
"""

from __future__ import annotations

import logging
import uuid
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import structlog
from langflow.api.utils import knowledge_base_service
from langflow.api.utils.kb_helpers import KBIngestionHelper
from lfx.base.knowledge_bases.backends.base import METADATA_KEY_JOB_ID

if TYPE_CHECKING:
    from httpx import AsyncClient

KB_NAME = "shared_kb"
OWNER_CONFIG = {"url_variable": "OPENSEARCH_URL"}
MODEL = {"name": "text-embedding-3-small", "provider": "OpenAI"}


@pytest.fixture
def cross_user_grant():
    """An authorization plugin that shares every knowledge base with the actor."""
    authz = MagicMock()
    authz.supports_cross_user_fetch = AsyncMock(return_value=True)
    authz.is_enabled = AsyncMock(return_value=True)
    authz.enforce = AsyncMock(return_value=True)
    authz.acquire_identity_mutation_lock = AsyncMock()
    with (
        patch("langflow.services.deps.get_authorization_service", return_value=authz),
        patch("langflow.api.v1.knowledge_bases.ensure_knowledge_base_permission", new=AsyncMock()),
    ):
        yield authz


@pytest.fixture
async def owners_kb(user_two):
    """``user_two`` owns an OpenSearch knowledge base the actor has no row for."""
    return await knowledge_base_service.create_record(
        user_id=user_two.id,
        name=KB_NAME,
        model_selection=MODEL,
        backend_type="opensearch",
        backend_config=OWNER_CONFIG,
    )


@pytest.fixture
def task_service():
    ts = MagicMock()
    ts.fire_and_forget_task = AsyncMock()
    with (
        patch("langflow.api.v1.knowledge_bases.get_task_service", return_value=ts),
        patch("langflow.api.v1.knowledge_bases.get_job_service", return_value=AsyncMock()),
    ):
        yield ts


def _fake_backend() -> MagicMock:
    backend = MagicMock()
    backend.add_documents = AsyncMock()
    backend.get_documents_by_ids = AsyncMock(return_value=[])
    backend.ensure_ready = AsyncMock()
    backend.storage_size_bytes = AsyncMock(return_value=1234)
    backend.teardown = AsyncMock()
    backend.missing_data_error = AsyncMock(return_value=None)
    backend.delete_collection = AsyncMock()
    return backend


async def _run_dispatched_ingestion(
    task_service: MagicMock,
    *,
    add_documents_error: Exception | None = None,
    metrics_error: Exception | None = None,
    size_error: Exception | None = None,
    metrics_result: dict[str, int] | None = None,
):
    """Run the ``perform_ingestion`` call a route dispatched, with storage mocked out."""
    dispatched = dict(task_service.fire_and_forget_task.await_args.kwargs)
    run = dispatched.pop("run_coro_func")
    dispatched.pop("job_id")
    backend = _fake_backend()
    backend.storage_size_bytes.side_effect = size_error
    if add_documents_error is not None:
        backend.add_documents.side_effect = add_documents_error

    async def update_metrics(scratch, _backend):
        """Simulate a complete remote metric refresh or its independent failure."""
        if metrics_error is not None:
            raise metrics_error
        scratch.update(metrics_result or {})

    with (
        patch(
            "langflow.services.knowledge_base_storage.runtime.create_backend", return_value=backend
        ) as create_backend,
        patch(
            "langflow.api.utils.kb_helpers.KBIngestionHelper.build_embeddings", new=AsyncMock(return_value=MagicMock())
        ) as build_embeddings,
        patch(
            "langflow.api.utils.kb_helpers.KBIngestionHelper.cleanup_chroma_chunks_by_job", new=AsyncMock()
        ) as cleanup,
        patch(
            "langflow.api.utils.kb_helpers.KBAnalysisHelper.update_text_metrics_via_backend",
            new=AsyncMock(side_effect=update_metrics),
        ),
        patch(
            "langflow.api.utils.ingestion_run_service.create_run", new=AsyncMock(return_value=uuid.uuid4())
        ) as run_row,
        patch("langflow.api.utils.ingestion_run_service.mark_running", new=AsyncMock()),
        patch("langflow.api.utils.ingestion_run_service.finalize_run", new=AsyncMock()),
    ):
        if add_documents_error is None:
            await run(**dispatched)
        else:
            with pytest.raises(type(add_documents_error)):
                await run(**dispatched)
    return SimpleNamespace(
        create_backend=create_backend,
        build_embeddings=build_embeddings,
        cleanup=cleanup,
        run_row=run_row,
        dispatched=dispatched,
    )


def _assert_routed_to_owner(result: SimpleNamespace, *, owner, actor, owners_kb) -> None:
    result.create_backend.assert_called_once()
    assert result.create_backend.call_args.kwargs["backend_type"] == "opensearch"
    assert result.create_backend.call_args.kwargs["backend_config"] == OWNER_CONFIG
    assert result.create_backend.call_args.kwargs["user_id"] == owner.id
    assert result.run_row.await_args.kwargs["kb_id"] == owners_kb.id
    # The collaborator's own model credentials pay for the embeddings.
    assert result.build_embeddings.await_args.args[2].id == actor.id


async def test_run_history_follows_the_shared_kb_read_permission(
    client, logged_in_headers, active_user, owners_kb, cross_user_grant
):
    from langflow.services.database.models.jobs.model import Job, JobStatus, JobType
    from langflow.services.deps import session_scope

    run_id = uuid.uuid4()
    async with session_scope() as session:
        session.add(
            Job(
                job_id=run_id,
                flow_id=run_id,
                type=JobType.INGESTION,
                status=JobStatus.COMPLETED,
                user_id=active_user.id,
                asset_id=owners_kb.id,
                asset_type="knowledge_base",
                job_metadata={"kb_name": KB_NAME},
            )
        )
        await session.commit()

    url = f"/api/v1/knowledge_bases/{KB_NAME}/runs"
    history = await client.get(url, headers=logged_in_headers)
    assert history.status_code == 200, history.text
    assert [row["id"] for row in history.json()["runs"]] == [str(run_id)]
    assert (await client.get(f"{url}/{run_id}", headers=logged_in_headers)).status_code == 200

    cross_user_grant.enforce.return_value = False
    assert (await client.get(url, headers=logged_in_headers)).status_code == 404
    assert (await client.get(f"{url}/{run_id}", headers=logged_in_headers)).status_code == 404


@pytest.mark.usefixtures("cross_user_grant")
async def test_file_ingest_writes_to_the_owners_storage(
    client: AsyncClient, logged_in_headers, active_user, user_two, owners_kb, task_service
):
    response = await client.post(
        f"api/v1/knowledge_bases/{KB_NAME}/ingest",
        headers=logged_in_headers,
        files={"files": ("notes.txt", b"shared knowledge base content", "text/plain")},
        data={"source_name": "notes", "chunk_size": "100", "chunk_overlap": "0"},
    )
    assert response.status_code == 200, response.text

    result = await _run_dispatched_ingestion(task_service)

    _assert_routed_to_owner(result, owner=user_two, actor=active_user, owners_kb=owners_kb)
    updated = await knowledge_base_service.get_by_user_and_name(user_two.id, KB_NAME)
    assert updated.size_bytes == 1234


@pytest.mark.usefixtures("cross_user_grant")
async def test_file_ingest_rollback_cleans_the_owners_storage(
    client: AsyncClient, logged_in_headers, user_two, owners_kb, task_service
):
    response = await client.post(
        f"api/v1/knowledge_bases/{KB_NAME}/ingest",
        headers=logged_in_headers,
        files={"files": ("notes.txt", b"shared knowledge base content", "text/plain")},
        data={"source_name": "notes", "chunk_size": "100", "chunk_overlap": "0"},
    )
    assert response.status_code == 200, response.text

    result = await _run_dispatched_ingestion(task_service, add_documents_error=RuntimeError("write failed"))

    result.cleanup.assert_awaited_once()
    assert result.cleanup.await_args.kwargs["user_id"] == user_two.id
    assert result.cleanup.await_args.kwargs["backend_type"] == "opensearch"
    assert result.cleanup.await_args.kwargs["backend_config"] == owners_kb.backend_config


@pytest.fixture
def folder_settings(tmp_path):
    allowed_root = tmp_path / "allowed"
    folder = allowed_root / "docs"
    folder.mkdir(parents=True)
    (folder / "readme.md").write_text("shared knowledge base content")
    settings = SimpleNamespace(
        settings=SimpleNamespace(kb_allowed_folder_roots=[str(allowed_root)], kb_folder_max_file_size_bytes=4096)
    )
    with patch("langflow.api.v1.knowledge_bases.get_settings_service", return_value=settings):
        yield folder


@pytest.mark.usefixtures("cross_user_grant")
async def test_folder_ingest_writes_to_the_owners_storage(
    client: AsyncClient, logged_in_headers, active_user, user_two, owners_kb, task_service, folder_settings
):
    response = await client.post(
        f"api/v1/knowledge_bases/{KB_NAME}/ingest/folder",
        headers=logged_in_headers,
        json={"path": str(folder_settings), "chunk_size": 500, "chunk_overlap": 0},
    )
    assert response.status_code == 200, response.text

    result = await _run_dispatched_ingestion(task_service)

    _assert_routed_to_owner(result, owner=user_two, actor=active_user, owners_kb=owners_kb)
    # The folder is read with the collaborator's access, not the owner's.
    assert result.dispatched["source"].user_id == active_user.id


@pytest.mark.usefixtures("cross_user_grant")
async def test_connector_ingest_writes_to_the_owners_storage(
    client: AsyncClient, logged_in_headers, active_user, user_two, owners_kb, task_service, folder_settings
):
    response = await client.post(
        f"api/v1/knowledge_bases/{KB_NAME}/ingest/connector",
        headers=logged_in_headers,
        json={"source_type": "folder", "source_config": {"path": str(folder_settings)}},
    )
    assert response.status_code == 200, response.text

    result = await _run_dispatched_ingestion(task_service)

    _assert_routed_to_owner(result, owner=user_two, actor=active_user, owners_kb=owners_kb)
    assert result.dispatched["source"].user_id == active_user.id


@pytest.mark.usefixtures("cross_user_grant")
async def test_cancel_cleans_the_owners_storage(client: AsyncClient, logged_in_headers, user_two, owners_kb):
    job = SimpleNamespace(job_id=uuid.uuid4(), status=SimpleNamespace(value="in_progress"))
    job_service = MagicMock()
    job_service.get_latest_jobs_by_asset_ids = AsyncMock(return_value={owners_kb.id: job})
    job_service.update_job_status = AsyncMock()
    task_service = MagicMock()
    task_service.revoke_task = AsyncMock(return_value=True)

    from langflow.services.deps import get_service
    from langflow.services.schema import ServiceType

    def service(service_type, default=None):
        if service_type == ServiceType.JOB_SERVICE:
            return job_service
        if service_type == ServiceType.TASK_SERVICE:
            return task_service
        return get_service(service_type, default)

    with (
        patch("langflow.services.deps.get_service", side_effect=service),
        patch(
            "langflow.api.v1.knowledge_bases.KBIngestionHelper.cleanup_chroma_chunks_by_job", new=AsyncMock()
        ) as cleanup,
    ):
        response = await client.post(f"api/v1/knowledge_bases/{KB_NAME}/cancel", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    cleanup.assert_awaited_once()
    assert cleanup.await_args.args[0] == job.job_id
    assert cleanup.await_args.kwargs["user_id"] == user_two.id
    assert cleanup.await_args.kwargs["backend_type"] == "opensearch"
    assert cleanup.await_args.kwargs["backend_config"] == OWNER_CONFIG


@pytest.mark.usefixtures("owners_kb")
async def test_cleanup_deletes_by_job_id_through_the_given_owner(user_two):
    job_id = uuid.uuid4()
    owner_id = user_two.id
    backend = MagicMock()
    backend.delete_by = AsyncMock()
    backend.teardown = AsyncMock()
    backend.missing_data_error = AsyncMock(return_value=None)
    backend.delete_collection = AsyncMock()
    with patch(
        "langflow.services.knowledge_base_storage.runtime.create_backend", return_value=backend
    ) as create_backend:
        await KBIngestionHelper.cleanup_chroma_chunks_by_job(
            job_id, None, KB_NAME, backend_type="opensearch", backend_config=OWNER_CONFIG, user_id=owner_id
        )
    assert create_backend.call_args.kwargs["user_id"] == owner_id
    backend.delete_by.assert_awaited_once_with({METADATA_KEY_JOB_ID: str(job_id)})


async def test_deleting_a_kb_cancels_a_collaborators_inflight_ingestion(
    client: AsyncClient, logged_in_headers, active_user, user_two
):
    """The owner deleting a knowledge base must stop ingestion a collaborator started.

    Otherwise the collaborator's run keeps writing into the deleted knowledge
    base's storage after its row is gone.
    """
    from langflow.services.database.models.jobs.model import JobStatus, JobType
    from langflow.services.deps import get_job_service

    record = await knowledge_base_service.create_record(
        user_id=active_user.id,
        name=KB_NAME,
        model_selection=MODEL,
        backend_type="opensearch",
        backend_config=OWNER_CONFIG,
    )
    job_service = get_job_service()
    job_id = uuid.uuid4()
    await job_service.create_job(
        job_id=job_id,
        flow_id=job_id,
        job_type=JobType.INGESTION,
        asset_id=record.id,
        asset_type="knowledge_base",
        user_id=user_two.id,
    )
    await job_service.update_job_status(job_id, JobStatus.IN_PROGRESS)

    with patch("langflow.services.knowledge_base_storage.runtime._raw_backend", return_value=_fake_backend()):
        response = await client.delete(f"api/v1/knowledge_bases/{KB_NAME}", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    job = await job_service.get_job_by_job_id(job_id)
    assert job.status == JobStatus.CANCELLED


@pytest.mark.parametrize("stage", ["lookup", "delete", "teardown"])
@pytest.mark.parametrize("error_type", [OSError, RuntimeError])
async def test_rollback_cleanup_failure_does_not_mask_ingestion_error(stage, error_type):
    """Fenced lookup and cleanup failures leave the original ingestion handler in control."""
    from langflow.services.knowledge_base_storage.runtime import StorageUnavailableError

    backend = _fake_backend()
    backend.delete_by = AsyncMock()
    lookup = AsyncMock(return_value=backend)
    if stage == "lookup":
        lookup.side_effect = (
            StorageUnavailableError("deleting") if error_type is OSError else error_type("lookup failed")
        )
    elif stage == "delete":
        backend.delete_by.side_effect = error_type("delete failed")
    else:
        backend.teardown.side_effect = error_type("close failed")
    with patch("langflow.api.utils.kb_helpers.backend_for_name", lookup):
        await KBIngestionHelper.cleanup_chroma_chunks_by_job(uuid.uuid4(), None, KB_NAME, user_id=uuid.uuid4())
    if stage == "lookup":
        backend.teardown.assert_not_awaited()
    else:
        backend.teardown.assert_awaited_once()


@pytest.mark.usefixtures("cross_user_grant", "owners_kb")
async def test_metrics_failure_does_not_rollback_successful_ingestion(
    client: AsyncClient, logged_in_headers, user_two, task_service
):
    response = await client.post(
        f"api/v1/knowledge_bases/{KB_NAME}/ingest",
        headers=logged_in_headers,
        files={"files": ("notes.txt", b"shared knowledge base content", "text/plain")},
        data={"source_name": "notes", "chunk_size": "100", "chunk_overlap": "0"},
    )
    assert response.status_code == 200, response.text
    result = await _run_dispatched_ingestion(task_service, metrics_error=RuntimeError("metrics unavailable"))
    result.cleanup.assert_not_awaited()
    updated = await knowledge_base_service.get_by_user_and_name(user_two.id, KB_NAME)
    assert updated.status == "ready"
    assert updated.size_bytes == 1234


@pytest.mark.usefixtures("cross_user_grant")
@pytest.mark.parametrize(("failure", "initial_chunks"), [("size", 0), ("size", 9), ("metrics", 9), ("both", 9)])
async def test_ingestion_persists_independent_measurements(
    client: AsyncClient, logged_in_headers, user_two, owners_kb, task_service, failure, initial_chunks
):
    """One unavailable remote measurement must preserve the other's cached aggregates."""
    initial_metrics = (initial_chunks, 41 if initial_chunks else 0, 64 if initial_chunks else 0)
    await knowledge_base_service.update_stats(
        owners_kb.id, chunks=initial_metrics[0], words=initial_metrics[1], characters=initial_metrics[2], size_bytes=777
    )
    response = await client.post(
        f"api/v1/knowledge_bases/{KB_NAME}/ingest",
        headers=logged_in_headers,
        files={"files": ("notes.txt", b"shared knowledge base content", "text/plain")},
        data={"source_name": "notes", "chunk_size": "100", "chunk_overlap": "0"},
    )
    assert response.status_code == 200, response.text
    result = await _run_dispatched_ingestion(
        task_service,
        metrics_error=RuntimeError("metrics unavailable") if failure in {"metrics", "both"} else None,
        size_error=RuntimeError("size unavailable") if failure in {"size", "both"} else None,
        metrics_result={"chunks": 5, "words": 17, "characters": 111},
    )
    result.cleanup.assert_not_awaited()
    updated = await knowledge_base_service.get_by_user_and_name(user_two.id, KB_NAME)
    assert updated.status == "ready"
    assert (updated.chunks, updated.words, updated.characters) == (
        (5, 17, 111) if failure == "size" else initial_metrics
    )
    assert knowledge_base_service.record_to_metadata_dict(updated)["status"] == "ready"
    assert updated.size_bytes == (1234 if failure == "metrics" else 777)
    assert updated.source_types == ["txt"]


@pytest.mark.usefixtures("cross_user_grant", "owners_kb")
@pytest.mark.parametrize("failure", ["metrics", "size", "database"])
async def test_warning_logging_does_not_rollback_successful_ingestion(
    client, logged_in_headers, task_service, monkeypatch, failure
):
    """Real warning formatting must preserve chunks after an aggregate refresh failure."""
    from langflow.api.utils import kb_helpers

    warning_logger = structlog.make_filtering_bound_logger(logging.WARNING)(structlog.ReturnLogger(), [], {})
    monkeypatch.setattr(kb_helpers, "logger", warning_logger)
    response = await client.post(
        f"api/v1/knowledge_bases/{KB_NAME}/ingest",
        headers=logged_in_headers,
        files={"files": ("notes.txt", b"shared knowledge base content", "text/plain")},
        data={"source_name": "notes", "chunk_size": "100", "chunk_overlap": "0"},
    )
    assert response.status_code == 200, response.text
    with patch(
        "langflow.api.utils.knowledge_base_service.update_stats",
        new=AsyncMock(side_effect=OSError("stats unavailable") if failure == "database" else None),
    ):
        result = await _run_dispatched_ingestion(
            task_service,
            metrics_error=RuntimeError("metrics unavailable") if failure == "metrics" else None,
            size_error=OSError("size unavailable") if failure == "size" else None,
        )
    result.cleanup.assert_not_awaited()
