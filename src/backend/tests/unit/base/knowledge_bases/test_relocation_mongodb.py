"""relocate-kb to and from MongoDB Atlas.

The unit tests need nothing. The live ones run against a real Atlas Local container and
skip unless ``LANGFLOW_TEST_MONGODB_ATLAS_URI`` is set (see test_mongodb_backend.py). The
three-hop test also needs pgvector: ``LANGFLOW_RUN_PGVECTOR_INTEGRATION_TESTS=1`` and
``PGVECTOR_CONNECTION_STRING``. Numbers like (5.5) point to the MongoDB Atlas unhappy-path
list in the plan.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import uuid
from typing import TYPE_CHECKING

import pytest
from langflow.api.utils import knowledge_base_relocation as relocation
from langflow.api.utils import knowledge_base_service
from langflow.api.utils.knowledge_base_relocation import (
    KBRelocationResult,
    _metric_change,
    relocate_knowledge_bases,
    validate_relocation_target_config,
)
from langflow.services.deps import get_settings_service
from langflow.services.knowledge_base_storage.runtime import backend_for_record, delete_storage_for_record
from lfx.base.knowledge_bases.backends import BackendType, IngestedDocument, create_backend
from lfx.base.knowledge_bases.backends.mongodb import MongoAtlasBackend

if TYPE_CHECKING:
    from pathlib import Path

ATLAS_URI = os.getenv("LANGFLOW_TEST_MONGODB_ATLAS_URI", "")
DIM = 8
MODEL = {"name": "m", "provider": "p"}


# ---- unit: no server -----------------------------------------------------------


def test_a_shared_target_collection_is_refused():
    # Every KB would land in one collection, which would mix their chunks.
    with pytest.raises(ValueError, match="collection_name"):
        validate_relocation_target_config("mongodb", {"collection_name": "shared"})
    validate_relocation_target_config("mongodb", {"collection_name": ""})  # empty means "not set"
    validate_relocation_target_config("mongodb", {"similarity": "dotProduct"})


def test_the_sqlite_refusal_names_mongodb_as_a_target():
    with pytest.raises(ValueError, match="mongodb"):
        validate_relocation_target_config("sqlite", {})


def test_a_dropped_atlas_connection_counts_as_unreachable():
    from pymongo.errors import AutoReconnect, ServerSelectionTimeoutError

    assert issubclass(ServerSelectionTimeoutError, relocation._UNREACHABLE)
    assert issubclass(AutoReconnect, relocation._UNREACHABLE)


@pytest.mark.parametrize(
    ("similarity", "metric"), [("cosine", "cosine"), ("euclidean", "l2"), ("dotProduct", "inner_product")]
)
def test_mongodb_reports_its_similarity_as_the_shared_metric_name(similarity, metric):
    backend = MongoAtlasBackend("kb", backend_config={"similarity": similarity}, user_id=uuid.uuid4())
    assert backend.distance_metric == metric


class _Store:
    """A store that says its metric and streams fixed vectors, for the metric guard alone."""

    def __init__(self, backend_type: BackendType, metric: str, vectors: list[list[float]] | None = None):
        self.backend_type = backend_type
        self.metric = metric
        self.vectors = vectors or []

    async def get_distance_metric(self) -> str:
        return self.metric

    async def iter_documents(self, *, batch_size: int, include_embeddings: bool):  # noqa: ARG002
        yield [IngestedDocument(content="chunk", embedding=v) for v in self.vectors]


@pytest.mark.parametrize(
    ("source_metric", "target_metric", "similarity"),
    [("l2", "cosine", "euclidean"), ("inner_product", "cosine", "dotProduct"), ("cosine", "l2", "cosine")],
)
async def test_a_metric_change_onto_mongodb_says_which_similarity_avoids_it(source_metric, target_metric, similarity):
    result = KBRelocationResult(
        kb_id=uuid.uuid4(),
        kb_name="kb",
        owner="o",
        source_backend="sqlite",
        target_backend="mongodb",
        status="failed",
        source_count=2,
    )
    not_unit = [[2.0, 0.0], [0.0, 3.0]]  # rankings may change, so the move is refused
    source = _Store(BackendType.SQLITE, source_metric, not_unit)
    target = _Store(BackendType.MONGODB, target_metric)

    reason = await _metric_change(source, target, result, allow=False)

    assert result.code == "kb_metric_change"
    assert result.target_config == {"similarity": similarity}
    assert f'"similarity": "{similarity}"' in reason
    assert "--allow-metric-change" in reason


def test_the_command_help_names_mongodb_and_its_variables():
    from langflow.__main__ import app
    from typer.testing import CliRunner

    out = CliRunner().invoke(app, ["relocate-kb", "--help"], env={"COLUMNS": "300"}).output
    assert "mongodb" in out
    assert "MONGODB_ATLAS_URI" in out


class _SharedTarget:
    """A MongoDB target two runs share, held in memory, so overlapping runs need no server."""

    backend_type = BackendType.MONGODB
    store_location = None

    def __init__(self, store: dict, *, after_batch=None, after_count=None):
        self.store = store  # {"chunks": {...}} once the collection exists
        self.after_batch = after_batch
        self.after_count = after_count

    async def ensure_ready(self) -> None: ...

    async def teardown(self) -> None: ...

    async def get_distance_metric(self) -> str:
        return "l2"

    async def read_only_count(self) -> int | None:
        return len(self.store["chunks"]) if "chunks" in self.store else None

    async def count(self) -> int:
        found = len(self.store.get("chunks", {}))
        if self.after_count:
            await self.after_count()
        return found

    async def add_embedded_documents(self, docs) -> None:
        self.store.setdefault("chunks", {}).update({doc.id: doc for doc in docs})
        if self.after_batch:
            await self.after_batch()

    async def delete_collection(self) -> None:
        self.store.pop("chunks", None)


@pytest.mark.usefixtures("kb_root")
class TestOverlappingRuns:
    """Two relocate-kb runs of one KB, copying into the same collection."""

    async def _run(self, monkeypatch, record, target):
        monkeypatch.setattr(relocation, "_build_backend", lambda *_args: target)
        return await relocation._relocate_one(
            record,
            "owner",
            target_backend_type="mongodb",
            target_backend_config={},
            dry_run=False,
            batch_size=2,
            allow_metric_change=False,
            verify_skipped=False,
        )

    async def test_a_failed_run_keeps_the_store_another_run_repointed_to(self, active_user, monkeypatch):
        from pymongo.errors import AutoReconnect

        record, _ = await _seed_sqlite_kb(active_user.id, 4)
        store: dict = {}

        async def other_run_finishes_then_this_one_is_cut():
            winner = await self._run(monkeypatch, record, _SharedTarget(store))
            assert winner.status == "relocated", winner.reason
            msg = "connection reset by peer"
            raise AutoReconnect(msg)

        loser = _SharedTarget(store, after_batch=other_run_finishes_then_this_one_is_cut)
        result = await self._run(monkeypatch, record, loser)

        assert (result.status, result.code) == ("failed", "kb_target_unreachable")
        assert (await knowledge_base_service.get_by_id(record.id)).backend_type == "mongodb"
        assert len(store["chunks"]) == 4  # the row points here now
        assert any("left the copied target in place" in warning for warning in result.warnings)

    async def test_a_target_dropped_after_its_count_is_not_repointed_to(self, active_user, monkeypatch):
        record, _ = await _seed_sqlite_kb(active_user.id, 4)
        store: dict = {}

        async def other_run_drops_it():
            store.pop("chunks", None)

        result = await self._run(monkeypatch, record, _SharedTarget(store, after_count=other_run_drops_it))

        assert (result.status, result.code) == ("failed", "kb_changed")
        assert (await knowledge_base_service.get_by_id(record.id)).backend_type == "sqlite"

    @pytest.mark.parametrize("deleted", [False, True])
    async def test_a_failed_run_alone_still_drops_what_it_copied(self, active_user, monkeypatch, deleted):
        from pymongo.errors import AutoReconnect

        record, _ = await _seed_sqlite_kb(active_user.id, 4)
        store: dict = {}

        async def fail():
            if deleted:
                await knowledge_base_service.delete_record(record.id)
            msg = "connection reset by peer"
            raise AutoReconnect(msg)

        result = await self._run(monkeypatch, record, _SharedTarget(store, after_batch=fail))

        assert result.status == "failed"
        assert "chunks" not in store  # else a later KB of the same name would inherit them
        assert result.warnings == []

    @pytest.mark.parametrize("new_backend", ["mongodb", "sqlite"])
    async def test_a_failed_run_keeps_the_store_of_a_new_kb_with_the_same_name(
        self, active_user, monkeypatch, new_backend
    ):
        from pymongo.errors import AutoReconnect

        record, _ = await _seed_sqlite_kb(active_user.id, 4)
        store: dict = {}

        async def someone_deletes_it_and_reuses_the_name():
            await knowledge_base_service.delete_record(record.id)
            await knowledge_base_service.create_record(
                user_id=active_user.id, name=record.name, model_selection=MODEL, backend_type=new_backend
            )
            if new_backend == "mongodb":
                store["chunks"]["new"] = "the new KB's chunk"
            msg = "connection reset by peer"
            raise AutoReconnect(msg)

        target = _SharedTarget(store, after_batch=someone_deletes_it_and_reuses_the_name)
        result = await self._run(monkeypatch, record, target)

        assert result.status == "failed"
        if new_backend == "sqlite":  # it keeps its chunks elsewhere, so this store belongs to nobody
            assert "chunks" not in store
            assert result.warnings == []
            return
        assert store["chunks"]["new"] == "the new KB's chunk"
        assert any("a new knowledge base named" in warning for warning in result.warnings)

    @pytest.mark.parametrize("old_row", ["gone", "still being deleted"])
    async def test_a_new_kb_with_the_same_name_waits_for_the_cleanup(self, active_user, monkeypatch, old_row):
        """Created between the cleanup's check and its drop, it would lose the chunks it had written."""
        from pymongo.errors import AutoReconnect

        record, _ = await _seed_sqlite_kb(active_user.id, 4)
        created: list[asyncio.Task] = []
        finished_first: list[bool] = []

        class Target(_SharedTarget):
            async def delete_collection(self) -> None:
                async def finish_deleting_and_create():
                    if old_row != "gone":
                        await knowledge_base_service.delete_record(record.id)
                    return await knowledge_base_service.create_record(
                        user_id=active_user.id, name=record.name, model_selection=MODEL, backend_type="mongodb"
                    )

                created.append(asyncio.create_task(finish_deleting_and_create()))
                done, _ = await asyncio.wait(created, timeout=1)
                finished_first.append(bool(done))
                await super().delete_collection()

        async def someone_deletes_it():
            if old_row == "gone":
                await knowledge_base_service.delete_record(record.id)
            else:
                await delete_storage_for_record(record)
            msg = "connection reset by peer"
            raise AutoReconnect(msg)

        store: dict = {}
        result = await self._run(monkeypatch, record, Target(store, after_batch=someone_deletes_it))

        assert result.warnings == []
        assert "chunks" not in store
        assert finished_first == [False]
        assert (await created[0]).name == record.name  # it only had to wait


# ---- live: Atlas Local ----------------------------------------------------------


def _vector(i: int, *, unit: bool = True) -> list[float]:
    raw = [1.0] + [i / 100] * (DIM - 1)
    norm = math.sqrt(sum(x * x for x in raw)) if unit else 0.5  # not unit: twice as long
    return [x / norm for x in raw]


@pytest.fixture
def kb_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "knowledge_bases"
    root.mkdir()
    monkeypatch.setattr(get_settings_service().settings, "knowledge_bases_dir", str(root))
    return root


@pytest.fixture
async def atlas_db(monkeypatch: pytest.MonkeyPatch):
    """Point MONGODB_ATLAS_URI at Atlas Local, in a database dropped afterwards."""
    if not ATLAS_URI:
        pytest.skip("set LANGFLOW_TEST_MONGODB_ATLAS_URI to an Atlas Local URI")
    from pymongo import AsyncMongoClient

    db_name = f"lf_reloc_{uuid.uuid4().hex[:10]}"
    monkeypatch.setenv("MONGODB_ATLAS_URI", ATLAS_URI)
    monkeypatch.setenv("MONGODB_ATLAS_DB_NAME", db_name)
    yield db_name
    client = AsyncMongoClient(ATLAS_URI)
    try:
        await client.drop_database(db_name)
    finally:
        await client.close()


async def _seed_sqlite_kb(user_id, n: int, *, unit: bool = True):
    """A SQLite KB made the way the app makes one, holding ``n`` chunks."""
    docs = [
        IngestedDocument(id=f"chunk-{i}", content=f"doc {i}", metadata={"i": i}, embedding=_vector(i, unit=unit))
        for i in range(n)
    ]
    record = await knowledge_base_service.create_record(
        user_id=user_id, name=f"kb_{uuid.uuid4().hex[:6]}", model_selection=MODEL, chunks=n
    )
    backend = await backend_for_record(record)
    try:
        await backend.add_embedded_documents(docs)
    finally:
        await backend.teardown()
    return record, docs


async def _relocate(record, to: str, config: dict | None = None, **kwargs) -> KBRelocationResult:
    results = await relocate_knowledge_bases(target_backend_type=to, target_backend_config=config or {}, **kwargs)
    return next(r for r in results if r.kb_id == record.id)


async def _chunks(backend) -> dict[str, IngestedDocument]:
    found: dict[str, IngestedDocument] = {}
    async for batch in backend.iter_documents(include_embeddings=True):
        found.update({d.id: d for d in batch})
    return found


def _mongo(record) -> MongoAtlasBackend:
    backend = create_backend("mongodb", kb_name=record.name, kb_path=None, backend_config={}, user_id=record.user_id)
    assert isinstance(backend, MongoAtlasBackend)
    return backend


@pytest.mark.usefixtures("kb_root")
class TestRelocationToMongoDBLive:
    async def test_sqlite_to_mongodb_keeps_every_chunk_and_repoints(self, active_user, atlas_db):  # noqa: ARG002
        record, seeded = await _seed_sqlite_kb(active_user.id, 12)
        target = _mongo(record)
        try:
            result = await _relocate(record, "mongodb", batch_size=5)
            assert result.status == "relocated", result.reason
            assert (result.source_count, result.copied, result.target_count) == (12, 12, 12)  # 5.5
            assert (await knowledge_base_service.get_by_id(record.id)).backend_type == "mongodb"

            moved = await _chunks(target)
            for doc in seeded:
                assert moved[doc.id].content == doc.content
                assert moved[doc.id].metadata == doc.metadata
                assert moved[doc.id].embedding == pytest.approx(doc.embedding)
            # SQLite ranked by l2 and the new index by cosine; for unit vectors that only rescales scores.
            assert await target.get_distance_metric() == "cosine"
            assert any("scores change scale" in w for w in result.warnings)

            # The row now names MongoDB, so a rerun leaves it alone, and verifies it when asked.
            for asked in ({}, {"verify_skipped": True}):
                assert (await _relocate(record, "mongodb", **asked)).status == "skipped"
        finally:
            await target.teardown()

    async def test_unreachable_atlas_fails_and_leaves_the_source_alone(self, active_user, atlas_db, monkeypatch):  # noqa: ARG002
        record, _ = await _seed_sqlite_kb(active_user.id, 4)
        # Nothing listens on this port, as when the cluster is paused or the IP isn't allow-listed.
        monkeypatch.setenv("MONGODB_ATLAS_URI", "mongodb://lf:x@127.0.0.1:1/?directConnection=true")
        monkeypatch.setattr("lfx.base.knowledge_bases.backends.mongodb.SERVER_SELECTION_TIMEOUT_MS", 300)

        result = await _relocate(record, "mongodb")

        assert (result.status, result.code) == ("failed", "kb_target_unreachable")
        assert "lf:x" not in (result.reason or "")  # 6.3
        assert (await knowledge_base_service.get_by_id(record.id)).backend_type == "sqlite"
        source = await backend_for_record(record)
        try:
            assert await source.count() == 4  # 5.5: source untouched
        finally:
            await source.teardown()

    async def test_a_copy_cut_halfway_leaves_the_source_and_reruns_cleanly(self, active_user, atlas_db, monkeypatch):  # noqa: ARG002
        from pymongo.errors import AutoReconnect

        record, _ = await _seed_sqlite_kb(active_user.id, 10)
        real = MongoAtlasBackend.add_embedded_documents
        calls = 0

        async def drop_on_second_batch(self, docs):
            nonlocal calls
            calls += 1
            if calls == 2:
                msg = "connection reset by peer"
                raise AutoReconnect(msg)
            await real(self, docs)

        monkeypatch.setattr(MongoAtlasBackend, "add_embedded_documents", drop_on_second_batch)
        cut = await _relocate(record, "mongodb", batch_size=4)
        assert (cut.status, cut.code) == ("failed", "kb_target_unreachable")
        assert (await knowledge_base_service.get_by_id(record.id)).backend_type == "sqlite"  # not repointed
        # The 4 chunks it did copy are dropped, so a later KB of the same name can't inherit them.
        leftover = _mongo(record)
        try:
            assert await leftover.read_only_count() is None
        finally:
            await leftover.teardown()

        monkeypatch.setattr(MongoAtlasBackend, "add_embedded_documents", real)
        rerun = await _relocate(record, "mongodb", batch_size=4)
        assert rerun.status == "relocated", rerun.reason
        target = _mongo(record)
        try:
            assert await target.count() == 10  # chunk ids are keys: the 4 from the cut run were overwritten
        finally:
            await target.teardown()

    async def test_a_failed_write_never_puts_chunk_text_in_the_result(self, active_user, atlas_db, monkeypatch):  # noqa: ARG002
        # pymongo's BulkWriteError quotes the chunks it was writing; relocate-kb prints its error.
        from pymongo.asynchronous.collection import AsyncCollection
        from pymongo.errors import BulkWriteError

        record, _ = await _seed_sqlite_kb(active_user.id, 3)

        async def failing_bulk_write(_self, ops, **_kwargs):
            details = {"writeErrors": [{"index": 0, "code": 2, "errmsg": "bad", "op": ops[0]._doc}]}
            raise BulkWriteError(details)

        monkeypatch.setattr(AsyncCollection, "bulk_write", failing_bulk_write)
        result = await _relocate(record, "mongodb")
        assert result.status == "failed"
        assert "doc 0" not in (result.reason or "")
        assert "codes" in (result.reason or "")

    async def test_a_metric_change_is_refused_with_the_similarity_that_avoids_it(self, active_user, atlas_db):  # noqa: ARG002
        record, _ = await _seed_sqlite_kb(active_user.id, 3, unit=False)

        # SQLite ranks by l2; Atlas defaults to cosine, which may rank these vectors differently.
        refused = await _relocate(record, "mongodb")
        assert (refused.status, refused.code) == ("failed", "kb_metric_change")
        assert refused.target_config == {"similarity": "euclidean"}
        assert (await knowledge_base_service.get_by_id(record.id)).backend_type == "sqlite"

        # Following the hint builds the Atlas index with the source's metric.
        result = await _relocate(record, "mongodb", refused.target_config)
        assert result.status == "relocated", result.reason
        target = _mongo(record)
        try:
            assert await target.get_distance_metric() == "l2"
        finally:
            await target.teardown()

    async def test_sqlite_to_mongodb_to_postgres_keeps_every_chunk(self, active_user, atlas_db, tmp_path):  # noqa: ARG002
        if os.getenv("LANGFLOW_RUN_PGVECTOR_INTEGRATION_TESTS") != "1" or not os.getenv("PGVECTOR_CONNECTION_STRING"):
            pytest.skip("Set LANGFLOW_RUN_PGVECTOR_INTEGRATION_TESTS=1 and PGVECTOR_CONNECTION_STRING")
        pytest.importorskip("pgvector")
        record, seeded = await _seed_sqlite_kb(active_user.id, 25)
        postgres = create_backend(
            "postgres", kb_name=record.name, kb_path=tmp_path, backend_config={}, user_id=record.user_id
        )
        mongo = _mongo(record)
        try:
            first = await _relocate(record, "mongodb", batch_size=10)
            assert (first.status, first.copied, first.target_count) == ("relocated", 25, 25), first.reason
            second = await _relocate(record, "postgres", batch_size=10)
            assert (second.status, second.source_count, second.copied, second.target_count) == (
                "relocated",
                25,
                25,
                25,
            ), second.reason
            assert (await knowledge_base_service.get_by_id(record.id)).backend_type == "postgres"

            moved = await _chunks(postgres)
            assert set(moved) == {doc.id for doc in seeded}
            for doc in seeded:
                assert moved[doc.id].embedding == pytest.approx(doc.embedding, abs=1e-6)
            assert await mongo.count() == 25  # relocation never deletes from the source
        finally:
            with contextlib.suppress(Exception):
                await postgres.delete_collection()
            await postgres.teardown()
            await mongo.teardown()
