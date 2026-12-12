"""WAL groups on PostgreSQL, isolated in connection-local temporary tables."""

from __future__ import annotations

import os
from uuid import uuid4

import orjson
import psycopg
import pytest
from langflow.services.flow_multiplayer import batch_transaction, config, oplog
from langflow.services.flow_multiplayer.cache import CACHE
from langflow.services.flow_multiplayer.write_request import OpsRequest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

DB_URL = os.environ.get("LANGFLOW_TEST_BATCH_TX_DB_URL")
pytestmark = pytest.mark.skipif(not DB_URL, reason="LANGFLOW_TEST_BATCH_TX_DB_URL is not set")

_SCHEMA = (
    """CREATE TEMP TABLE flow (
           id uuid PRIMARY KEY, user_id uuid, locked boolean DEFAULT false,
           history_paused boolean NOT NULL DEFAULT false, data json,
           version_token uuid, latest_revision bigint NOT NULL DEFAULT 0, current_revision bigint NOT NULL DEFAULT 0
       )""",
    """CREATE TEMP TABLE flow_version (
           id uuid PRIMARY KEY, flow_id uuid NOT NULL REFERENCES flow(id), user_id uuid,
           data json, version_number bigint, operation_revision bigint, graph_hash text,
           retained boolean, view_only boolean, created_at timestamptz
       )""",
    """CREATE TEMP TABLE flow_operation (
           id uuid PRIMARY KEY, flow_id uuid NOT NULL REFERENCES flow(id),
           start_revision bigint NOT NULL, end_revision bigint NOT NULL,
           ops json, actor_user_ids jsonb, request_ids jsonb, created_at timestamptz,
           UNIQUE(flow_id, start_revision), UNIQUE(flow_id, end_revision)
       )""",
    "CREATE INDEX ON flow_operation USING gin (request_ids jsonb_path_ops)",
)


@pytest.fixture
async def database(monkeypatch):
    assert DB_URL is not None
    monkeypatch.setenv("LANGFLOW_FLOW_ENGINE", "rust")
    config.engine.cache_clear()
    batch_transaction.reset_worker_flow()
    engine = create_async_engine(DB_URL, pool_size=1, max_overflow=0)
    flow, actor = uuid4(), uuid4()
    try:
        async with AsyncSession(engine) as session:
            for statement in _SCHEMA:
                await session.execute(text(statement))
            await session.execute(
                text('INSERT INTO flow (id, user_id, data) VALUES (:id, :owner, \'{"nodes":[],"edges":[]}\')'),
                {"id": flow, "owner": actor},
            )
            await session.commit()
            yield session, flow, actor
    finally:
        await engine.dispose()
        batch_transaction.reset_worker_flow()
        config.engine.cache_clear()


def _add(node_id: str, request_id: str | None = None) -> OpsRequest:
    node = {"id": node_id, "data": {"node": {"display_name": node_id, "template": {}}}}
    operations = [{"type": "add_nodes", "nodes": [node]}]
    return OpsRequest(request_id or str(uuid4()), None, orjson.dumps(operations), 1)


def _invalid() -> OpsRequest:
    operations = [
        {"type": "update_nodes", "updates": [{"op": "set_field", "id": "missing", "path": ["position"], "value": {}}]}
    ]
    return OpsRequest(str(uuid4()), None, orjson.dumps(operations), 1)


async def test_refusal_preserves_other_batches_and_retry_ranges(database):
    session, flow, actor = database
    first, invalid, last = _add("first"), _invalid(), _add("last")
    changed = _add("changed", first.request_id)
    results = await batch_transaction.apply_group(
        session, flow, [(actor, request) for request in (first, invalid, first, changed, last)]
    )
    assert results[0] == results[2] == {"status": "applied", "revision": 2, "start_revision": 1, "end_revision": 1}
    assert isinstance(results[1], batch_transaction.BatchRefusal)
    assert results[1].status == 422
    assert results[1].detail["latest_revision"] == 1
    assert isinstance(results[3], batch_transaction.BatchRefusal)
    assert results[3].status == 409
    assert results[3].detail["code"] == "REQUEST_ID_REUSED"
    assert results[4] == {"status": "applied", "revision": 2, "start_revision": 2, "end_revision": 2}

    assert (await oplog.read_flow_data(session, flow)).current_revision == 0
    log = await oplog.rows_after(session, flow, 0, 2)
    assert [orjson.loads(row.ops)["batches"][0]["request_id"] for row in log] == [first.request_id, last.request_id]
    await session.rollback()

    batch_transaction.reset_worker_flow()
    retry, next_write = await batch_transaction.apply_group(session, flow, [(actor, first), (actor, _add("third"))])
    assert retry == {"status": "already_applied", "revision": 3, "start_revision": 1, "end_revision": 1}
    assert next_write == {"status": "applied", "revision": 3, "start_revision": 3, "end_revision": 3}
    await batch_transaction.checkpoint_group(session, flow, [retry, next_write], cadence=1)
    checkpoint = await oplog.read_flow_data(session, flow)
    assert checkpoint is not None
    assert checkpoint.current_revision == 3
    assert {node["id"] for node in orjson.loads(checkpoint.data)["nodes"]} == {"first", "last", "third"}


async def test_commit_failure_discards_graph_and_all_group_rows(database):
    session, flow, actor = database
    await session.execute(
        text("""CREATE FUNCTION pg_temp.reject_commit() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN IF NEW.ops::text LIKE '%reject-commit%' THEN RAISE EXCEPTION 'test commit failure'; END IF;
        RETURN NULL; END; $$""")
    )
    await session.execute(
        text("""CREATE CONSTRAINT TRIGGER fail_commit AFTER INSERT ON flow_operation
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION pg_temp.reject_commit()""")
    )
    await session.commit()
    committed = _add("committed")
    await batch_transaction.apply_group(session, flow, [(actor, committed)])
    good, bad = _add("good"), _add("reject-commit")
    with pytest.raises(DBAPIError, match="test commit failure"):
        await batch_transaction.apply_group(session, flow, [(actor, good), (actor, bad)])
    assert CACHE.get(flow) is None
    assert await oplog.read_head(session, flow) == 1
    assert [row.start for row in await oplog.rows_after(session, flow, 0)] == [1]
    await session.rollback()
    good_retry, committed_retry = await batch_transaction.apply_group(
        session, flow, [(actor, good), (actor, committed)]
    )
    assert good_retry == {"status": "applied", "revision": 2, "start_revision": 2, "end_revision": 2}
    assert committed_retry == {"status": "already_applied", "revision": 2, "start_revision": 1, "end_revision": 1}


async def test_refused_first_group_keeps_no_anchor_and_checks_locked_header(database):
    session, flow, actor = database
    invalid = _invalid()
    outputs = await batch_transaction.apply_group(session, flow, [(actor, invalid), (actor, invalid)])
    assert all(isinstance(result, batch_transaction.BatchRefusal) and result.status == 422 for result in outputs)
    assert await oplog.last_checkpoint_revision(session, flow) is None
    await session.execute(text("UPDATE flow SET locked = true WHERE id = :id"), {"id": flow})
    await session.commit()
    [locked] = await batch_transaction.apply_group(session, flow, [(actor, _add("locked"))])
    assert isinstance(locked, batch_transaction.BatchRefusal)
    assert locked.status == 423
    assert await oplog.read_head(session, flow) == 0


async def test_compaction_reuses_the_worker_connection_and_maintenance_setting(database):
    session, flow, actor = database
    await session.execute(
        text("""CREATE FUNCTION pg_temp.reject_ordinary_delete() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN IF current_setting('langflow.flow_history_maintenance', true) IS DISTINCT FROM 'on'
          THEN RAISE EXCEPTION 'unmarked history delete'; END IF;
        RETURN OLD; END; $$""")
    )
    await session.execute(
        text("""CREATE TRIGGER reject_ordinary_delete BEFORE DELETE ON flow_operation
        FOR EACH ROW EXECUTE FUNCTION pg_temp.reject_ordinary_delete()""")
    )
    await session.commit()

    for revision in range(1, 8):
        result = await batch_transaction.apply_group(session, flow, [(actor, _add(f"node-{revision}"))])
        await batch_transaction.checkpoint_group(
            session, flow, result, cadence=2, retention_window=2, compaction_step=1
        )

    assert await oplog.retained_range(session, flow) == (4, 7)
    assert await oplog.last_checkpoint_revision(session, flow) == 6
    checkpoint = await oplog.read_flow_data(session, flow)
    assert checkpoint is not None
    assert checkpoint.current_revision == 6
    assert (
        await session.execute(text("SELECT current_setting('langflow.flow_history_maintenance', true)"))
    ).scalar() != "on"


async def test_retry_uses_the_full_range_for_a_batch_split_across_rows(database):
    session, flow, actor = database
    first = _add("first")
    second = _add("second")
    operations = orjson.loads(first.operations_json) + orjson.loads(second.operations_json)
    split = OpsRequest(first.request_id, 0, orjson.dumps(operations), len(operations))
    applied, last = await batch_transaction.apply_group(
        session, flow, [(actor, split), (actor, _add("last"))], row_ops_limit=1
    )

    assert applied == {"status": "applied", "revision": 3, "start_revision": 1, "end_revision": 2}
    assert last == {"status": "applied", "revision": 3, "start_revision": 3, "end_revision": 3}
    rows = await oplog.rows_after(session, flow, 0, 3)
    assert [(row.start, row.end) for row in rows] == [(1, 1), (2, 2), (3, 3)]
    await session.rollback()

    [retried] = await batch_transaction.apply_group(session, flow, [(actor, split)])
    assert retried == {"status": "already_applied", "revision": 3, "start_revision": 1, "end_revision": 2}


async def test_resume_from_a_checkpoint_created_by_an_empty_batch(database):
    session, flow, actor = database
    await batch_transaction.apply_group(session, flow, [(actor, _add("before-pause"))])
    await session.execute(
        text("UPDATE flow SET history_paused = true, latest_revision = 1, current_revision = 1 WHERE id = :id"),
        {"id": flow},
    )
    await session.commit()

    [refused] = await batch_transaction.apply_group(session, flow, [(actor, _invalid())])
    assert isinstance(refused, batch_transaction.BatchRefusal)
    assert refused.status == 422
    assert await oplog.last_checkpoint_revision(session, flow) == 0
    await session.rollback()

    empty = OpsRequest(str(uuid4()), 1, b"[]", 0)
    [resumed] = await batch_transaction.apply_group(session, flow, [(actor, empty)])
    assert resumed == {"status": "applied", "revision": 2, "start_revision": 3, "end_revision": 2}
    assert await oplog.last_checkpoint_revision(session, flow) == 2
    await session.rollback()

    batch_transaction.reset_worker_flow()
    edit = _add("after-pause")
    request = OpsRequest(edit.request_id, 2, edit.operations_json, edit.count)
    [applied] = await batch_transaction.apply_group(session, flow, [(actor, request)])
    assert applied == {"status": "applied", "revision": 3, "start_revision": 3, "end_revision": 3}


async def test_checkpoint_waits_for_the_minimum_interval_after_the_cadence(database):
    session, flow, actor = database

    async def write(name):
        result = await batch_transaction.apply_group(session, flow, [(actor, _add(name))])
        await batch_transaction.checkpoint_group(session, flow, result, cadence=2, min_interval=60)

    for revision in range(1, 6):
        await write(f"early-{revision}")
    # Five revisions pass the cadence of 2, but the anchor at revision 0 is younger than 60 s.
    assert await oplog.last_checkpoint_revision(session, flow) == 0
    assert await oplog.retained_range(session, flow) == (1, 5)

    await session.execute(
        text("UPDATE flow_version SET created_at = created_at - interval '61 seconds' WHERE flow_id = :id"),
        {"id": flow},
    )
    await session.commit()
    batch_transaction._checkpoint_times[flow] -= 61
    await write("after-interval")
    # The first write after the interval checkpoints at its own revision.
    assert await oplog.last_checkpoint_revision(session, flow) == 6
    assert (await oplog.read_flow_data(session, flow)).current_revision == 6

    for revision in range(7, 10):
        await write(f"late-{revision}")
    assert await oplog.last_checkpoint_revision(session, flow) == 6


async def test_checkpoint_age_comes_from_the_database_when_the_worker_has_no_record(database):
    session, flow, actor = database
    [first] = await batch_transaction.apply_group(session, flow, [(actor, _add("first"))])
    await session.execute(
        text("UPDATE flow_version SET created_at = created_at - interval '61 seconds' WHERE flow_id = :id"),
        {"id": flow},
    )
    await session.commit()
    batch_transaction._checkpoint_times.pop(flow)
    result = await batch_transaction.apply_group(session, flow, [(actor, _add("second"))])
    await batch_transaction.checkpoint_group(session, flow, [first, *result], cadence=2, min_interval=60)
    assert await oplog.last_checkpoint_revision(session, flow) == 2


async def test_one_lookup_finds_retries_whose_ids_need_escaping(database):
    session, flow, actor = database
    requests = [_add(f"node-{index}", request_id) for index, request_id in enumerate(['quote"d', "back\\slash", "é ✓"])]
    applied = await batch_transaction.apply_group(session, flow, [(actor, request) for request in requests])
    assert [result["status"] for result in applied] == ["applied"] * 3

    batch_transaction.reset_worker_flow()
    retries = await batch_transaction.apply_group(session, flow, [(actor, request) for request in requests])
    assert [(result["status"], result["start_revision"]) for result in retries] == [
        ("already_applied", 1),
        ("already_applied", 2),
        ("already_applied", 3),
    ]
    assert await oplog.read_head(session, flow) == 3


async def _driver_connection(session):
    return (await (await session.connection()).get_raw_connection()).driver_connection


async def test_group_returns_the_connection_idle_and_not_in_autocommit(database):
    session, flow, actor = database
    pg = await _driver_connection(session)

    def restored():
        return pg.autocommit is False and pg.info.transaction_status == psycopg.pq.TransactionStatus.IDLE

    await batch_transaction.apply_group(session, flow, [(actor, _add("committed"))])
    assert restored()
    [refused] = await batch_transaction.apply_group(session, flow, [(actor, _invalid())])
    assert isinstance(refused, batch_transaction.BatchRefusal)
    assert restored()

    await session.execute(
        text("""CREATE FUNCTION pg_temp.reject_commit() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'test commit failure'; END; $$""")
    )
    await session.execute(
        text("""CREATE CONSTRAINT TRIGGER fail_commit AFTER INSERT ON flow_operation
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION pg_temp.reject_commit()""")
    )
    await session.commit()
    with pytest.raises(DBAPIError, match="test commit failure"):
        await batch_transaction.apply_group(session, flow, [(actor, _add("rejected"))])
    assert restored()
    assert await oplog.read_head(session, flow) == 1
