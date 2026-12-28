"""Exercise the Playground voice WebSocket with scripted OpenAI events."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks, WebSocketDisconnect
from langflow.api.build import create_flow_response
from langflow.api.v1 import voice_mode

FLOW_RESULT = "Should we meet at 3? Read this question, too."


@pytest.fixture
def voice_turn(monkeypatch):
    user = SimpleNamespace(id=uuid4())
    flow = SimpleNamespace(id=uuid4(), folder_id=uuid4(), workspace_id=uuid4())
    monkeypatch.setattr(voice_mode, "get_current_user_for_websocket", AsyncMock(return_value=user))
    monkeypatch.setattr(voice_mode, "_get_authorized_voice_flow", AsyncMock(return_value=flow))
    monkeypatch.setattr(voice_mode, "authenticate_and_get_openai_key", AsyncMock(return_value=(user, "test-key")))
    monkeypatch.setattr(voice_mode, "tts_config_cache", {})

    flow_result = SimpleNamespace(text=FLOW_RESULT)

    async def flow_events():
        for text in ("Intermediate result", flow_result.text):
            data = {"build_data": {"data": {"results": {"message": {"text": text}}}}}
            yield json.dumps({"event": "end_vertex", "data": data})

    build = AsyncMock(return_value=SimpleNamespace(body_iterator=flow_events(), on_disconnect=AsyncMock()))
    monkeypatch.setattr(voice_mode, "build_flow_and_stream", build)

    transcription = MagicMock()
    speech = MagicMock()
    connect = Mock(side_effect=[transcription, speech])
    monkeypatch.setattr(voice_mode.websockets, "connect", connect)
    mic = asyncio.Event()
    finished = asyncio.Event()
    sent = []
    received = []

    async def send(payload):
        sent.append(json.loads(payload))
        if sent[-1]["type"] == "input_audio_buffer.append":
            mic.set()

    async def recv():
        await mic.wait()
        mic.clear()
        return json.dumps({"type": "conversation.item.input_audio_transcription.completed", "transcript": "Hello"})

    transcription.__aenter__.return_value = SimpleNamespace(send=send, recv=recv, close=AsyncMock())
    speech_socket = AsyncMock()
    speech.__aenter__.return_value = speech_socket

    async def run(settings, *, send_to_browser=None):
        async def send_text(payload):
            event = json.loads(payload)
            received.append(event)
            if event["type"] in {"response.audio.delta", "error"}:
                finished.set()

        messages = iter([settings, {"type": "input_audio_buffer.append", "audio": "AAA="}])

        async def receive_text():
            if message := next(messages, None):
                return json.dumps(message)
            await finished.wait()
            raise WebSocketDisconnect

        client = AsyncMock(receive_text=receive_text, send_text=send_to_browser or send_text)
        async with asyncio.timeout(5):
            await voice_mode.flow_tts_websocket(client, str(flow.id), BackgroundTasks(), AsyncMock(), "session")

    return SimpleNamespace(
        run=run,
        connect=connect,
        sent=sent,
        received=received,
        build=build,
        flow_result=flow_result,
        speech=speech_socket,
        user=user,
        disconnect=finished.set,
    )


@pytest.mark.parametrize(
    ("flow_result", "transcript"),
    [
        (FLOW_RESULT, "should we meet at 3?  Read this question, too."),
        (FLOW_RESULT, "Should we meet at 3? Read this question too."),
        ("Great! Let's go.", "Great. Let's go."),
        ("No more treatment.", "No, more treatment."),
        ("No, more treatment.", "No more treatment."),
        ("Ready? Yes... Go!", "Ready. Yes, go."),
        ("- First item\n- Second item", "First item. Second item."),
        ("## Next steps\nRun the tests.", "Next steps. Run the tests."),
        ("The build passed \u2014 ship it.", "The build passed, ship it."),
        ("Ready\u2014set\u2014go!", "Ready, set, go."),
        ("## **Supplies**\n- Paper\n  * Pens\n  + Ink\n• Clips", "Supplies. Paper, pens, ink, clips."),
        ("**Result:** 3.5, as expected.", "Result 3.5 as expected."),
        ("The answer is “yes”…", "The answer is yes."),
        ("**Approved**", "Approved."),
        ("**Answer:** 2*3 is 6.", "Answer: 2*3 is 6."),
        ("**Approved** for `staging`.", "Approved for staging."),
        ("The answer is “3”.", "The answer is 3."),
        ('The answer is "3".', "The answer is 3."),
        ("O\u2019Neil", "O'Neil"),
        ("***Approved***", "Approved."),
        ("**_Approved_**", "Approved."),
        ("**A _short_ answer**", "A short answer."),
        ("A _short_ **answer**.", "A short answer."),
        ("«Café»\uff1f", "Cafe\u0301!"),
    ],
)
async def test_flow_tts_plays_only_the_completed_flow_result(voice_turn, flow_result, transcript):
    voice_turn.flow_result.text = flow_result
    events = [
        json.dumps({"type": "session.created"}),
        json.dumps({"type": "response.output_audio.delta", "delta": "AQA="}),
        json.dumps({"type": "response.output_audio_transcript.delta", "delta": "unused"}),
        json.dumps({"type": "response.output_audio.delta", "delta": "AgA="}),
        json.dumps(
            {
                "type": "response.output_audio_transcript.done",
                "transcript": transcript,
            }
        ),
        json.dumps({"type": "response.done", "response": {"status": "completed"}}),
    ]
    voice_turn.speech.recv.side_effect = events
    await voice_turn.run({"type": "voice.settings", "voice": "sage"})

    transcription, speech = voice_turn.connect.call_args_list
    assert transcription.args == ("wss://api.openai.com/v1/realtime?intent=transcription",)
    assert speech.args == ("wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1-mini",)
    for connection in (transcription, speech):
        assert connection.kwargs["additional_headers"] == {"Authorization": "Bearer test-key"}

    update, audio = voice_turn.sent
    assert update["type"] == "session.update"
    assert update["session"]["type"] == "transcription"
    mic = update["session"]["audio"]["input"]
    assert mic["format"] == {"type": "audio/pcm", "rate": 24000}
    assert mic["transcription"] == {"model": "gpt-transcribe", "language": "en"}
    assert mic["turn_detection"]["type"] == "server_vad"
    assert mic["noise_reduction"] == {"type": "near_field"}
    assert audio == {"type": "input_audio_buffer.append", "audio": "AAA="}
    assert voice_turn.build.await_args.kwargs["inputs"].input_value == "Hello"

    voice_turn.build.return_value.on_disconnect.assert_not_awaited()
    voice_turn.speech.send.assert_awaited_once()
    request = json.loads(voice_turn.speech.send.await_args.args[0])
    assert request["type"] == "response.create"
    response = request["response"]
    assert response["conversation"] == "none"
    assert response["input"] == [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": flow_result}]}
    ]
    assert flow_result not in response["instructions"]
    assert response["output_modalities"] == ["audio"]
    assert response["audio"]["output"] == {"voice": "sage", "format": mic["format"]}
    assert [event["type"] for event in voice_turn.received[1:3]] == ["flow.build.progress"] * 2
    assert voice_turn.speech.recv.await_count == len(events)
    assert voice_turn.received[3:] == [{"type": "response.audio.delta", "delta": "AQACAA=="}]


@pytest.mark.parametrize(
    ("transcript", "status"),
    [
        (FLOW_RESULT, "failed"),
        (FLOW_RESULT, "incomplete"),
        (FLOW_RESULT, "cancelled"),
        (None, "completed"),
        (FLOW_RESULT + " An extra sentence.", "completed"),
        (FLOW_RESULT.replace("3", "4"), "completed"),
        (FLOW_RESULT.replace("3", "-3"), "completed"),
        (FLOW_RESULT.replace("3", ".3"), "completed"),
        ("Yes, let's meet.", "completed"),
    ],
)
async def test_flow_tts_discards_audio_from_failed_or_changed_replies(voice_turn, transcript, status):
    events = [{"type": "response.output_audio.delta", "delta": "AQA="}]
    if transcript is not None:
        events.append({"type": "response.output_audio_transcript.done", "transcript": transcript})
    events.append({"type": "response.done", "response": {"status": status}})
    voice_turn.speech.recv.side_effect = [json.dumps(event) for event in events]
    await voice_turn.run({"type": "voice.settings"})
    assert [event["type"] for event in voice_turn.received[3:]] == ["error"]


@pytest.mark.parametrize(
    ("flow_result", "transcript"),
    [
        ("The value is 10².", "The value is 102."),
        ("Prüfen Sie die Maße", "Prüfen Sie die Masse"),
        ("2*3*4", "234"),
        ("2**3**4", "234"),
        ("x*y*z", "xyz"),
        ("O\u2019Neil", "O Neil"),
        ("**Answer:** 2*3*4", "Answer: 234"),
        ('Cut at 12" from the edge', "Cut at 12 from the edge"),
        ("Measure 3' above ground", "Measure 3 above ground"),
        ("...", "?"),
        ("2 ** 3", "2 3"),
        ("The value is 3.5.", "The value is 3,5."),
        ("The value is 1,000.", "The value is 1 000."),
        ("Meet at 9:30.", "Meet at 9 30."),
        ("x != y", "x = y"),
        ("Thanks, everyone!", "Thanks!"),
        ("- First item\n- Second item", "First item."),
        ("## Total\n- Cost is $5.", "Total. Cost is $6."),
        ("-3 degrees", "3 degrees"),
        ("- 3", "3"),
        ("- $5", "$5"),
        ("5 - 3", "5 3"),
        ("#42 is ready", "42 is ready"),
        ("Ready\u2014set", "Readyset"),
        ("3\u20145", "3 5"),
    ],
)
async def test_flow_tts_rejects_changes_to_spoken_content(voice_turn, flow_result, transcript):
    voice_turn.flow_result.text = flow_result
    voice_turn.speech.recv.side_effect = [
        json.dumps({"type": "response.output_audio.delta", "delta": "AQA="}),
        json.dumps({"type": "response.output_audio_transcript.done", "transcript": transcript}),
        json.dumps({"type": "response.done", "response": {"status": "completed"}}),
    ]
    await voice_turn.run({"type": "voice.settings"})
    assert [event["type"] for event in voice_turn.received[3:]] == ["error"]


async def test_flow_tts_starts_build_while_transcript_notification_is_blocked(voice_turn, monkeypatch):
    monkeypatch.setattr(voice_mode, "VOICE_IO_TIMEOUT_SECONDS", 0.02)
    blocked = asyncio.Event()

    async def stalled_write(_payload):
        blocked.set()
        await asyncio.Event().wait()

    await voice_turn.run({"type": "voice.settings"}, send_to_browser=stalled_write)
    assert blocked.is_set()
    voice_turn.build.assert_awaited_once()
    voice_turn.connect.assert_called_once()


@pytest.mark.parametrize("disconnect", [True, False], ids=["browser_disconnect", "progress_timeout"])
async def test_flow_tts_cancels_unfinished_build(voice_turn, monkeypatch, disconnect):
    monkeypatch.setattr(voice_mode, "VOICE_IO_TIMEOUT_SECONDS", 0.05)
    queue = asyncio.Queue()
    queue.put_nowait(("start", b'{"event":"start"}', time.time()))
    producer = asyncio.create_task(asyncio.Event().wait())
    manager = Mock()
    voice_turn.build.return_value = await create_flow_response(queue, manager, producer)

    async def stall_progress(payload):
        if json.loads(payload)["type"] == "flow.build.progress":
            if disconnect:
                voice_turn.disconnect()
            await asyncio.Event().wait()

    try:
        await voice_turn.run({"type": "voice.settings"}, send_to_browser=stall_progress)
        assert producer.cancelled()
        manager.on_end.assert_called_once_with(data={})
        voice_turn.connect.assert_called_once()
    finally:
        producer.cancel()
        await asyncio.gather(producer, return_exceptions=True)


@pytest.mark.parametrize("blocked_event", ["start", "end_vertex", "end"])
async def test_flow_tts_delivers_unsaved_result_after_a_stalled_progress_update(voice_turn, monkeypatch, blocked_event):
    monkeypatch.setattr(voice_mode, "VOICE_IO_TIMEOUT_SECONDS", 0.05)
    completed = asyncio.Event()
    delivered = []

    async def build_events():
        yield json.dumps({"event": "start"})
        data = {"build_data": {"data": {"results": {"message": {"text": FLOW_RESULT}}}}}
        yield json.dumps({"event": "end_vertex", "data": data})
        yield json.dumps({"event": "end"})
        completed.set()

    async def slow_browser(payload):
        event = json.loads(payload)
        if event["type"] == "flow.build.progress" and event["data"]["event"] == blocked_event:
            await completed.wait()
            # Longer than the provider I/O deadline but within the browser's write budget.
            await asyncio.sleep(0.06)
        delivered.append(event)
        if event["type"] in {"response.audio.delta", "error"}:
            voice_turn.disconnect()

    voice_turn.build.return_value.body_iterator = build_events()
    voice_turn.speech.recv.side_effect = [
        json.dumps({"type": "response.output_audio.delta", "delta": "AQA="}),
        json.dumps({"type": "response.output_audio_transcript.done", "transcript": FLOW_RESULT}),
        json.dumps({"type": "response.done", "response": {"status": "completed"}}),
    ]
    await voice_turn.run({"type": "voice.settings"}, send_to_browser=slow_browser)
    assert completed.is_set()
    assert [event["data"]["event"] for event in delivered if event["type"] == "flow.build.progress"] == [
        "start",
        "end_vertex",
        "end",
    ]
    assert delivered[-1] == {"type": "response.audio.delta", "delta": "AQA="}
    voice_turn.build.return_value.on_disconnect.assert_not_awaited()


@pytest.mark.parametrize("blocked_event", ["end_vertex", "end"])
async def test_flow_tts_never_plays_speech_after_losing_build_state(voice_turn, monkeypatch, blocked_event):
    monkeypatch.setattr(voice_mode, "VOICE_IO_TIMEOUT_SECONDS", 0.02)
    delivered = []

    async def events():
        yield json.dumps({"event": "start"})
        data = {"build_data": {"data": {"results": {"message": {"text": FLOW_RESULT}}}}}
        yield json.dumps({"event": "end_vertex", "data": data})
        yield json.dumps({"event": "end"})

    async def blocked_browser(payload):
        event = json.loads(payload)
        if event["type"] == "flow.build.progress" and event["data"]["event"] == blocked_event:
            await asyncio.Event().wait()
        delivered.append(event)
        if event["type"] in {"response.audio.delta", "error"}:
            voice_turn.disconnect()

    voice_turn.build.return_value.body_iterator = events()
    voice_turn.speech.recv.return_value = json.dumps({"type": "error"})
    await voice_turn.run({"type": "voice.settings"}, send_to_browser=blocked_browser)
    assert delivered[-1]["type"] == "flow.build.progress"
    assert delivered[-1]["data"]["event"] == ("start" if blocked_event == "end_vertex" else "end_vertex")
    voice_turn.connect.assert_called_once()


async def test_flow_tts_bounds_progress_when_the_browser_stays_blocked(voice_turn, monkeypatch):
    monkeypatch.setattr(voice_mode, "VOICE_IO_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(voice_mode, "VOICE_PROGRESS_QUEUE_SIZE", 1)
    produced = []
    writes = []

    async def build_events():
        for vertex in range(100):
            produced.append(vertex)
            yield json.dumps({"event": "start_vertex", "vertex_id": vertex})

    async def blocked_browser(payload):
        event = json.loads(payload)
        if event["type"] == "flow.build.progress":
            writes.append(event["data"]["vertex_id"])
            await asyncio.Event().wait()

    voice_turn.build.return_value.body_iterator = build_events()
    await voice_turn.run({"type": "voice.settings"}, send_to_browser=blocked_browser)
    assert writes == [0]
    # Besides the in-flight write, only one queued and one pending put are possible.
    assert len(produced) <= 3
    voice_turn.build.return_value.on_disconnect.assert_awaited_once()
    voice_turn.connect.assert_called_once()


async def test_flow_tts_limits_buffered_audio(voice_turn, monkeypatch):
    monkeypatch.setattr(voice_mode, "OPENAI_SPEECH_MAX_BYTES", 2)
    voice_turn.speech.recv.side_effect = [
        json.dumps({"type": "response.output_audio.delta", "delta": "AQA="}),
        json.dumps({"type": "response.output_audio.delta", "delta": "AgA="}),
    ]
    await voice_turn.run({"type": "voice.settings"})
    assert [event["type"] for event in voice_turn.received[3:]] == ["error"]


async def test_flow_tts_events_do_not_reset_the_deadline(voice_turn, monkeypatch):
    monkeypatch.setattr(voice_mode, "OPENAI_SPEECH_TIMEOUT_SECONDS", 0.02)

    async def recv():
        await asyncio.sleep(0)
        return json.dumps({"type": "response.output_audio_transcript.delta", "delta": "still going"})

    voice_turn.speech.recv.side_effect = recv
    await voice_turn.run({"type": "voice.settings"})
    assert [event["type"] for event in voice_turn.received[3:]] == ["error"]


@pytest.mark.parametrize(
    "failure",
    [
        {"type": "error", "error": {"message": "private provider details"}},
        {"type": "response.done", "response": {"status": "failed"}},
        {"type": "response.done", "response": {"status": "completed"}},
        {"type": "response.output_audio.delta", "delta": "!!!!"},
        TimeoutError(),
    ],
)
async def test_flow_tts_reports_speech_errors(voice_turn, failure):
    voice_turn.speech.recv.side_effect = [json.dumps(failure) if isinstance(failure, dict) else failure]
    await voice_turn.run({"type": "voice.settings"})
    assert voice_turn.received[-1]["type"] == "error"
    assert voice_turn.received[-1]["code"] == "speech_generation_failed"
    assert voice_turn.received[-1]["error"]["message"] == "OpenAI speech generation failed."


async def test_flow_tts_disconnect_cancels_pending_speech(voice_turn):
    canceled = asyncio.Event()

    async def recv():
        if voice_turn.speech.recv.await_count == 1:
            return json.dumps({"type": "response.output_audio.delta", "delta": "AgA="})
        voice_turn.disconnect()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            canceled.set()
            raise

    voice_turn.speech.recv.side_effect = recv
    await voice_turn.run({"type": "voice.settings"})
    assert canceled.is_set()
    assert not any(event["type"] == "response.audio.delta" for event in voice_turn.received)


async def test_flow_tts_elevenlabs_only_uses_openai_for_transcription(voice_turn, monkeypatch):
    generate = Mock(return_value=[b"\x02\x00"])
    lookup = AsyncMock(return_value=SimpleNamespace(generate=generate))
    monkeypatch.setattr(voice_mode, "get_or_create_elevenlabs_client", lookup)
    await voice_turn.run({"type": "langflow.elevenlabs.config", "enabled": True, "voice_id": "selected"})
    voice_turn.connect.assert_called_once()
    lookup.assert_awaited_once_with(voice_turn.user.id)
    assert generate.call_args.kwargs["voice"] == "selected"
    assert generate.call_args.kwargs["text"] == FLOW_RESULT
    assert voice_turn.received[-1] == {"type": "response.audio.delta", "delta": "AgA="}


def account_voices(*voice_ids):
    generate = Mock(return_value=[b"\x02\x00"])
    voices = [SimpleNamespace(voice_id=voice_id, name=voice_id) for voice_id in voice_ids]
    client = SimpleNamespace(
        generate=generate, voices=SimpleNamespace(get_all=Mock(return_value=SimpleNamespace(voices=voices)))
    )
    return client, generate


async def test_flow_tts_elevenlabs_without_voice_speaks_with_an_account_voice(voice_turn, monkeypatch):
    client, generate = account_voices("account-voice", "other-voice")
    monkeypatch.setattr(voice_mode, "get_or_create_elevenlabs_client", AsyncMock(return_value=client))
    await voice_turn.run({"type": "langflow.elevenlabs.config", "enabled": True})
    voice_turn.connect.assert_called_once()
    assert generate.call_args.kwargs["voice"] == "account-voice"
    assert voice_turn.received[-1] == {"type": "response.audio.delta", "delta": "AgA="}


async def test_flow_tts_elevenlabs_without_any_voice_speaks_with_openai(voice_turn, monkeypatch):
    client, generate = account_voices()
    monkeypatch.setattr(voice_mode, "get_or_create_elevenlabs_client", AsyncMock(return_value=client))
    voice_turn.speech.recv.side_effect = [
        json.dumps({"type": "response.output_audio.delta", "delta": "AQA="}),
        json.dumps({"type": "response.output_audio_transcript.done", "transcript": FLOW_RESULT}),
        json.dumps({"type": "response.done", "response": {"status": "completed"}}),
    ]
    await voice_turn.run({"type": "langflow.elevenlabs.config", "enabled": True})
    generate.assert_not_called()
    assert voice_turn.connect.call_count == 2
    assert voice_turn.received[-1] == {"type": "response.audio.delta", "delta": "AQA="}


@pytest.mark.parametrize(
    ("voice_ids", "voice", "modalities"),
    [
        (["account-voice", "other-voice"], "account-voice", ["text"]),
        ([], None, ["audio", "text"]),
    ],
)
async def test_voice_mode_elevenlabs_without_voice_keeps_the_session_audible(monkeypatch, voice_ids, voice, modalities):
    user = SimpleNamespace(id=uuid4())
    flow = SimpleNamespace(id=uuid4(), folder_id=uuid4(), workspace_id=uuid4(), description="Answer questions")
    monkeypatch.setattr(voice_mode, "get_current_user_for_websocket", AsyncMock(return_value=user))
    monkeypatch.setattr(voice_mode, "_get_authorized_voice_flow", AsyncMock(return_value=flow))
    monkeypatch.setattr(voice_mode, "authenticate_and_get_openai_key", AsyncMock(return_value=(user, "test-key")))
    monkeypatch.setattr(voice_mode, "voice_config_cache", {})
    client, _ = account_voices(*voice_ids)
    lookup = AsyncMock(return_value=client)
    monkeypatch.setattr(voice_mode, "get_or_create_elevenlabs_client", lookup)

    sent_to_openai = []

    async def openai_send(payload):
        sent_to_openai.append(json.loads(payload))

    async def openai_recv():
        raise WebSocketDisconnect

    realtime = MagicMock()
    realtime.__aenter__.return_value = SimpleNamespace(send=openai_send, recv=openai_recv, close=AsyncMock())
    monkeypatch.setattr(voice_mode.websockets, "connect", Mock(return_value=realtime))
    messages = iter([{"type": "langflow.elevenlabs.config", "enabled": True}])

    async def receive_text():
        if message := next(messages, None):
            return json.dumps(message)
        raise WebSocketDisconnect

    browser = AsyncMock(receive_text=receive_text)
    async with asyncio.timeout(5):
        await voice_mode.flow_as_tool_websocket(browser, str(flow.id), BackgroundTasks(), AsyncMock(), "session")

    config = voice_mode.voice_config_cache[(user.id, "session")]
    assert config.elevenlabs_voice == voice
    assert config.use_elevenlabs is (voice is not None)
    lookup.assert_awaited_once_with(user.id)
    assert sent_to_openai[-1]["type"] == "session.update"
    assert sent_to_openai[-1]["session"]["modalities"] == modalities
