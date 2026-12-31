import multiprocessing
import sqlite3
import threading
import time

import pytest
from langflow.services.flow_events import service as service_module
from langflow.services.flow_events.service import FlowEventsService


def _worker_append(cache_dir, flow_id, event_type, summary):
    """Top-level helper used by multiprocessing tests; must be picklable."""
    svc = FlowEventsService(cache_dir=cache_dir)
    svc.append(flow_id, event_type, summary)


def test_append_and_get_events(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.append("flow-1", "component_added", "Added OpenAI")
    svc.append("flow-1", "connection_added", "Connected to Chat Output")

    events, settled = svc.get_since("flow-1", 0.0)
    assert len(events) == 2
    assert events[0].type == "component_added"
    assert events[1].type == "connection_added"
    assert not settled


def test_get_since_filters_by_timestamp(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    e1 = svc.append("flow-1", "component_added", "First")
    svc.append("flow-1", "component_added", "Second")

    events, _ = svc.get_since("flow-1", e1.timestamp)
    assert len(events) == 1
    assert events[0].summary == "Second"


def test_settled_on_flow_settled_event(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.append("flow-1", "component_added", "Added something")
    svc.append("flow-1", "flow_settled", "Done")

    events, settled = svc.get_since("flow-1", 0.0)
    assert settled is True
    assert any(e.type == "flow_settled" for e in events)


def test_settled_on_timeout(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.SETTLE_TIMEOUT = 0.1
    svc.append("flow-1", "component_added", "Added something")

    time.sleep(0.15)

    _, settled = svc.get_since("flow-1", 0.0)
    assert settled is True


def test_empty_flow_returns_settled(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    events, settled = svc.get_since("nonexistent", 0.0)
    assert events == []
    assert settled is True


def test_ttl_cleanup(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.TTL_SECONDS = 0.1
    svc.append("flow-1", "component_added", "Old event")

    time.sleep(0.15)

    # The row should be filtered out by the expires_at >= now() predicate in get_since.
    events, _ = svc.get_since("flow-1", 0.0)
    assert len(events) == 0


def test_cursor_ahead_of_all_events_not_settled(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    e = svc.append("flow-1", "component_added", "Added something")

    events, settled = svc.get_since("flow-1", e.timestamp + 1.0)
    assert events == []
    assert settled is False  # last event is recent, not past SETTLE_TIMEOUT


def test_cursor_ahead_of_all_events_settled_after_timeout(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.SETTLE_TIMEOUT = 0.1
    svc.append("flow-1", "component_added", "Added something")

    time.sleep(0.15)

    events, settled = svc.get_since("flow-1", time.time())
    assert events == []
    assert settled is True  # last event is past SETTLE_TIMEOUT


def test_flow_settled_before_cursor_does_not_settle(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    settled_event = svc.append("flow-1", "flow_settled", "Done")
    svc.append("flow-1", "component_added", "Added after settle")

    events, settled = svc.get_since("flow-1", settled_event.timestamp)
    assert len(events) == 1
    assert events[0].type == "component_added"
    assert settled is False  # flow_settled is before cursor, should not trigger


def test_different_flows_isolated(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.append("flow-1", "component_added", "Flow 1")
    svc.append("flow-2", "connection_added", "Flow 2")

    events_1, _ = svc.get_since("flow-1", 0.0)
    events_2, _ = svc.get_since("flow-2", 0.0)

    assert len(events_1) == 1
    assert events_1[0].summary == "Flow 1"
    assert len(events_2) == 1
    assert events_2[0].summary == "Flow 2"


def test_max_events_per_flow_cap(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.MAX_EVENTS_PER_FLOW = 5

    for i in range(10):
        svc.append("flow-1", "component_added", f"Event {i}")

    events, _ = svc.get_since("flow-1", 0.0)
    assert len(events) == 5
    # Should keep the most recent 5
    assert events[0].summary == "Event 5"
    assert events[-1].summary == "Event 9"


def test_cross_worker_visibility(tmp_path):
    """Two separate service instances sharing the same cache dir can see each other's events.

    This simulates two uvicorn/gunicorn workers writing and reading from the same disk cache.
    """
    shared_dir = tmp_path / "shared_cache"

    worker_a = FlowEventsService(cache_dir=shared_dir)
    worker_b = FlowEventsService(cache_dir=shared_dir)

    # Worker A appends an event
    worker_a.append("flow-1", "component_added", "Added by worker A")

    # Worker B should see it
    events, settled = worker_b.get_since("flow-1", 0.0)
    assert len(events) == 1
    assert events[0].summary == "Added by worker A"
    assert not settled

    # Worker B appends another event
    worker_b.append("flow-1", "connection_added", "Connected by worker B")

    # Worker A should see both
    events, _ = worker_a.get_since("flow-1", 0.0)
    assert len(events) == 2
    assert events[0].summary == "Added by worker A"
    assert events[1].summary == "Connected by worker B"


def test_cross_worker_settle(tmp_path):
    """Worker A emits events, worker B emits flow_settled, worker A sees settled=True."""
    shared_dir = tmp_path / "shared_cache"

    worker_a = FlowEventsService(cache_dir=shared_dir)
    worker_b = FlowEventsService(cache_dir=shared_dir)

    worker_a.append("flow-1", "component_added", "Work in progress")
    worker_b.append("flow-1", "flow_settled", "Done")

    events, settled = worker_a.get_since("flow-1", 0.0)
    assert settled is True
    assert len(events) == 2


def test_cross_worker_flow_isolation(tmp_path):
    """Events from different flows don't leak across workers."""
    shared_dir = tmp_path / "shared_cache"

    worker_a = FlowEventsService(cache_dir=shared_dir)
    worker_b = FlowEventsService(cache_dir=shared_dir)

    worker_a.append("flow-1", "component_added", "Flow 1 event")
    worker_b.append("flow-2", "component_added", "Flow 2 event")

    events_1, _ = worker_b.get_since("flow-1", 0.0)
    events_2, _ = worker_a.get_since("flow-2", 0.0)

    assert len(events_1) == 1
    assert events_1[0].summary == "Flow 1 event"
    assert len(events_2) == 1
    assert events_2[0].summary == "Flow 2 event"


def test_cross_worker_ttl_expiry(tmp_path):
    """Expired events are invisible to all workers."""
    shared_dir = tmp_path / "shared_cache"

    worker_a = FlowEventsService(cache_dir=shared_dir)
    worker_a.TTL_SECONDS = 0.1
    worker_a.append("flow-1", "component_added", "Short-lived event")

    time.sleep(0.15)

    worker_b = FlowEventsService(cache_dir=shared_dir)
    events, _ = worker_b.get_since("flow-1", 0.0)
    assert len(events) == 0


def test_multi_process_visibility(tmp_path):
    """A separate OS process can write events that this process reads.

    Proves the WAL-mode sqlite backend gives the same cross-worker contract that
    the prior diskcache-based implementation did under multi-uvicorn/gunicorn.
    """
    shared_dir = tmp_path / "shared_cache"

    # Use spawn so the child does not inherit the parent's sqlite handle.
    ctx = multiprocessing.get_context("spawn")
    proc = ctx.Process(
        target=_worker_append,
        args=(str(shared_dir), "flow-mp", "component_added", "from-other-process"),
    )
    proc.start()
    # Generous bound: a spawned child cold-imports the full langflow package
    # (plus coverage's multiprocessing hooks in CI), which can take >10s on a
    # loaded CI runner sharing 4 vCPUs with another xdist worker.
    proc.join(timeout=60)
    if proc.is_alive():
        proc.kill()
        proc.join(timeout=5)
    assert proc.exitcode == 0, "Child process failed to append event"

    reader = FlowEventsService(cache_dir=shared_dir)
    events, _ = reader.get_since("flow-mp", 0.0)
    assert len(events) == 1
    assert events[0].summary == "from-other-process"


def test_finished_when_the_agent_says_it_is_done(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.append("flow-1", "component_added", "Added OpenAI", user_id="user-1")
    done = svc.append("flow-1", "flow_settled", "Done", user_id="user-1")

    finished, cursor = svc.finished_since("user-1", 0.0)

    assert [(f.flow_id, f.finished_at) for f in finished] == [("flow-1", done.timestamp)]
    assert cursor <= time.time() - svc.CURSOR_GRACE_SECONDS


class _Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def time(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock(1_000.0)
    monkeypatch.setattr(service_module, "time", fake)
    return fake


def test_finished_after_the_agent_goes_quiet(tmp_path, clock):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    last = svc.append("flow-1", "component_added", "Added OpenAI", user_id="user-1")

    clock.now += svc.NOTICE_QUIET_SECONDS - 1
    still_working, _ = svc.finished_since("user-1", 0.0)
    clock.now += 1
    finished, _ = svc.finished_since("user-1", 0.0)

    assert still_working == []
    assert [(f.flow_id, f.finished_at) for f in finished] == [("flow-1", last.timestamp + svc.NOTICE_QUIET_SECONDS)]


def test_a_pause_that_settles_the_canvas_is_not_yet_an_end(tmp_path, clock):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.append("flow-1", "component_added", "Added OpenAI", user_id="user-1")

    clock.now += svc.SETTLE_TIMEOUT + 1
    _, settled = svc.get_since("flow-1", 0.0)
    finished, _ = svc.finished_since("user-1", 0.0)

    assert settled is True
    assert finished == []


def test_an_end_written_late_is_still_reported(tmp_path, clock):
    # A worker stamps its event, then waits for the write lock while another
    # worker answers a poll. The event commits with a time before that poll.
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    _, cursor = svc.finished_since("user-1", 0.0)
    clock.now -= 2
    done = svc.append("flow-1", "flow_settled", "Done", user_id="user-1")
    clock.now += 2

    finished, _ = svc.finished_since("user-1", cursor)

    assert [(f.flow_id, f.finished_at) for f in finished] == [("flow-1", done.timestamp)]


def test_new_edits_after_an_end_start_a_new_run(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.append("flow-1", "flow_settled", "Done", user_id="user-1")
    _, cursor = svc.finished_since("user-1", 0.0)
    svc.append("flow-1", "component_added", "Added Prompt", user_id="user-1")

    working, _ = svc.finished_since("user-1", cursor)
    done = svc.append("flow-1", "flow_settled", "Done again", user_id="user-1")
    finished, _ = svc.finished_since("user-1", cursor)

    assert working == []
    assert [(f.flow_id, f.finished_at) for f in finished] == [("flow-1", done.timestamp)]


def test_finished_only_lists_the_users_own_work(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.append("flow-1", "flow_settled", "Done", user_id="user-2")
    svc.append("flow-2", "flow_settled", "Done")

    finished, _ = svc.finished_since("user-1", 0.0)

    assert finished == []


def test_finished_works_on_a_store_written_by_an_older_version(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    legacy = sqlite3.connect(str(cache / "flow_events.sqlite"))
    legacy.executescript(
        """
        CREATE TABLE flow_events (
            flow_id TEXT NOT NULL, ts REAL NOT NULL, type TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '', expires_at REAL NOT NULL
        );
        """
    )
    legacy.execute(
        "INSERT INTO flow_events VALUES (?, ?, ?, ?, ?)",
        ("flow-old", time.time(), "flow_settled", "", time.time() + 60),
    )
    legacy.commit()
    legacy.close()

    svc = FlowEventsService(cache_dir=cache)
    svc.append("flow-1", "flow_settled", "Done", user_id="user-1")
    finished, _ = svc.finished_since("user-1", 0.0)
    events, _ = svc.get_since("flow-old", 0.0)

    assert [f.flow_id for f in finished] == ["flow-1"]
    assert len(events) == 1


def test_two_workers_can_upgrade_the_same_store(tmp_path):
    class LateWorker(FlowEventsService):
        # Both workers read the old schema before either one adds the column.
        def _has_user_column(self) -> bool:
            return False

    cache = tmp_path / "cache"
    first = FlowEventsService(cache_dir=cache)
    second = LateWorker(cache_dir=cache)
    second.append("flow-1", "flow_settled", "Done", user_id="user-1")

    finished, _ = first.finished_since("user-1", 0.0)
    assert [f.flow_id for f in finished] == ["flow-1"]


def test_open_flows_lists_the_flow_the_person_has_open(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.mark_viewed("user-1", "flow-1", on_screen=True)

    assert [(f.flow_id, f.on_screen) for f in svc.open_flows("user-1")] == [("flow-1", True)]


def test_the_flow_on_screen_comes_before_one_in_a_hidden_tab(tmp_path, clock):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.mark_viewed("user-1", "on-screen", on_screen=True)
    clock.now += 1
    svc.mark_viewed("user-1", "hidden-tab", on_screen=False)

    assert [f.flow_id for f in svc.open_flows("user-1")] == ["on-screen", "hidden-tab"]


def test_a_flow_closed_a_while_ago_is_not_open(tmp_path, clock):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.mark_viewed("user-1", "flow-1", on_screen=True)

    clock.now += svc.OPEN_WINDOW_SECONDS + 1

    assert svc.open_flows("user-1") == []


def test_open_flows_are_per_user(tmp_path):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.mark_viewed("user-2", "flow-1", on_screen=True)

    assert svc.open_flows("user-1") == []


def test_a_steady_poll_writes_at_most_every_few_seconds(tmp_path, clock):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.mark_viewed("user-1", "flow-1", on_screen=True)
    first_seen = clock.now
    clock.now += 1
    svc.mark_viewed("user-1", "flow-1", on_screen=True)

    assert [f.seen_at for f in svc.open_flows("user-1")] == [first_seen]

    clock.now += svc.VIEW_WRITE_INTERVAL
    svc.mark_viewed("user-1", "flow-1", on_screen=True)
    assert [f.seen_at for f in svc.open_flows("user-1")] == [clock.now]


def test_a_tab_that_comes_into_view_is_written_at_once(tmp_path, clock):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc.mark_viewed("user-1", "flow-1", on_screen=False)
    clock.now += 1
    svc.mark_viewed("user-1", "flow-1", on_screen=True)

    assert [f.on_screen for f in svc.open_flows("user-1")] == [True]


def test_the_poll_memory_forgets_old_tabs(tmp_path, clock):
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc._VIEW_CACHE_LIMIT = 2
    svc.mark_viewed("user-1", "old-1", on_screen=True)
    svc.mark_viewed("user-1", "old-2", on_screen=True)
    clock.now += svc.TTL_SECONDS + 1
    svc.mark_viewed("user-1", "new", on_screen=True)

    assert list(svc._last_view_writes) == [("user-1", "new")]


def test_the_poll_memory_survives_polls_from_many_threads(tmp_path):
    # The routes run the service in worker threads, so one thread can prune while others record.
    svc = FlowEventsService(cache_dir=tmp_path / "cache")
    svc._VIEW_CACHE_LIMIT = 2
    svc.TTL_SECONDS = 1e9
    errors: list[BaseException] = []

    def poll(worker: int) -> None:
        try:
            for i in range(3000):
                svc._remember_view((f"user-{worker}", f"flow-{i}"), float(i), on_screen=True)
        except RuntimeError as exc:
            errors.append(exc)

    threads = [threading.Thread(target=poll, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
