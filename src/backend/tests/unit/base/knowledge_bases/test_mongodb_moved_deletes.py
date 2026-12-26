"""Every delete of a MongoDB Atlas knowledge base after MONGODB_ATLAS_URI points to another cluster.

There the collection doesn't exist, so deleting does nothing and looks finished. Every delete asks
``runtime.check_data_is_here`` first. An erase, a partial delete and an admin's retry must fail. Deleting
a whole KB must go through, or it could never be removed, and warn.
No Atlas is needed: ``_Cluster`` stands in for the connected database.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langchain_core.documents import Document
from langflow.api.utils import knowledge_base_service
from langflow.api.utils.kb_helpers import KBIngestionHelper
from langflow.services.data_subjects.end_user_memory import _erase_from_store
from langflow.services.data_subjects.engine import run_request
from langflow.services.data_subjects.requests import approve, create_builder_request
from langflow.services.database.models.data_subject_request import (
    DataSubjectRequest,
    DataSubjectRequestSource,
    DataSubjectRequestStatus,
)
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.folder.model import Folder
from langflow.services.database.models.knowledge_base.model import KnowledgeBaseRecord
from langflow.services.database.models.memory_base.model import MemoryBase, MemoryBaseSession
from langflow.services.database.models.message.model import MessageTable
from langflow.services.database.models.user.model import User
from langflow.services.deps import session_scope
from langflow.services.knowledge_base_storage import runtime
from langflow.services.knowledge_base_storage.runtime import backend_for_record
from lfx.base.knowledge_bases.backends import BaseVectorStoreBackend, IngestedDocument, get_backend_class
from lfx.base.knowledge_bases.backends.base import BackendConfigurationError
from lfx.base.knowledge_bases.backends.mongodb import MongoAtlasBackend
from lfx.log.logger import logger
from pymongo.errors import AutoReconnect, OperationFailure

from tests.unit.services.data_subjects._seed import create_user

DONE, ERASING = DataSubjectRequestStatus.DONE.value, DataSubjectRequestStatus.ERASING.value


class _Cluster:
    """The connected database. ``has_data`` is False once the connection moved."""

    def __init__(self) -> None:
        self.has_data = False
        self.dropped = 0
        self.chunks: dict[str, dict] = {}
        self.cut_off = False
        self.write_error: Exception | None = None

    async def list_collection_names(self, **_options):
        return ["the KB's collection"] if self.has_data else []

    async def bulk_write(self, writes, **_options):
        if self.cut_off:  # the server stops while Atlas is storing the chunks
            raise asyncio.CancelledError
        if self.write_error:
            raise self.write_error
        for write in writes:
            self.chunks[write._filter["_id"]] = write._doc
        return SimpleNamespace(upserted_count=len(writes))

    async def find_one(self, _query, _projection=None, **_options):
        return next(iter(self.chunks.values()), None)

    async def delete_many(self, query):
        def matches(chunk) -> bool:
            return all(chunk["metadata"].get(k.removeprefix("metadata.")) == v["$eq"] for k, v in query.items())

        self.chunks = {i: chunk for i, chunk in self.chunks.items() if not matches(chunk)}

    async def count_documents(self, _query):
        return len(self.chunks)

    async def drop_search_index(self, _name):
        return None

    async def drop(self):
        self.dropped += self.has_data


@pytest.fixture
def cluster(client, monkeypatch):  # noqa: ARG001 -- initialize application services
    found = _Cluster()

    async def ready(_self):
        return None

    async def create_collection(_self, _dimension):
        found.has_data = True

    monkeypatch.setattr(MongoAtlasBackend, "ensure_ready", ready)
    monkeypatch.setattr(MongoAtlasBackend, "ensure_index", create_collection)
    monkeypatch.setattr(MongoAtlasBackend, "_database", lambda _self: found)
    monkeypatch.setattr(MongoAtlasBackend, "_collection", lambda _self: found)
    return found


@pytest.fixture
def warnings(monkeypatch):
    seen = AsyncMock()
    monkeypatch.setattr(logger, "awarning", seen)
    return seen


def _moved_warnings(warnings) -> list:
    return [call for call in warnings.await_args_list if "the connected store doesn't have them" in str(call.args[0])]


async def _seed(user_id, *, chunks: int = 12, memory: bool = False, state: str = "ready"):
    """An Atlas KB with chunks on record and, with ``memory``, the project, flow and Memory Base over it."""
    name = f"atlas_{uuid4().hex[:6]}"
    async with session_scope() as session:
        kb = KnowledgeBaseRecord(name=name, user_id=user_id, backend_type="mongodb", chunks=chunks, storage_state=state)
        session.add(kb)
        folder = flow = mb = None
        if memory:
            folder = Folder(name=name, user_id=user_id)
            session.add(folder)
            await session.flush()
            flow = Flow(name=name, user_id=user_id, folder_id=folder.id)
            session.add(flow)
            await session.flush()
            mb = MemoryBase(name=name, kb_name=name, flow_id=flow.id, user_id=user_id)
            session.add(mb)
        await session.flush()
        return kb.id, name, folder and folder.id, flow and flow.id, mb and mb.id


async def _state(kb_id) -> str | None:
    row = await knowledge_base_service.get_by_id(kb_id)
    return row and row.storage_state


async def _request_erase(uid, admin):
    async with session_scope() as session:
        request, _ = await create_builder_request(
            session, subject=await session.get(User, uid), requested_by=admin, source=DataSubjectRequestSource.ADMIN
        )
        await approve(session, request, admin)
        return request.id


async def _upload(kb_id, count: int = 3, backend=None, job_id: str = "j") -> None:
    """One batch through the guarded backend, as every upload path writes it."""
    backend = backend or await backend_for_record(await knowledge_base_service.get_by_id(kb_id))
    docs = [IngestedDocument(f"text {i}", {"job_id": job_id}, [0.1] * 8, id=f"c{i}") for i in range(count)]
    await backend.add_embedded_documents(docs)


async def _chunks_on_record(kb_id) -> int:
    return (await knowledge_base_service.get_by_id(kb_id)).chunks


@pytest.mark.parametrize("memory", [False, True])
async def test_an_account_erase_stays_open_until_the_data_is_reachable(cluster, memory):
    uid = await create_user(f"moved-{uuid4().hex[:6]}")
    admin = await create_user(f"moved-admin-{uuid4().hex[:6]}", superuser=True)
    kb_id, *_ = await _seed(uid, memory=memory)
    request_id = await _request_erase(uid, admin)

    assert await run_request(request_id) == ERASING
    assert await _state(kb_id) == "deleting"  # the row still says where the chunks are
    async with session_scope() as session:
        assert await session.get(User, uid) is not None
        request = await session.get(DataSubjectRequest, request_id)
        assert request.error["code"] == "MissingDataError"
        past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        request.error = {**request.error, "retry_at": past}
        session.add(request)

    cluster.has_data = True  # the operator points MONGODB_ATLAS_URI back
    assert await run_request(request_id) == DONE
    assert cluster.dropped == 1
    assert await _state(kb_id) is None


@pytest.mark.usefixtures("cluster")
async def test_an_ordinary_delete_cannot_finish_an_open_account_erase(client, logged_in_headers_super_user):
    """It would remove the row that tells the erase that chunks are left, and the erase would report done."""
    uid = await create_user(f"moved-{uuid4().hex[:6]}")
    admin = await create_user(f"moved-admin-{uuid4().hex[:6]}", superuser=True)
    kb_id, *_ = await _seed(uid)
    request_id = await _request_erase(uid, admin)

    for _ in range(2):  # before the erase first tries, and while it waits
        with pytest.raises(runtime.StorageUnavailableError, match="being erased"):
            await knowledge_base_service.delete_record(kb_id)
        assert await _state(kb_id) is not None
        await run_request(request_id)

    # If the old cluster is gone for good, an admin says so, and the erase can finish.
    url = f"api/v1/knowledge-base-storage/pending-cleanup/{kb_id}/retry"
    body = {"expected_generation": 1, "data_is_gone": True}
    confirmed = await client.post(url, headers=logged_in_headers_super_user, json=body)
    assert confirmed.status_code == 200, confirmed.text
    async with session_scope() as session:
        request = await session.get(DataSubjectRequest, request_id)
        request.error = {**request.error, "retry_at": "2000-01-01T00:00:00+00:00"}
        session.add(request)
    assert await run_request(request_id) == DONE


@pytest.mark.parametrize("path", ["kb", "bulk", "memory", "flow", "flows", "project"])
async def test_other_deletes_go_through_and_warn(cluster, warnings, client, active_user, logged_in_headers, path):
    kb_id, name, folder_id, flow_id, mb_id = await _seed(
        active_user.id, memory=path in ("memory", "flow", "flows", "project")
    )
    url, body = {
        "kb": (f"knowledge_bases/{name}", None),
        "bulk": ("knowledge_bases", {"kb_names": [name]}),
        "memory": (f"memories/{mb_id}", None),
        "flow": (f"flows/{flow_id}", None),
        "flows": ("flows/", [str(flow_id)]),
        "project": (f"projects/{folder_id}", None),
    }[path]
    response = await client.request("DELETE", f"api/v1/{url}", headers=logged_in_headers, json=body)
    assert response.status_code < 300, response.text

    assert await _state(kb_id) is None
    assert cluster.dropped == 0
    (warning,) = _moved_warnings(warnings)
    assert name in warning.args
    assert 12 in warning.args


async def test_an_admin_retry_needs_a_confirmation(
    cluster, warnings, client, active_super_user, logged_in_headers_super_user
):
    """An account erase may be waiting for this KB, and finishing the retry would let it report done."""
    kb_id, *_ = await _seed(active_super_user.id, state="deleting")
    url = f"api/v1/knowledge-base-storage/pending-cleanup/{kb_id}/retry"
    refused = await client.post(url, headers=logged_in_headers_super_user, json={"expected_generation": 1})
    assert refused.status_code == 409
    assert "MONGODB_ATLAS_URI" in refused.json()["detail"]
    assert "data_is_gone" in refused.json()["detail"]
    assert await _state(kb_id) == "deleting"

    body = {"expected_generation": 1, "data_is_gone": True}
    confirmed = await client.post(url, headers=logged_in_headers_super_user, json=body)
    assert confirmed.status_code == 200, confirmed.text
    assert await _state(kb_id) is None
    assert cluster.dropped == 0
    assert len(_moved_warnings(warnings)) == 1


@pytest.mark.parametrize("where", [{"end_user_id": "u1"}, {"session_id": "s1"}, {"job_id": "j1"}])
async def test_a_partial_delete_fails(cluster, active_user, where):
    kb_id, *_ = await _seed(active_user.id)
    cluster.chunks["c0"] = {"metadata": where}
    backend = await backend_for_record(await knowledge_base_service.get_by_id(kb_id))
    with pytest.raises(BackendConfigurationError, match="MONGODB_ATLAS_URI and MONGODB_ATLAS_DB_NAME"):
        await backend.delete_by(where)
    assert cluster.chunks  # no delete was sent

    cluster.has_data = True
    await backend.delete_by(where)
    assert cluster.chunks == {}


@pytest.mark.usefixtures("cluster")
@pytest.mark.parametrize("path", ["chunks", "metadata/keys"])
async def test_reading_a_kb_says_what_to_check(client, active_user, logged_in_headers, path):
    _, name, *_ = await _seed(active_user.id)
    response = await client.get(f"api/v1/knowledge_bases/{name}/{path}", headers=logged_in_headers)
    assert response.status_code == 409
    assert "Check that MONGODB_ATLAS_URI" in response.json()["detail"]


@pytest.mark.usefixtures("cluster")
@pytest.mark.parametrize("bulk", [False, True])
async def test_deleting_a_chat_session_says_what_to_check(client, active_user, logged_in_headers, bulk):
    *_, flow_id, mb_id = await _seed(active_user.id, memory=True)
    async with session_scope() as session:
        session.add(MemoryBaseSession(memory_base_id=mb_id, session_id="s1", total_processed=1))
        message = MessageTable(sender="User", sender_name="User", session_id="s1", text="hi", flow_id=flow_id)
        session.add(message)
        await session.flush()
        message_id = message.id
    url, body = ("sessions", ["s1"]) if bulk else ("session/s1", None)
    response = await client.request("DELETE", f"api/v1/monitor/messages/{url}", headers=logged_in_headers, json=body)
    assert response.status_code == 409
    assert "Check that MONGODB_ATLAS_URI" in response.json()["detail"]
    async with session_scope() as session:
        assert await session.get(MessageTable, message_id) is not None  # kept, so the delete can be retried


async def test_an_end_user_erase_fails(cluster, active_user):  # noqa: ARG001
    kb_id, *_ = await _seed(active_user.id)
    with pytest.raises(BackendConfigurationError, match="none of them"):
        await _erase_from_store(await knowledge_base_service.get_by_id(kb_id), "u1")


@pytest.mark.parametrize("backend", ["sqlite", "postgres", "opensearch"])
def test_other_stores_never_report_missing_data(backend):
    """Their deletes pass the same check and behave as before it."""
    assert get_backend_class(backend).missing_data_error is BaseVectorStoreBackend.missing_data_error


def test_whole_store_deletes_only_happen_behind_the_check():
    """A new caller of ``delete_collection`` must go through ``delete_storage_for_record`` instead."""
    root = Path(runtime.__file__).parents[2]
    callers = {p.relative_to(root).as_posix() for p in root.rglob("*.py") if ".delete_collection()" in p.read_text()}
    # relocate-kb drops only a target that it created itself, over the connection it just used.
    assert callers == {"services/knowledge_base_storage/runtime.py", "api/utils/knowledge_base_relocation.py"}


@pytest.mark.parametrize(("has_data", "chunks"), [(True, 12), (False, 0)])
async def test_an_ordinary_delete_does_not_warn(cluster, warnings, active_user, has_data, chunks):
    cluster.has_data = has_data
    kb_id, *_ = await _seed(active_user.id, chunks=chunks)
    await knowledge_base_service.delete_record(kb_id)
    assert await _state(kb_id) is None
    assert _moved_warnings(warnings) == []


@pytest.mark.parametrize("cut_off", [True, False])
async def test_an_erase_sees_a_first_upload_that_never_finished(cluster, cut_off):
    """The full count is saved only when an upload ends, so a restart before that left it at 0."""
    uid = await create_user(f"cut-{uuid4().hex[:6]}")
    admin = await create_user(f"cut-admin-{uuid4().hex[:6]}", superuser=True)
    kb_id, *_ = await _seed(uid, chunks=0)
    cluster.cut_off = cut_off
    if cut_off:
        with pytest.raises(asyncio.CancelledError):
            await _upload(kb_id)
    else:
        await _upload(kb_id)
    assert await _chunks_on_record(kb_id) == 1  # not the real count, only "not empty"

    cluster.has_data = False  # MONGODB_ATLAS_URI now points to another cluster
    assert await run_request(await _request_erase(uid, admin)) == ERASING
    assert await _state(kb_id) == "deleting"


async def test_an_erase_of_a_kb_that_was_never_used_finishes(cluster):
    uid = await create_user(f"unused-{uuid4().hex[:6]}")
    admin = await create_user(f"unused-admin-{uuid4().hex[:6]}", superuser=True)
    kb_id, *_ = await _seed(uid, chunks=0)
    assert await run_request(await _request_erase(uid, admin)) == DONE
    assert await _state(kb_id) is None
    assert cluster.dropped == 0


async def test_an_upload_that_creates_nothing_leaves_the_count_at_zero(cluster, active_user, monkeypatch):
    async def refused(_self, _dimension):
        msg = "the cluster has no free index slot"
        raise RuntimeError(msg)

    monkeypatch.setattr(MongoAtlasBackend, "ensure_index", refused)
    kb_id, *_ = await _seed(active_user.id, chunks=0)
    with pytest.raises(RuntimeError, match="no free index slot"):
        await _upload(kb_id)
    assert await _chunks_on_record(kb_id) == 0
    assert cluster.chunks == {}


async def test_a_rolled_back_first_upload_clears_the_count(cluster, active_user):
    kb_id, name, *_ = await _seed(active_user.id, chunks=0)
    job_id = uuid4()
    await _upload(kb_id, job_id=str(job_id))
    await KBIngestionHelper.cleanup_chroma_chunks_by_job(uuid4(), None, name, user_id=active_user.id)
    assert len(cluster.chunks) == 3  # another job's rollback leaves them, and the count
    assert await _chunks_on_record(kb_id) == 3
    await KBIngestionHelper.cleanup_chroma_chunks_by_job(job_id, None, name, user_id=active_user.id)
    assert cluster.chunks == {}
    assert await _chunks_on_record(kb_id) == 0


async def test_later_uploads_keep_the_count(cluster, active_user):
    kb_id, *_ = await _seed(active_user.id, chunks=12)
    await _upload(kb_id)
    assert await _chunks_on_record(kb_id) == 12
    assert len(cluster.chunks) == 3


async def test_a_refused_first_write_leaves_the_count_at_zero(cluster, active_user):
    """Else this KB, which holds nothing, would look moved once the admin switches to a bigger cluster."""
    kb_id, *_ = await _seed(active_user.id, chunks=0)
    cluster.write_error = OperationFailure("over your space quota", 8000)
    with pytest.raises(BackendConfigurationError, match="storage is full"):
        await _upload(kb_id)
    assert await _chunks_on_record(kb_id) == 0


async def test_a_lost_connection_keeps_the_count(cluster, active_user):
    """Atlas may still apply that write, so the record must not say that the KB is empty."""
    kb_id, *_ = await _seed(active_user.id, chunks=0)
    cluster.write_error = AutoReconnect("connection reset by peer")
    with pytest.raises(AutoReconnect):
        await _upload(kb_id)
    assert await _chunks_on_record(kb_id) == 1


async def test_a_partial_delete_uses_the_count_on_record_now(cluster, active_user):
    kb_id, *_ = await _seed(active_user.id, chunks=0)
    early = await backend_for_record(await knowledge_base_service.get_by_id(kb_id))
    await _upload(kb_id)
    cluster.has_data = False
    with pytest.raises(BackendConfigurationError):
        await early.delete_by({"session_id": "s1"})


async def test_an_upload_still_counts_after_another_one_was_rolled_back(cluster, active_user):
    kb_id, name, *_ = await _seed(active_user.id, chunks=0)
    job_id = uuid4()
    await _upload(kb_id, job_id=str(job_id))
    second = await backend_for_record(await knowledge_base_service.get_by_id(kb_id))  # remembers a count
    await KBIngestionHelper.cleanup_chroma_chunks_by_job(job_id, None, name, user_id=active_user.id)
    assert await _chunks_on_record(kb_id) == 0
    await _upload(kb_id, backend=second)
    assert cluster.chunks
    assert await _chunks_on_record(kb_id) == 1


async def test_a_late_stats_refresh_does_not_hide_newer_chunks(cluster, active_user):  # noqa: ARG001
    kb_id, *_ = await _seed(active_user.id, chunks=0)
    await _upload(kb_id)
    await knowledge_base_service.update_stats(kb_id, chunks=0)  # counted before the upload, saved after it
    assert await _chunks_on_record(kb_id) == 3


async def test_a_stats_refresh_on_another_cluster_keeps_the_count(cluster, active_user):  # noqa: ARG001
    kb_id, *_ = await _seed(active_user.id)
    await knowledge_base_service.update_stats(kb_id, chunks=0)
    assert await _chunks_on_record(kb_id) == 12


async def test_an_upload_that_started_on_an_empty_kb_sees_chunks_added_meanwhile(cluster, active_user):
    """Its connection moved while it was embedding, so writing would start a second copy elsewhere."""
    kb_id, *_ = await _seed(active_user.id, chunks=0)
    seen = []

    class Embeddings:
        async def aembed_documents(self, texts):
            await _upload(kb_id)
            return [[0.1] * 8 for _ in texts]

    record = await knowledge_base_service.get_by_id(kb_id)
    backend = await backend_for_record(record, embedding_function=Embeddings())
    write = backend._target.add_embedded_documents

    async def spy(docs):
        seen.append(backend._target.recorded_chunks)
        return await write(docs)

    backend._target.add_embedded_documents = spy
    await backend.add_documents([Document(id="late", page_content="late", metadata={"job_id": "k"})])
    assert seen == [1]
    assert "late" in cluster.chunks


async def test_a_merge_counts_before_it_moves_chunks(cluster, active_user):
    kb_id, *_ = await _seed(active_user.id, chunks=0)
    backend = runtime._raw_backend(await knowledge_base_service.get_by_id(kb_id))
    backend._settings = SimpleNamespace(db_name="langflow")
    assert await backend._merger()._ensure_index(8) is True
    assert cluster.has_data
    assert await _chunks_on_record(kb_id) == 1
