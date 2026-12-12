import asyncio
from types import SimpleNamespace
from uuid import uuid4

import orjson
import pytest
from langflow.services.flow_multiplayer import oplog, revision_responses


def operation_row(first, last, value="op"):
    ops = orjson.dumps(
        {
            "batches": [
                {
                    "operations": [
                        {"revision": revision, "operation": {"type": "update_nodes", "value": value}}
                        for revision in range(first, last + 1)
                    ]
                }
            ]
        }
    ).decode()
    return oplog.LogRow(first, last, ops)


class FakeLog:
    """The flow_operation rows of one flow, recording each read as ``(after, through)``."""

    def __init__(self, flow_id, rows):
        self.flow_id = flow_id
        self.rows = rows
        self.reads = []

    async def rows_after(self, _session, flow, after, through=None):
        assert flow == self.flow_id
        self.reads.append((after, through))
        return [r for r in self.rows if r.end > after and (through is None or r.start <= through)]


@pytest.fixture
def flow_id():
    return uuid4()


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(value=100.0)
    monkeypatch.setattr(revision_responses, "time", SimpleNamespace(monotonic=lambda: now.value))
    return now


@pytest.fixture
def log(monkeypatch, flow_id):
    revision_responses._flows.clear()
    log = FakeLog(flow_id, [operation_row(revision, revision) for revision in range(1, 44)])
    monkeypatch.setattr(oplog, "rows_after", log.rows_after)
    yield log
    revision_responses._flows.clear()


def revisions(body):
    return [r["revision"] for r in orjson.loads(body)["revisions"]]


@pytest.mark.asyncio
async def test_an_older_poll_reads_only_the_rows_below_the_view(log, flow_id, clock):
    assert revisions(await revision_responses.body(None, flow_id, 40)) == [41, 42, 43]
    clock.value += 1.9
    assert revisions(await revision_responses.body(None, flow_id, 38)) == [39, 40, 41, 42, 43]
    assert log.reads == [(40, None), (38, 40)]
    # The view now holds r39 to r43: a poll after r39 needs no read.
    assert revisions(await revision_responses.body(None, flow_id, 39)) == [40, 41, 42, 43]
    assert log.reads == [(40, None), (38, 40)]


@pytest.mark.asyncio
async def test_after_the_window_a_poll_reads_only_the_rows_past_the_view(log, flow_id, clock):
    await revision_responses.body(None, flow_id, 40)
    log.rows.append(operation_row(44, 45))
    clock.value += 1.9
    assert orjson.loads(await revision_responses.body(None, flow_id, 43))["latest_revision"] == 43
    clock.value += 0.1
    body = orjson.loads(await revision_responses.body(None, flow_id, 43))
    assert body["latest_revision"] == 45
    assert [r["revision"] for r in body["revisions"]] == [44, 45]
    assert log.reads == [(40, None), (43, None)]


@pytest.mark.asyncio
@pytest.mark.usefixtures("clock")
async def test_concurrent_polls_share_one_read(log, flow_id, monkeypatch):
    release = asyncio.Event()
    read = log.rows_after

    async def slow_rows_after(session, flow, after, through=None):
        await release.wait()
        return await read(session, flow, after, through)

    monkeypatch.setattr(oplog, "rows_after", slow_rows_after)
    polls = [asyncio.create_task(revision_responses.body(None, flow_id, 40)) for _ in range(5)]
    await asyncio.sleep(0)
    release.set()
    bodies = await asyncio.gather(*polls)
    assert all(revisions(body) == [41, 42, 43] for body in bodies)
    assert log.reads == [(40, None)]


@pytest.mark.asyncio
@pytest.mark.usefixtures("clock")
async def test_a_failed_read_lets_the_next_poll_read(log, flow_id, monkeypatch):
    read = log.rows_after
    calls = 0

    async def failing_once(session, flow, after, through=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            msg = "connection lost"
            raise OSError(msg)
        return await read(session, flow, after, through)

    monkeypatch.setattr(oplog, "rows_after", failing_once)
    with pytest.raises(OSError, match="connection lost"):
        await revision_responses.body(None, flow_id, 40)
    assert revisions(await revision_responses.body(None, flow_id, 40)) == [41, 42, 43]


@pytest.mark.asyncio
@pytest.mark.usefixtures("clock")
async def test_compacted_rows_below_the_view_are_a_retention_gap(log, flow_id):
    await revision_responses.body(None, flow_id, 40)
    del log.rows[:40]
    assert orjson.loads(await revision_responses.body(None, flow_id, 38)) == {
        "latest_revision": 43,
        "retention_gap": True,
        "revisions": [],
    }


@pytest.mark.asyncio
async def test_a_reset_history_replaces_the_view(log, flow_id, clock):
    await revision_responses.body(None, flow_id, 40)
    log.rows[:] = [operation_row(50, 52)]
    clock.value += 2
    body = orjson.loads(await revision_responses.body(None, flow_id, 49))
    assert body["latest_revision"] == 52
    assert [r["revision"] for r in body["revisions"]] == [50, 51, 52]
    assert log.reads == [(40, None), (43, None), (49, None)]


@pytest.mark.asyncio
@pytest.mark.usefixtures("clock")
async def test_an_empty_log_answers_none_without_another_read(log, flow_id):
    log.rows.clear()
    assert await revision_responses.body(None, flow_id, 5) is None
    assert await revision_responses.body(None, flow_id, 5) is None
    assert log.reads == [(5, None)]
