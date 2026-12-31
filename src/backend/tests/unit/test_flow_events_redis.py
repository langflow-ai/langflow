"""With a Redis cache, every replica shares the open flows, the page requests, and the agent events.

Each replica keeps its own SQLite store under its cache folder otherwise, so behind a
Kubernetes Service a poll and the agent's call can land on pods that never see each other.
"""

from types import SimpleNamespace

import fakeredis
import pytest
import redis
from langflow.services.flow_events.factory import FlowEventsServiceFactory
from langflow.services.flow_events.service import FlowEventsService


class _Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def time(self) -> float:
        return self.now


def _shared_redis(server: fakeredis.FakeServer, connections: list[dict]) -> type:
    """A Redis class whose every client, from a URL or a host, talks to one fake server."""

    class SharedRedis(fakeredis.FakeRedis):
        def __init__(self, *args, **kwargs) -> None:
            connections.append({k: kwargs.get(k) for k in ("url", "host", "port", "db", "decode_responses")})
            for name in ("url", "host", "port", "db"):
                kwargs.pop(name, None)
            super().__init__(*args, server=server, **kwargs)

        @classmethod
        def from_url(cls, url, **kwargs):
            return cls(url=url, **kwargs)

    return SharedRedis


def _settings(cache_dir, *, cache_type="redis", redis_url="redis://cache:6379/2") -> SimpleNamespace:
    return SimpleNamespace(
        settings=SimpleNamespace(
            cache_type=cache_type,
            cache_dir=str(cache_dir),
            redis_url=redis_url,
            redis_host="cache-host",
            redis_port=6380,
            redis_db=3,
        )
    )


@pytest.fixture
def server():
    return fakeredis.FakeServer()


@pytest.fixture
def connections(monkeypatch, server):
    made: list[dict] = []
    monkeypatch.setattr(redis, "Redis", _shared_redis(server, made))
    return made


@pytest.fixture
def pods(tmp_path, connections):  # noqa: ARG001
    factory = FlowEventsServiceFactory()
    return factory.create(_settings(tmp_path / "pod-a")), factory.create(_settings(tmp_path / "pod-b"))


@pytest.fixture
def clock(monkeypatch):
    from langflow.services.flow_events import redis_service

    fake = _Clock(1_000.0)
    monkeypatch.setattr(redis_service, "time", fake)
    return fake


def test_two_replicas_share_the_open_flows(pods):
    pod_a, pod_b = pods
    pod_a.mark_viewed("user-1", "flow-1", on_screen=True)

    assert [(f.flow_id, f.on_screen) for f in pod_b.open_flows("user-1")] == [("flow-1", True)]


def test_a_page_request_made_on_one_replica_is_taken_on_the_other(pods):
    pod_a, pod_b = pods
    request = pod_b.request_navigation("user-1", "settings")

    assert [r.id for r in pod_a.pending_navigation("user-1")] == [request.id]
    assert pod_a.claim_navigation("user-1", request.id, "opened") is not None
    assert pod_b.get_navigation("user-1", request.id).outcome == "opened"
    assert pod_b.pending_navigation("user-1") == []


def test_only_the_first_tab_takes_a_request_across_replicas(pods):
    pod_a, pod_b = pods
    request = pod_a.request_navigation("user-1", "flow", "flow-1")

    first = pod_b.claim_navigation("user-1", request.id, "opened")
    second = pod_a.claim_navigation("user-1", request.id, "unavailable")

    assert first is not None
    assert first.flow_id == "flow-1"
    assert second is None
    assert pod_a.get_navigation("user-1", request.id).outcome == "opened"


def test_agent_events_written_on_one_replica_reach_the_other(pods):
    pod_a, pod_b = pods
    pod_a.append("flow-1", "component_added", "Added OpenAI", user_id="user-1")
    pod_b.append("flow-1", "flow_settled", "Done", user_id="user-1")

    events, settled = pod_a.get_since("flow-1", 0.0)
    finished, _ = pod_a.finished_since("user-1", 0.0)

    assert [e.summary for e in events] == ["Added OpenAI", "Done"]
    assert settled is True
    assert [f.flow_id for f in finished] == ["flow-1"]


def test_the_redis_url_wins_over_the_host(pods, connections):
    assert pods
    assert connections[0]["url"] == "redis://cache:6379/2"
    assert connections[0]["decode_responses"] is True


def test_without_a_url_the_redis_host_port_and_db_are_used(tmp_path, connections):
    FlowEventsServiceFactory().create(_settings(tmp_path / "pod", redis_url=None))

    assert (connections[0]["host"], connections[0]["port"], connections[0]["db"]) == ("cache-host", 6380, 3)


@pytest.mark.parametrize("cache_type", ["async", "memory"])
def test_an_in_memory_cache_keeps_the_local_store(tmp_path, connections, cache_type):
    service = FlowEventsServiceFactory().create(_settings(tmp_path / "pod", cache_type=cache_type))

    assert type(service) is FlowEventsService
    assert connections == []


def test_events_come_back_in_the_order_they_were_written(pods, clock):
    pod_a, pod_b = pods
    for i in range(5):
        (pod_a if i % 2 else pod_b).append("flow-1", "component_added", f"Event {i}")

    events, _ = pod_a.get_since("flow-1", 0.0)

    assert [e.summary for e in events] == [f"Event {i}" for i in range(5)]
    assert {e.timestamp for e in events} == {clock.now}


def test_since_returns_only_later_events(pods, clock):
    pod_a, _ = pods
    first = pod_a.append("flow-1", "component_added", "First")
    clock.now += 1
    pod_a.append("flow-1", "component_added", "Second: with a colon")

    events, settled = pod_a.get_since("flow-1", first.timestamp)

    assert [e.summary for e in events] == ["Second: with a colon"]
    assert settled is False


def test_settle_rules_match_the_local_store(pods, clock):
    pod_a, _ = pods
    assert pod_a.get_since("flow-1", 0.0) == ([], True)

    pod_a.append("flow-1", "component_added", "Added")
    clock.now += pod_a.SETTLE_TIMEOUT
    _, settled_by_quiet = pod_a.get_since("flow-1", clock.now)

    clock.now += 1
    pod_a.append("flow-1", "flow_settled", "Done")
    clock.now += 1
    _, settled_before_cursor = pod_a.get_since("flow-1", clock.now)

    assert settled_by_quiet is True
    assert settled_before_cursor is False


def test_events_expire_after_the_ttl(pods, clock):
    pod_a, pod_b = pods
    pod_a.append("flow-1", "component_added", "Old")
    clock.now += pod_a.TTL_SECONDS + 1
    pod_a.append("flow-1", "component_added", "New")

    events, _ = pod_b.get_since("flow-1", 0.0)

    assert [e.summary for e in events] == ["New"]


def test_each_flow_keeps_only_its_newest_events(pods):
    pod_a, _ = pods
    pod_a.MAX_EVENTS_PER_FLOW = 5
    for i in range(10):
        pod_a.append("flow-1", "component_added", f"Event {i}")
    pod_a.append("flow-2", "component_added", "Other flow")

    events, _ = pod_a.get_since("flow-1", 0.0)
    other, _ = pod_a.get_since("flow-2", 0.0)

    assert [e.summary for e in events] == [f"Event {i}" for i in range(5, 10)]
    assert [e.summary for e in other] == ["Other flow"]


def test_an_unknown_event_type_is_refused(pods):
    pod_a, _ = pods

    with pytest.raises(ValueError, match="Invalid event type"):
        pod_a.append("flow-1", "dropped_table", "")


def test_finished_after_the_agent_goes_quiet_and_only_for_its_user(pods, clock):
    pod_a, pod_b = pods
    last = pod_a.append("flow-1", "component_added", "Added", user_id="user-1")
    pod_a.append("flow-2", "component_added", "Someone else", user_id="user-2")

    clock.now += pod_a.NOTICE_QUIET_SECONDS - 1
    still_working, _ = pod_b.finished_since("user-1", 0.0)
    clock.now += 1
    finished, cursor = pod_b.finished_since("user-1", 0.0)

    assert still_working == []
    assert [(f.flow_id, f.finished_at) for f in finished] == [("flow-1", last.timestamp + pod_a.NOTICE_QUIET_SECONDS)]
    assert cursor == clock.now - pod_a.CURSOR_GRACE_SECONDS


def test_open_flows_order_window_and_owner(pods, clock):
    pod_a, pod_b = pods
    pod_a.mark_viewed("user-1", "hidden-tab", on_screen=False)
    clock.now += 1
    pod_b.mark_viewed("user-1", "on-screen", on_screen=True)
    pod_b.mark_viewed("user-2", "not-mine", on_screen=True)

    assert [f.flow_id for f in pod_a.open_flows("user-1")] == ["on-screen", "hidden-tab"]

    clock.now += pod_a.OPEN_WINDOW_SECONDS + 1
    assert pod_a.open_flows("user-1") == []


def test_a_steady_poll_writes_at_most_every_few_seconds(pods, clock):
    pod_a, pod_b = pods
    pod_a.mark_viewed("user-1", "flow-1", on_screen=True)
    first_seen = clock.now
    clock.now += 1
    pod_a.mark_viewed("user-1", "flow-1", on_screen=True)

    assert [f.seen_at for f in pod_b.open_flows("user-1")] == [first_seen]

    pod_a.mark_viewed("user-1", "flow-1", on_screen=False)
    assert [f.on_screen for f in pod_b.open_flows("user-1")] == [False]


def test_a_page_request_is_private_to_its_user(pods):
    pod_a, pod_b = pods
    request = pod_a.request_navigation("user-1", "settings")

    assert pod_b.pending_navigation("user-2") == []
    assert pod_b.get_navigation("user-2", request.id) is None
    assert pod_b.claim_navigation("user-2", request.id, "opened") is None
    assert pod_b.get_navigation("user-1", request.id).outcome is None


def test_an_expired_request_cannot_be_taken_and_ends_up_gone(pods, clock):
    pod_a, pod_b = pods
    request = pod_a.request_navigation("user-1", "settings")
    clock.now += pod_a.NAVIGATION_TTL_SECONDS + 1

    assert pod_b.pending_navigation("user-1") == []
    assert pod_b.claim_navigation("user-1", request.id, "opened") is None
    assert pod_b.get_navigation("user-1", request.id).status(clock.now) == "expired"

    clock.now += pod_a.NAVIGATION_TTL_SECONDS
    pod_a.request_navigation("user-1", "files")
    assert pod_b.get_navigation("user-1", request.id) is None


def test_every_key_expires_on_its_own(pods, server):
    pod_a, _ = pods
    pod_a.append("flow-1", "component_added", "Added", user_id="user-1")
    pod_a.mark_viewed("user-1", "flow-1", on_screen=True)
    pod_a.request_navigation("user-1", "settings")

    client = fakeredis.FakeRedis(server=server)
    keys = client.keys("*")

    assert keys
    assert all(client.pttl(key) > 0 for key in keys if not key.endswith(b":seq"))
