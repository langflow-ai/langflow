"""Query-plan tests for the vertex_build flow-scoped read index.

The statements are captured from the real CRUD functions and explained on
sqlite and (when configured) postgres.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from alembic import command
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.vertex_builds import crud
from langflow.services.database.models.vertex_builds.model import VertexBuildBase, VertexBuildTable
from sqlalchemy import event, insert, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from .test_migration_execution import _make_alembic_cfg, db_url  # noqa: F401

_INDEX = "ix_vertex_build_flow_id_id_timestamp"
_FLOWS = 200
_VERTICES = 10
_BUILDS = 5
_STAMP = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _seed_rows(flow_ids) -> list[dict]:
    return [
        {
            "build_id": uuid4(),
            "flow_id": flow_id,
            "id": f"v{vertex}",
            "timestamp": _STAMP + timedelta(seconds=build * _VERTICES + vertex),
            "valid": True,
        }
        for flow_id in flow_ids
        for vertex in range(_VERTICES)
        for build in range(_BUILDS)
    ]


async def _capture(engine, call) -> list[tuple[str, object]]:
    """Run ``call`` and return the (statement, parameters) pairs it sent to the driver."""
    statements = []

    def record(_conn, _cursor, statement, parameters, _context, _executemany):
        statements.append((statement, parameters))

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        await call()
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)
    return statements


def _sqlite_accesses(plan_rows) -> list[tuple[bool, bool]]:
    """Return (inside_subquery, uses_index) for each vertex_build access in an EXPLAIN QUERY PLAN."""
    nodes = {node_id: (parent, detail) for node_id, parent, _, detail in plan_rows}

    def inside_subquery(node_id) -> bool:
        parent = nodes[node_id][0]
        while parent in nodes:
            if "SUBQUERY" in nodes[parent][1]:
                return True
            parent = nodes[parent][0]
        return False

    return [
        (inside_subquery(node_id), _INDEX in detail)
        for node_id, (_, detail) in nodes.items()
        if detail.split()[:2] in (["SEARCH", "vertex_build"], ["SCAN", "vertex_build"])
    ]


def _postgres_accesses(plan) -> list[tuple[bool, bool]]:
    """Return (inside_subplan, uses_index) for each vertex_build scan in an EXPLAIN (FORMAT JSON)."""
    accesses = []

    def walk(node, inside_subplan):
        inside_subplan = inside_subplan or node.get("Parent Relationship") in ("SubPlan", "InitPlan")
        children = node.get("Plans", [])
        if node.get("Relation Name") == "vertex_build" and node["Node Type"] != "ModifyTable":
            # A bitmap heap scan names its index on the child bitmap index scan.
            index_names = {node.get("Index Name")} | {child.get("Index Name") for child in children}
            accesses.append((inside_subplan, _INDEX in index_names))
        for child in children:
            walk(child, inside_subplan)

    walk(plan[0]["Plan"], inside_subplan=False)
    return accesses


async def _explain_accesses(engine, statement, parameters) -> list[tuple[bool, bool]]:
    async with engine.connect() as connection:
        if engine.dialect.name == "postgresql":
            result = await connection.exec_driver_sql(f"EXPLAIN (FORMAT JSON) {statement}", parameters)
            return _postgres_accesses(result.scalar_one())
        result = await connection.exec_driver_sql(f"EXPLAIN QUERY PLAN {statement}", parameters)
        return _sqlite_accesses(result.all())


def _captured_plans(url, monkeypatch, call) -> list[tuple[str, list[tuple[bool, bool]]]]:
    """Seed a migrated database, run ``call(session, flow_id)``, and explain each SELECT and DELETE it sent."""
    command.upgrade(_make_alembic_cfg(url), "head")
    monkeypatch.setattr(crud, "get_settings_service", lambda: SimpleNamespace(settings=SimpleNamespace()))
    flow_ids = [uuid4() for _ in range(_FLOWS)]
    target = flow_ids[_FLOWS // 2]

    async def run():
        engine = create_async_engine(url)
        maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        try:
            async with maker() as session:
                session.add(Flow(id=target, name="plan-flow", data={}))
                await session.commit()
            async with engine.begin() as connection:
                await connection.execute(insert(VertexBuildTable), _seed_rows(flow_ids))
                if engine.dialect.name == "postgresql":
                    # On a small table the planner prefers a sequential scan, so it
                    # needs row statistics to see that one flow is a small slice of
                    # the table. The table is below ANALYZE's 30,000-row sample at the
                    # default statistics target, so every row is read and the
                    # statistics, and the plan, are stable.
                    await connection.execute(text("ANALYZE"))
            async with maker() as session:
                statements = await _capture(engine, lambda: call(session, target))
            return [
                (statement, await _explain_accesses(engine, statement, parameters))
                for statement, parameters in statements
                if statement.lstrip().upper().startswith(("SELECT", "DELETE"))
            ]
        finally:
            await engine.dispose()

    return asyncio.run(run())


def test_flow_read_uses_index(db_url, monkeypatch):  # noqa: F811
    """get_vertex_builds_by_flow_id must reach vertex_build only through the index."""
    plans = _captured_plans(
        db_url, monkeypatch, lambda session, flow_id: crud.get_vertex_builds_by_flow_id(session, flow_id, uuid4())
    )
    assert len(plans) == 1
    statement, accesses = plans[0]
    assert accesses, statement
    assert all(uses_index for _, uses_index in accesses), (statement, accesses)


def test_per_vertex_trim_uses_index(db_url, monkeypatch):  # noqa: F811
    """The per-vertex trim's DELETE and its inner SELECT must both use the index."""

    def log_build(session, flow_id):
        build = VertexBuildBase(id="v3", flow_id=flow_id, valid=True, timestamp=_STAMP + timedelta(days=1))
        return crud.log_vertex_build(session, build, max_builds_to_keep=10**6, max_builds_per_vertex=3)

    plans = _captured_plans(db_url, monkeypatch, log_build)
    # The global trim is the other DELETE and has no flow_id filter.
    trims = [(statement, accesses) for statement, accesses in plans if "vertex_build.flow_id" in statement]
    assert len(trims) == 1
    statement, accesses = trims[0]
    outer = [uses_index for inside, uses_index in accesses if not inside]
    inner = [uses_index for inside, uses_index in accesses if inside]
    assert outer, (statement, accesses)
    assert inner, (statement, accesses)
    assert all(outer), (statement, accesses)
    assert all(inner), (statement, accesses)
