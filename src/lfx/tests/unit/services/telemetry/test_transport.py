import asyncio
import json
import threading
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest
from lfx.services.telemetry.identity import get_hashed_user_id, get_installation_user_id, get_or_create_anonymous_id
from lfx.services.telemetry.schema import ExceptionPayload
from lfx.services.telemetry.transport import SegmentTransport


def _transport(tmp_path, **overrides) -> SegmentTransport:
    options = {
        "base_url": "https://api.segment.test/v1/track",
        "write_key": "test-key",
        "do_not_track": False,
        "edition": "opensource",
        "common_fields": {"productVersion": "0.0.0-test", "osName": "testos"},
        "config_dir": tmp_path,
    }
    options.update(overrides)
    return SegmentTransport(**options)


def _payload() -> ExceptionPayload:
    return ExceptionPayload(
        exception_type="ValueError",
        exception_message="Test error",
        exception_context="handler",
        stack_trace_hash="abc123",
    )


@pytest.fixture
def captured_requests(monkeypatch) -> list[dict]:
    requests: list[dict] = []
    real_client = httpx.AsyncClient

    def capture(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200)

    monkeypatch.setattr(
        "lfx.services.telemetry.transport.httpx",
        SimpleNamespace(AsyncClient=lambda **kwargs: real_client(transport=httpx.MockTransport(capture), **kwargs)),
    )
    return requests


@pytest.mark.parametrize("overrides", [{"do_not_track": True}, {"write_key": ""}, {"write_key": None}])
def test_disabled_transport_creates_no_identity(tmp_path, overrides) -> None:
    transport = _transport(tmp_path, **overrides)

    assert not transport.enabled
    assert transport.anonymous_id == ""
    assert not (tmp_path / "telemetry_id").exists()


def test_installation_identity_comes_from_the_config_dir(tmp_path) -> None:
    transport = _transport(tmp_path)

    assert transport.anonymous_id
    assert transport.anonymous_id == get_or_create_anonymous_id(tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [{"do_not_track": True}, {"write_key": ""}])
async def test_disabled_transport_queues_nothing(tmp_path, overrides) -> None:
    transport = _transport(tmp_path, **overrides)

    await transport.enqueue(_payload(), "exception")

    assert transport.queue.empty()


def test_body_carries_the_caller_common_fields_and_settings(tmp_path) -> None:
    transport = _transport(tmp_path, edition="enterprise")

    body = transport.build_body(_payload(), "exception")

    assert body["anonymousId"] == transport.anonymous_id
    assert body["userId"] == get_hashed_user_id(transport.anonymous_id)
    assert body["event"] == "Ended Process"
    properties = body["properties"]
    assert properties["productVersion"] == "0.0.0-test"
    assert properties["osName"] == "testos"
    assert properties["productPlanName"] == "enterprise"
    assert properties["instanceId"] == transport.anonymous_id
    assert properties["subscriptionId"] == transport.anonymous_id
    assert properties["object"] == "exception"
    assert properties["processType"] == "Langflow Exception"


def test_event_anonymous_id_gives_the_event_its_own_identity(tmp_path) -> None:
    transport = _transport(tmp_path)
    user_id = get_installation_user_id(UUID(int=1), transport.anonymous_id)

    body = transport.build_body(_payload(), "email", user_id=user_id, anonymous_id="event-identity")

    assert body["anonymousId"] == "event-identity"
    assert body["userId"] == get_hashed_user_id("event-identity")
    assert body["properties"]["instanceId"] == "event-identity"
    assert body["properties"]["subscriptionId"] == "event-identity"
    assert body["event"] == "UI Interaction"
    assert body["properties"]["action"] == "registered"


@pytest.mark.parametrize("user_id", [None, "not-an-installation-user-id", get_hashed_user_id("legacy-username")])
def test_only_installation_user_ids_are_sent(tmp_path, user_id) -> None:
    transport = _transport(tmp_path)

    body = transport.build_body(_payload(), "exception", user_id=user_id)

    assert body["userId"] == get_hashed_user_id(transport.anonymous_id)


def test_installation_user_id_is_sent(tmp_path) -> None:
    transport = _transport(tmp_path)
    user_id = get_installation_user_id(UUID(int=1), transport.anonymous_id)

    body = transport.build_body(_payload(), "exception", user_id=user_id)

    assert body["userId"] == user_id


@pytest.mark.asyncio
async def test_worker_sends_queued_events_and_stop_closes_the_queue(tmp_path, captured_requests) -> None:
    transport = _transport(tmp_path)
    user_id = get_installation_user_id(UUID(int=1), transport.anonymous_id)
    transport.start()

    await transport.enqueue(_payload(), "exception", user_id=user_id)
    await transport.stop()
    await transport.enqueue(_payload(), "exception")

    assert [request["userId"] for request in captured_requests] == [user_id]
    assert captured_requests[0]["event"] == "Ended Process"
    assert transport.queue.empty()
    assert not transport.running
    assert transport.client is None
    assert transport.worker_task is None


@pytest.mark.asyncio
async def test_restart_accepts_events_again(tmp_path, captured_requests) -> None:
    transport = _transport(tmp_path)
    transport.start()
    await transport.stop()

    transport.start()
    await transport.enqueue(_payload(), "exception")
    await transport.stop()

    assert len(captured_requests) == 1


def test_restart_on_another_event_loop_sends_again(tmp_path, captured_requests) -> None:
    transport = _transport(tmp_path)

    async def run_once() -> None:
        transport.start()
        await transport.enqueue(_payload(), "exception")
        await asyncio.sleep(0.05)
        await transport.stop()

    asyncio.run(run_once())
    second_loop = threading.Thread(target=lambda: asyncio.run(run_once()), daemon=True)
    second_loop.start()
    try:
        second_loop.join(timeout=5)
        assert not second_loop.is_alive()
    finally:
        transport.running = False
        second_loop.join(timeout=5)
    assert len(captured_requests) == 2


@pytest.mark.asyncio
async def test_stop_does_not_wait_when_the_client_could_not_be_built(tmp_path, monkeypatch) -> None:
    def client_without_socks_support(**_kwargs):
        msg = "Using SOCKS proxy, but the 'socksio' package is not installed."
        raise ImportError(msg)

    monkeypatch.setattr(
        "lfx.services.telemetry.transport.httpx", SimpleNamespace(AsyncClient=client_without_socks_support)
    )
    transport = _transport(tmp_path)

    with pytest.raises(ImportError):
        transport.start()
    await transport.enqueue(_payload(), "exception")
    await asyncio.wait_for(transport.stop(), timeout=1)

    assert not transport.running


@pytest.mark.asyncio
async def test_worker_hands_queued_events_to_the_caller(tmp_path, captured_requests) -> None:
    delivered = []

    async def deliver(payload, path, user_id):
        delivered.append((type(payload).__name__, path, user_id))

    transport = _transport(tmp_path, deliver=deliver)
    transport.start()
    await transport.enqueue(_payload(), "exception", user_id="queued-user")
    await transport.stop()

    assert delivered == [("ExceptionPayload", "exception", "queued-user")]
    assert captured_requests == []
