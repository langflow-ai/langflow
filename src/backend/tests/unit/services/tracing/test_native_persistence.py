"""Exercise the native trace write path against a database that enforces span FKs."""

import asyncio
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.traces.model import SpanKind, SpanStatus, SpanTable, TraceTable
from langflow.services.database.session import NoopSession
from langflow.services.tracing.native import NativeTracer
from lfx.services.session import NoopSession as LfxNoopSession
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession


@pytest.fixture
async def tracer(async_session, monkeypatch):
    connection = await async_session.connection()
    await connection.exec_driver_sql("PRAGMA foreign_keys=ON")
    assert (await connection.exec_driver_sql("PRAGMA foreign_keys")).scalar() == 1
    flow = Flow(name="trace-test", data={}, user_id=None)
    async_session.add(flow)
    await async_session.commit()
    factory = async_sessionmaker(async_session.bind, class_=AsyncSession)
    monkeypatch.setattr("lfx.services.deps.session_scope", factory.begin)
    monkeypatch.setenv("LANGFLOW_NATIVE_TRACING", "true")
    return NativeTracer("trace", "chain", "test", uuid4(), flow_id=str(flow.id), session_id="run-1")


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 1, 5, 25, 125])
async def test_flush_cursor_calls_are_independent_of_span_count(tracer, async_session, count):
    for i in range(count):
        tracer.add_trace(str(i), f"span-{i}", "tool", {})
        tracer.end_trace(str(i), f"span-{i}")
    statements = []

    def capture(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    engine = async_session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", capture)
    try:
        await tracer._flush_to_database()
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    assert len(statements) == (2 if count else 1)
    assert await async_session.get(TraceTable, tracer.trace_id) is not None
    assert len((await async_session.exec(select(SpanTable))).all()) == count


@pytest.mark.asyncio
async def test_flush_batches_spans_in_parent_order_and_replays(tracer, async_session):
    parent_id = uuid4()
    # Child callbacks may finish before the component span.
    for i in range(34):
        tracer.add_trace(f"child-{i}", f"child-{i}", "tool", {"input": i})
        tracer.end_trace(f"child-{i}", f"child-{i}", outputs={"value": i})
        tracer.completed_spans[-1]["parent_span_id"] = parent_id
    tracer.add_trace(str(parent_id), "parent", "chain", {})
    tracer.end_trace(str(parent_id), "parent")
    child = tracer.completed_spans[0]
    child.update(span_source="langchain", attributes={"gen_ai.usage.input_tokens": 7})
    await tracer._flush_to_database()
    spans = (await async_session.exec(select(SpanTable))).all()
    assert len(spans) == 35
    assert {s.parent_span_id for s in spans if s.id != parent_id} == {parent_id}
    assert all(s.trace_id == tracer.trace_id and s.span_kind == SpanKind.INTERNAL for s in spans)
    first = next(s for s in spans if s.name == "child-0")
    assert first.inputs == {"input": 0}
    assert first.outputs == {"value": 0}
    assert first.attributes == {"gen_ai.usage.input_tokens": 7}
    trace = await async_session.get(TraceTable, tracer.trace_id)
    assert trace.total_tokens == 7
    assert trace.status == SpanStatus.OK
    assert trace.session_id == "run-1"
    await async_session.commit()

    # Both child attempts precede the parent, in the same order after sorting.
    tracer.completed_spans.insert(
        1, dict(child, outputs=None, status=SpanStatus.ERROR, error="second attempt", attributes={})
    )
    await tracer._flush_to_database()
    await async_session.refresh(first)
    await async_session.refresh(trace)
    assert len((await async_session.exec(select(SpanTable))).all()) == 35
    assert trace.status == first.status == SpanStatus.ERROR
    assert trace.total_tokens == 7
    assert first.outputs is None
    assert first.error == "second attempt"
    assert first.attributes == {}


@pytest.mark.asyncio
async def test_flush_rolls_back_trace_and_earlier_spans_on_error(tracer, async_session):
    for name in ("valid", "invalid"):
        tracer.add_trace(name, name, "chain", {})
        tracer.end_trace(name, name)
    tracer.completed_spans[-1]["name"] = None
    with pytest.raises(IntegrityError):
        await tracer._flush_to_database()
    assert await async_session.get(TraceTable, tracer.trace_id) is None
    assert not (await async_session.exec(select(SpanTable))).all()


@pytest.mark.asyncio
@pytest.mark.parametrize("session_type", [NoopSession, LfxNoopSession])
async def test_flush_without_a_database(monkeypatch, session_type):
    monkeypatch.setattr("lfx.services.deps.session_scope", session_type)
    tracer = NativeTracer("trace", "chain", "test", uuid4(), flow_id=str(uuid4()))
    tracer.add_trace("item", "item", "tool", {})
    tracer.end_trace("item", "item")
    await tracer._flush_to_database()


@pytest.mark.asyncio
async def test_resume_updates_a_partial_trace_and_keeps_older_spans(tracer, async_session):
    for name in ("previous", "pause"):
        tracer.add_trace(name, name, "chain", {})
        tracer.end_trace(name, name, outputs={"completed": False})
    tracer.completed_spans[0]["parent_span_id"] = uuid4()
    await tracer._flush_to_database(error=ValueError("paused"))
    resumed = NativeTracer("resumed", "chain", "test", tracer.trace_id, flow_id=tracer.flow_id)
    for name in ("pause", "after"):
        resumed.add_trace(name, name, "chain", {})
        resumed.end_trace(name, name, outputs={"completed": True})
    await resumed._flush_to_database()
    traces = (await async_session.exec(select(TraceTable))).all()
    assert len(traces) == 1
    assert traces[0].status == SpanStatus.OK
    spans = (await async_session.exec(select(SpanTable))).all()
    assert len(spans) == 3
    assert all(s.parent_span_id is None for s in spans)
    assert {s.name: s.outputs for s in spans} == {
        "previous": {"completed": False},
        "pause": {"completed": True},
        "after": {"completed": True},
    }


@pytest.mark.asyncio
async def test_concurrent_first_flushes_keep_both_writers_spans(tmp_path, monkeypatch):
    # Two actual connections are required to exercise concurrent writes to the same run.
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'traces.db'}")
    sessions = async_sessionmaker(engine, class_=AsyncSession)
    barrier = asyncio.Barrier(2)
    run_id, flow_id = uuid4(), uuid4()

    @asynccontextmanager
    async def together():
        async with sessions.begin() as session:
            await session.connection()
            await asyncio.wait_for(barrier.wait(), timeout=10)
            yield session

    monkeypatch.setattr("lfx.services.deps.session_scope", together)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)
        async with sessions.begin() as session:
            session.add(Flow(id=flow_id, name="concurrent-trace", data={}, user_id=None))
        writers = []
        for name in ("first", "second"):
            tracer = NativeTracer(name, "chain", "test", run_id, flow_id=str(flow_id))
            tracer.add_trace(name, name, "tool", {})
            tracer.end_trace(name, name, outputs={"writer": name})
            writers.append(tracer)
        await asyncio.gather(*(writer._flush_to_database() for writer in writers))
        async with sessions() as session:
            assert (await session.exec(select(TraceTable.id))).all() == [run_id]
            spans = (await session.exec(select(SpanTable))).all()
            assert {s.name for s in spans} == {"first", "second"}
            assert all(s.trace_id == run_id and s.outputs == {"writer": s.name} for s in spans)
    finally:
        await engine.dispose()
