"""Exercise the Playground voice WebSocket with scripted OpenAI events."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks, WebSocketDisconnect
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

    async def flow_events():
        for text in ("Intermediate result", FLOW_RESULT):
            data = {"build_data": {"data": {"results": {"message": {"text": text}}}}}
            yield json.dumps({"event": "end_vertex", "data": data})

    build = AsyncMock(return_value=SimpleNamespace(body_iterator=flow_events()))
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

    async def run(settings, *, audio_chunks=1):
        async def send_text(payload):
            nonlocal audio_chunks
            event = json.loads(payload)
            received.append(event)
            if event["type"] == "response.audio.delta":
                audio_chunks -= 1
            if event["type"] == "error" or audio_chunks == 0:
                finished.set()

        messages = iter([settings, {"type": "input_audio_buffer.append", "audio": "AAA="}])

        async def receive_text():
            if message := next(messages, None):
                return json.dumps(message)
            await finished.wait()
            raise WebSocketDisconnect

        client = AsyncMock(receive_text=receive_text, send_text=send_text)
        async with asyncio.timeout(5):
            await voice_mode.flow_tts_websocket(client, str(flow.id), BackgroundTasks(), AsyncMock(), "session")

    return SimpleNamespace(
        run=run, connect=connect, sent=sent, received=received, build=build, speech=speech_socket, user=user
    )


async def test_flow_tts_streams_only_the_final_flow_result(voice_turn):
    events = [
        json.dumps({"type": "session.created"}),
        json.dumps({"type": "response.output_audio.delta", "delta": "AQA="}),
        json.dumps({"type": "response.output_audio_transcript.delta", "delta": "unused"}),
        json.dumps({"type": "response.output_audio.delta", "delta": "AgA="}),
        json.dumps({"type": "response.done", "response": {"status": "completed"}}),
    ]
    voice_turn.speech.recv.side_effect = events
    await voice_turn.run({"type": "voice.settings", "voice": "sage"}, audio_chunks=2)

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

    voice_turn.speech.send.assert_awaited_once()
    request = json.loads(voice_turn.speech.send.await_args.args[0])
    assert request["type"] == "response.create"
    response = request["response"]
    assert response["conversation"] == "none"
    assert response["input"] == [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": FLOW_RESULT}]}
    ]
    assert FLOW_RESULT not in response["instructions"]
    assert response["output_modalities"] == ["audio"]
    assert response["audio"]["output"] == {"voice": "sage", "format": mic["format"]}
    assert [event["type"] for event in voice_turn.received[1:3]] == ["flow.build.progress"] * 2
    assert voice_turn.speech.recv.await_count == len(events)
    assert voice_turn.received[3:] == [
        {"type": "response.audio.delta", "delta": "AQA="},
        {"type": "response.audio.delta", "delta": "AgA="},
    ]


@pytest.mark.parametrize(
    "failure",
    [
        {"type": "error", "error": {"message": "private provider details"}},
        {"type": "response.done", "response": {"status": "failed"}},
        {"type": "response.done", "response": {"status": "completed"}},
        TimeoutError(),
    ],
)
async def test_flow_tts_reports_speech_errors(voice_turn, failure):
    voice_turn.speech.recv.side_effect = [json.dumps(failure) if isinstance(failure, dict) else failure]
    await voice_turn.run({"type": "voice.settings"})
    assert voice_turn.received[-1]["type"] == "error"
    assert voice_turn.received[-1]["error"]["message"] == "OpenAI speech generation failed."


async def test_flow_tts_disconnect_cancels_pending_speech(voice_turn):
    canceled = asyncio.Event()

    async def recv():
        if voice_turn.speech.recv.await_count == 1:
            return json.dumps({"type": "response.output_audio.delta", "delta": "AgA="})
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            canceled.set()
            raise

    voice_turn.speech.recv.side_effect = recv
    await voice_turn.run({"type": "voice.settings"})
    assert canceled.is_set()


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
