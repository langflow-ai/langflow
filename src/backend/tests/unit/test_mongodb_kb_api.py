"""End-to-end tests for MongoDB Atlas knowledge bases and memory bases through the API.

These run the real app against a real Atlas Local container: create a KB through the
API, ingest through the guarded storage runtime, search, then delete through the API.
They skip unless ``LANGFLOW_TEST_MONGODB_ATLAS_URI`` is set (see test_mongodb_backend.py).
Numbers like (6.1) point to the MongoDB Atlas unhappy-path list in the plan.
"""

from __future__ import annotations

import contextlib
import os
import re
import uuid
from typing import TYPE_CHECKING

import pytest
from langflow.api.utils import knowledge_base_service

if TYPE_CHECKING:
    from httpx import AsyncClient

ATLAS_URI = os.getenv("LANGFLOW_TEST_MONGODB_ATLAS_URI", "")
needs_atlas = pytest.mark.skipif(not ATLAS_URI, reason="set LANGFLOW_TEST_MONGODB_ATLAS_URI to an Atlas Local URI")

_MODEL = {
    "id": "text-embedding-3-small",
    "name": "text-embedding-3-small",
    "provider": "OpenAI",
    "metadata": {"model_type": "embeddings"},
}


def _create_body(name: str, **overrides) -> dict:
    return {
        "name": name,
        "embedding_provider": "OpenAI",
        "embedding_model": "text-embedding-3-small",
        "model_selection": _MODEL,
        "backend_type": "mongodb",
        "backend_config": {},
        **overrides,
    }


@pytest.fixture
def atlas_env(client, monkeypatch):  # noqa: ARG001 — the app must exist before the env is read
    """Point the deployment's MongoDB Atlas variables at Atlas Local, in a throwaway database."""
    db_name = f"lf_api_{uuid.uuid4().hex[:10]}"
    monkeypatch.setenv("MONGODB_ATLAS_URI", ATLAS_URI)
    monkeypatch.setenv("MONGODB_ATLAS_DB_NAME", db_name)
    return db_name


async def _atlas_collections(db_name: str) -> list[str]:
    from pymongo import AsyncMongoClient

    client = AsyncMongoClient(ATLAS_URI)
    try:
        return await client[db_name].list_collection_names()
    finally:
        await client.close()


async def _drop(db_name: str) -> None:
    from pymongo import AsyncMongoClient

    client = AsyncMongoClient(ATLAS_URI)
    try:
        await client.drop_database(db_name)
    finally:
        await client.close()


class TestCreationAllowList:
    def test_api_accepts_mongodb(self):
        from langflow.schema.knowledge_base import CreateKnowledgeBaseRequest, TestBackendConnectionRequest

        assert CreateKnowledgeBaseRequest(**_create_body("kb")).backend_type == "mongodb"
        assert TestBackendConnectionRequest(backend_type="mongodb").backend_type == "mongodb"

    def test_astra_is_still_rejected(self):
        from langflow.schema.knowledge_base import CreateKnowledgeBaseRequest
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="mongodb"):  # the error lists mongodb among the choices now
            CreateKnowledgeBaseRequest(**_create_body("kb", backend_type="astra"))

    def test_memory_base_accepts_mongodb(self):  # 8.1
        from langflow.services.database.models.memory_base.model import MemoryBaseCreate

        assert MemoryBaseCreate(name="mb", flow_id=uuid.uuid4(), backend_type="mongodb").backend_type == "mongodb"

    def test_memory_base_error_lists_mongodb(self):
        from langflow.services.database.models.memory_base.model import MemoryBaseCreate
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="MongoDB Atlas"):
            MemoryBaseCreate(name="mb", flow_id=uuid.uuid4(), backend_type="astra")


@needs_atlas
class TestEndToEnd:
    async def test_create_ingest_search_delete(self, client: AsyncClient, logged_in_headers, active_user, atlas_env):
        from langchain_core.documents import Document
        from langchain_core.embeddings import DeterministicFakeEmbedding
        from langflow.api.utils.kb_helpers import KBIngestionHelper, backend_for_name

        try:
            # 1. Create through the API. The create gate runs test_connection against Atlas Local.
            response = await client.post(
                "api/v1/knowledge_bases", headers=logged_in_headers, json=_create_body("Mongo_KB")
            )
            assert response.status_code == 201, response.text
            assert response.json()["backend_type"] == "mongodb"
            record = await knowledge_base_service.get_by_user_and_name(active_user.id, "Mongo_KB")
            assert record.backend_type == "mongodb"
            assert await _atlas_collections(atlas_env) == []  # the index waits for the first upload

            # 2. Ingest through the guarded storage runtime, as the ingestion job does.
            embeddings = DeterministicFakeEmbedding(size=8)
            backend = await backend_for_name(active_user.id, "Mongo_KB", embedding_function=embeddings)
            docs = [
                Document(id=f"c{i}", page_content=t, metadata={"job_id": "job-1", "file_name": "f.txt"})
                for i, t in enumerate(["red apples", "blue sky", "green grass"])
            ]

            class _Jobs:
                async def get_job_by_job_id(self, _job_id):
                    return None

            try:
                result = await KBIngestionHelper.write_documents_to_backend(
                    documents=docs, backend=backend, task_job_id=uuid.uuid4(), job_service=_Jobs()
                )
                assert result.created == 3
                # 3. Search (after Atlas syncs the new chunks into the index) and count.
                import asyncio

                found = []
                for _ in range(120):
                    with contextlib.suppress(RuntimeError):  # "still indexing": the upload doesn't wait for that
                        found = await backend.similarity_search("blue sky", k=3, with_scores=True)
                    if len(found) == 3:
                        break
                    await asyncio.sleep(0.5)
                assert found[0][0].page_content == "blue sky"
                assert await backend.count() == 3
            finally:
                await backend.teardown()
            assert len(await _atlas_collections(atlas_env)) == 1

            # 4. Read it back the way the UI does: through the storage guard, which only lets async
            #    generators stream. The real Atlas run found plain readers made the KB look empty.
            response = await client.get("api/v1/knowledge_bases/Mongo_KB/chunks", headers=logged_in_headers)
            assert response.status_code == 200, response.text
            assert "blue sky" in response.text

            # 5. Delete through the API: the collection and its index go with it.
            response = await client.delete("api/v1/knowledge_bases/Mongo_KB", headers=logged_in_headers)
            assert response.status_code == 200, response.text
            assert await _atlas_collections(atlas_env) == []
        finally:
            await _drop(atlas_env)

    async def test_unreachable_cluster_refuses_create(self, client, logged_in_headers, active_user, monkeypatch):  # 6.1
        from lfx.base.knowledge_bases.backends import mongodb

        monkeypatch.setattr(mongodb, "SERVER_SELECTION_TIMEOUT_MS", 500)
        monkeypatch.setenv("MONGODB_ATLAS_URI", "mongodb://127.0.0.1:1/?directConnection=true")
        response = await client.post("api/v1/knowledge_bases", headers=logged_in_headers, json=_create_body("Dead_KB"))
        assert response.status_code == 422
        assert "Network Access" in response.text
        assert await knowledge_base_service.get_by_user_and_name(active_user.id, "Dead_KB") is None

    async def test_missing_uri_refuses_create(self, client, logged_in_headers, monkeypatch):  # 1.2
        monkeypatch.delenv("MONGODB_ATLAS_URI", raising=False)
        response = await client.post(
            "api/v1/knowledge_bases", headers=logged_in_headers, json=_create_body("No_URI_KB")
        )
        assert response.status_code == 422
        assert "MONGODB_ATLAS_URI" in response.text

    async def test_wrong_password_never_reaches_the_response(self, client, logged_in_headers, monkeypatch):  # 1.4, 6.3
        from pymongo.uri_parser import parse_uri

        parsed = parse_uri(ATLAS_URI)
        if not parsed["username"]:
            pytest.skip("Atlas Local container runs without auth")
        # The URI may hold the password URL-encoded, so replace whatever is between the user and the host.
        wrong_uri = re.sub(r"(?<=://)([^:/@]+):[^@]*@", r"\1:leaky-pass-42@", ATLAS_URI, count=1)
        assert "leaky-pass-42" in wrong_uri
        monkeypatch.setenv("MONGODB_ATLAS_URI", wrong_uri)
        response = await client.post("api/v1/knowledge_bases", headers=logged_in_headers, json=_create_body("Bad_KB"))
        assert response.status_code == 422
        assert "authentication failed" in response.text
        assert "leaky-pass-42" not in response.text

    @pytest.mark.usefixtures("atlas_env")
    async def test_test_connection_endpoint(self, client, logged_in_headers):
        response = await client.post(
            "api/v1/knowledge_bases/test-connection",
            headers=logged_in_headers,
            json={"backend_type": "mongodb", "backend_config": {}},
        )
        assert response.status_code == 200, response.text
        assert response.json()["ok"] is True

    @pytest.mark.usefixtures("atlas_env")
    async def test_memory_base_provisioning_on_mongodb(self, active_user):  # 8.1
        from langflow.services.memory_base.kb_path_helpers import initialize_kb

        await initialize_kb(
            kb_name="mb_kb",
            kb_username=active_user.username,
            user_id=active_user.id,
            backend_type="mongodb",
            backend_config={},
        )


class TestOldRows:
    async def test_existing_mongodb_rows_still_list(self, client, logged_in_headers, active_user):  # 5.4
        await knowledge_base_service.create_record(
            user_id=active_user.id,
            name="Old_Mongo_KB",
            model_selection=_MODEL,
            backend_type="mongodb",
            backend_config={},
        )
        response = await client.get("api/v1/knowledge_bases", headers=logged_in_headers)
        assert response.status_code == 200, response.text
        assert any(kb["backend_type"] == "mongodb" for kb in response.json())


class TestFailedIndex:
    """Atlas can fail an index after the upload has said it worked. No server needed: the index list is faked."""

    @pytest.mark.parametrize(
        ("index", "before", "after"),
        [
            ("FAILED", "ready", "failed"),
            ("FAILED", "ingesting", "ingesting"),  # that run sets its own result when it ends
            ("BUILDING", "ready", "ready"),
        ],
    )
    async def test_a_search_marks_the_kb_as_failed(
        self, client, logged_in_headers, active_user, monkeypatch, index, before, after
    ):
        from langchain_core.embeddings import DeterministicFakeEmbedding
        from langflow.services.database.models.knowledge_base import KnowledgeBaseStatus
        from langflow.services.knowledge_base_storage.runtime import backend_for_name
        from lfx.base.knowledge_bases.backends import mongodb

        async def indexes(_self):
            return [{"name": mongodb.INDEX_NAME, "status": index, "queryable": False}]

        monkeypatch.setenv("MONGODB_ATLAS_URI", "mongodb://db.example.com")
        monkeypatch.setattr(mongodb.MongoAtlasUriPolicy, "check", lambda *_: None)
        monkeypatch.setattr(mongodb.MongoAtlasIndexManager, "search_indexes", indexes)
        record = await knowledge_base_service.create_record(
            user_id=active_user.id, name="Broken_KB", model_selection=_MODEL, backend_type="mongodb", chunks=3
        )
        await knowledge_base_service.update_status(record.id, status=KnowledgeBaseStatus(before))
        backend = await backend_for_name(
            active_user.id, "Broken_KB", embedding_function=DeterministicFakeEmbedding(size=8)
        )
        try:
            with pytest.raises(RuntimeError, match=r"could not build|still indexing"):
                await backend.similarity_search("x", k=1)
        finally:
            await backend.teardown()

        row = await knowledge_base_service.get_by_id(record.id)
        assert row.status == after
        if after == "failed":
            shown = (await client.get("api/v1/knowledge_bases", headers=logged_in_headers)).json()
            kb = next(kb for kb in shown if kb["name"].replace(" ", "_") == "Broken_KB")
            assert kb["status"] == "failed"
            assert mongodb.INDEX_NAME in kb["failure_reason"]  # says which index to delete in Atlas

    @pytest.mark.parametrize(
        ("index_failure", "data_is_here", "after"),
        [
            (True, True, "ready"),
            (False, True, "failed"),  # a KB that failed for another reason stays failed
            (True, False, "failed"),  # no index because the chunks are on another cluster
        ],
    )
    @pytest.mark.usefixtures("client")
    async def test_a_search_that_works_again_clears_it(
        self, active_user, monkeypatch, index_failure, data_is_here, after
    ):
        from langchain_core.embeddings import DeterministicFakeEmbedding
        from langflow.services.database.models.knowledge_base import KnowledgeBaseStatus
        from langflow.services.knowledge_base_storage.runtime import backend_for_name
        from lfx.base.knowledge_bases.backends import mongodb
        from lfx.base.knowledge_bases.backends.base import MissingDataError

        async def repaired(_self):
            return {"type": "vector", "numDimensions": 8} if data_is_here else None

        async def gone(_self):
            msg = "the chunks are elsewhere"
            raise MissingDataError(msg)

        async def found(_self, *_args, **_kwargs):
            return []

        monkeypatch.setenv("MONGODB_ATLAS_URI", "mongodb://db.example.com")
        monkeypatch.setattr(mongodb.MongoAtlasUriPolicy, "check", lambda *_: None)
        monkeypatch.setattr(mongodb.MongoAtlasIndexManager, "queryable_vector_field", repaired)
        monkeypatch.setattr(mongodb.MongoAtlasVectorSearcher, "search", found)
        monkeypatch.setattr(mongodb.MongoAtlasBackend, "_ensure_data_is_here", gone)
        record = await knowledge_base_service.create_record(
            user_id=active_user.id, name="Repaired_KB", model_selection=_MODEL, backend_type="mongodb", chunks=3
        )
        reason = mongodb.INDEX_FAILED_MESSAGE if index_failure else "the embedding provider refused"
        await knowledge_base_service.update_status(record.id, status=KnowledgeBaseStatus.FAILED, failure_reason=reason)
        backend = await backend_for_name(
            active_user.id, "Repaired_KB", embedding_function=DeterministicFakeEmbedding(size=8)
        )
        try:
            with contextlib.nullcontext() if data_is_here else pytest.raises(MissingDataError):
                await backend.similarity_search("x", k=1)
        finally:
            await backend.teardown()
        row = await knowledge_base_service.get_by_id(record.id)
        assert (row.status, row.failure_reason) == (after, None if after == "ready" else reason)
