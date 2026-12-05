"""GPT-Live sideband controller: the server side of a call with ``server_control``."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
from langflow.api.v1 import voice_live, voice_providers


class FakeSocket:
    """Plays scripted GPT-Live events, records what the server sends back."""

    def __init__(self, events):
        self.events = [json.dumps(e) for e in events]
        self.sent: list[dict] = []

    async def send(self, data):
        self.sent.append(json.loads(data))

    def __aiter__(self):
        return self._iter()

    async def _iter(self):
        for event in self.events:
            yield event
            # Let a handoff's answer task run, as real network gaps would.
            await asyncio.sleep(0)


def _attach(monkeypatch, socket):
    seen = {}

    class Connect:
        def __init__(self, url, additional_headers):
            seen["url"], seen["headers"] = url, additional_headers

        async def __aenter__(self):
            return socket

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(voice_providers.websockets, "connect", Connect)
    return seen


def _delta(kind, text, event_id):
    return {"type": f"session.{kind}_transcript.delta", "delta": text, "event_id": event_id}


async def test_sideband_answers_handoffs_and_saves_only_small_talk(monkeypatch):
    socket = FakeSocket(
        [
            _delta("input", "hi", "e1"),
            _delta("output", "Hello!", "e2"),
            _delta("input", "where is order 456", "e3"),
            {"type": "session.delegation.created", "event_id": "e4", "delegation": {"id": "del_1"}},
            _delta("output", "It ships Dec 9.", "e5"),
            _delta("input", "bye", "e6"),
            _delta("output", "Goodbye!", "e7"),
            _delta("output", "Goodbye!", "e7"),  # replayed on attach: ignored
            {"type": "session.closed", "event_id": "e8"},
        ]
    )
    seen = _attach(monkeypatch, socket)
    ask = AsyncMock(return_value="Order 456 ships Dec 9.")
    save_turn = AsyncMock()

    await voice_providers.GptLiveProvider().control(session_id="live_1", key="sk-test", ask=ask, save_turn=save_turn)

    assert seen["url"] == "wss://api.openai.com/v1/live/sessions/live_1/attach"
    assert seen["headers"] == {"Authorization": "Bearer sk-test"}
    ask.assert_awaited_once_with("where is order 456")
    assert {
        "type": "session.commentary.append",
        "event_id": "answer_del_1",
        "delegation_id": "del_1",
        "content": "Order 456 ships Dec 9.",
    } in socket.sent
    # The handed-off turn is saved by the flow run; the rest are saved here, the last one at close.
    assert [c.args for c in save_turn.await_args_list] == [("hi", "Hello!"), ("bye", "Goodbye!")]


async def test_sideband_handoff_with_no_words_asks_again_without_running_the_flow(monkeypatch):
    socket = FakeSocket([{"type": "session.delegation.created", "event_id": "e1", "delegation": {"id": "del_2"}}])
    _attach(monkeypatch, socket)
    ask = AsyncMock()

    await voice_providers.GptLiveProvider().control(session_id="s", key="k", ask=ask, save_turn=AsyncMock())

    ask.assert_not_awaited()
    assert socket.sent[0]["content"] == voice_providers.NO_QUESTION_REPLY


async def test_sideband_flow_failure_is_spoken_not_silent(monkeypatch):
    socket = FakeSocket(
        [
            _delta("input", "order 456?", "e1"),
            {"type": "session.delegation.created", "event_id": "e2", "delegation": {"id": "del_3"}},
        ]
    )
    _attach(monkeypatch, socket)

    await voice_providers.GptLiveProvider().control(
        session_id="s", key="k", ask=AsyncMock(side_effect=RuntimeError("boom")), save_turn=AsyncMock()
    )

    assert socket.sent[0]["content"] == "The flow failed to answer."


def _authorized_session(monkeypatch):
    user = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(voice_live, "_get_authorized_voice_flow", AsyncMock(return_value=SimpleNamespace(data=None)))
    monkeypatch.setattr(voice_live, "resolve_openai_key", AsyncMock(return_value="sk-test"))
    monkeypatch.setattr(voice_live, "release_db_transaction", AsyncMock())
    real_client = httpx.AsyncClient
    answer = {"session": {"id": "live_9"}, "transport": {"type": "webrtc", "sdp": "answer"}}
    monkeypatch.setattr(
        voice_providers.httpx,
        "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(lambda _r: httpx.Response(201, json=answer)), **kw),
    )
    started = []
    monkeypatch.setattr(voice_live, "run_in_background", lambda coro, name: (started.append(name), coro.close()))
    return user, started


async def test_server_control_starts_the_call_controller(monkeypatch):
    user, started = _authorized_session(monkeypatch)

    result = await voice_live.create_live_session(
        uuid4(), voice_live.LiveSessionRequest(sdp="offer", server_control=True), user, SimpleNamespace(), None
    )

    assert result["server_control"] is True
    assert result["transport"]["sdp"] == "answer"
    assert started == ["voice-call-live_9"]


async def test_without_server_control_no_controller_runs(monkeypatch):
    user, started = _authorized_session(monkeypatch)

    result = await voice_live.create_live_session(
        uuid4(), voice_live.LiveSessionRequest(sdp="offer"), user, SimpleNamespace(), None
    )

    assert "server_control" not in result
    assert started == []
