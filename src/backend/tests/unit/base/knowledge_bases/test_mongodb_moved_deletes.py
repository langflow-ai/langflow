"""Every delete of a MongoDB Atlas knowledge base after MONGODB_ATLAS_URI points to another cluster.

There the collection doesn't exist, so dropping it does nothing and looks finished. An erase must
fail and stay open. Any other delete must go through, or the KB could never be removed, and warn.
No Atlas is needed: ``_Cluster`` stands in for the connected database.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langflow.api.utils import knowledge_base_service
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
from langflow.services.database.models.memory_base.model import MemoryBase
from langflow.services.database.models.user.model import User
from langflow.services.deps import session_scope
from langflow.services.knowledge_base_storage.cleanup import retry_pending_cleanup
from lfx.base.knowledge_bases.backends.mongodb import MongoAtlasBackend
from lfx.log.logger import logger

from tests.unit.services.data_subjects._seed import create_user

DONE, ERASING = DataSubjectRequestStatus.DONE.value, DataSubjectRequestStatus.ERASING.value


class _Cluster:
    """The connected database. ``has_data`` is False once the connection moved."""

    def __init__(self) -> None:
        self.has_data = False
        self.dropped = 0

    async def list_collection_names(self, **_options):
        return ["the KB's collection"] if self.has_data else []

    async def drop_search_index(self, _name):
        return None

    async def drop(self):
        self.dropped += self.has_data


@pytest.fixture
def cluster(client, monkeypatch):  # noqa: ARG001 -- initialize application services
    found = _Cluster()

    async def ready(_self):
        return None

    monkeypatch.setattr(MongoAtlasBackend, "ensure_ready", ready)
    monkeypatch.setattr(MongoAtlasBackend, "_database", lambda _self: found)
    monkeypatch.setattr(MongoAtlasBackend, "_collection", lambda _self: found)
    return found


@pytest.fixture
def warnings(monkeypatch):
    seen = AsyncMock()
    monkeypatch.setattr(logger, "awarning", seen)
    return seen


def _moved_warnings(warnings) -> list:
    return [call for call in warnings.await_args_list if "doesn't have its" in str(call.args[0])]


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


@pytest.mark.parametrize(("memory", "held"), [(False, "ready"), (True, "deleting")])
async def test_an_account_erase_stays_open_until_the_data_is_reachable(cluster, memory, held):
    uid = await create_user(f"moved-{uuid4().hex[:6]}")
    admin = await create_user(f"moved-admin-{uuid4().hex[:6]}", superuser=True)
    kb_id, *_ = await _seed(uid, memory=memory)
    async with session_scope() as session:
        request, _ = await create_builder_request(
            session, subject=await session.get(User, uid), requested_by=admin, source=DataSubjectRequestSource.ADMIN
        )
        await approve(session, request, admin)
        request_id = request.id

    assert await run_request(request_id) == ERASING
    assert await _state(kb_id) == held  # the row still says where the chunks are
    async with session_scope() as session:
        assert await session.get(User, uid) is not None
        request = await session.get(DataSubjectRequest, request_id)
        assert request.error["code"] == "BackendConfigurationError"
        past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        request.error = {**request.error, "retry_at": past}
        session.add(request)

    cluster.has_data = True  # the operator points MONGODB_ATLAS_URI back
    assert await run_request(request_id) == DONE
    assert cluster.dropped == 1
    assert await _state(kb_id) is None


@pytest.mark.parametrize("path", ["kb", "bulk", "memory", "flow", "flows", "project", "retry"])
async def test_other_deletes_go_through_and_warn(cluster, warnings, client, active_user, logged_in_headers, path):
    kb_id, name, folder_id, flow_id, mb_id = await _seed(
        active_user.id,
        memory=path in ("memory", "flow", "flows", "project"),
        state="deleting" if path == "retry" else "ready",
    )
    if path == "retry":
        assert await retry_pending_cleanup(kb_id, expected_generation=1)
    else:
        method, url, body = {
            "kb": ("DELETE", f"knowledge_bases/{name}", None),
            "bulk": ("DELETE", "knowledge_bases", {"kb_names": [name]}),
            "memory": ("DELETE", f"memories/{mb_id}", None),
            "flow": ("DELETE", f"flows/{flow_id}", None),
            "flows": ("DELETE", "flows/", [str(flow_id)]),
            "project": ("DELETE", f"projects/{folder_id}", None),
        }[path]
        response = await client.request(method, f"api/v1/{url}", headers=logged_in_headers, json=body)
        assert response.status_code < 300, response.text

    assert await _state(kb_id) is None
    assert cluster.dropped == 0
    (warning,) = _moved_warnings(warnings)
    assert name in warning.args
    assert 12 in warning.args


@pytest.mark.parametrize(("has_data", "chunks"), [(True, 12), (False, 0)])
async def test_an_ordinary_delete_does_not_warn(cluster, warnings, active_user, has_data, chunks):
    cluster.has_data = has_data
    kb_id, *_ = await _seed(active_user.id, chunks=chunks)
    await knowledge_base_service.delete_record(kb_id)
    assert await _state(kb_id) is None
    assert _moved_warnings(warnings) == []
