"""Tests for the GPT-Live session and delegate routes."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from httpx import AsyncClient
from langflow.api.v1 import voice_live, voice_providers
from langflow.api.v1.voice_mode import OpenAIKeyError
from langflow.services.database.models.message.model import MessageTable
from langflow.services.deps import session_scope
from lfx.services.variable.exceptions import VariableNotFoundError
from sqlmodel import select


def _no_openai_calls(monkeypatch):
    """Fail the test if anything reads the OpenAI key or calls GPT-Live."""
    key = AsyncMock(side_effect=AssertionError("OpenAI key read"))
    monkeypatch.setattr(voice_live, "resolve_openai_key", key)
    monkeypatch.setattr(voice_providers.httpx, "AsyncClient", AssertionError)
    return key


def _mock_openai(monkeypatch, handler):
    """Route the module's httpx client through a MockTransport; returns the captured requests."""
    seen: list[httpx.Request] = []
    real_client = httpx.AsyncClient

    def transport_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(
        voice_providers.httpx,
        "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(transport_handler), **kw),
    )
    return seen


def _authorized(monkeypatch, *, key="sk-test", flow_data=None):
    user = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(
        voice_live, "_get_authorized_voice_flow", AsyncMock(return_value=SimpleNamespace(data=flow_data))
    )
    monkeypatch.setattr(voice_live, "resolve_openai_key", AsyncMock(return_value=key))
    monkeypatch.setattr(voice_live, "release_db_transaction", AsyncMock())
    return user


def _voice_agent_flow(**fields):
    """Flow data with one Voice Agent node whose template holds ``fields`` (name -> field dict)."""
    return {
        "nodes": [
            {"data": {"type": "ChatInput", "node": {"template": {}}}},
            {"data": {"type": "VoiceAgent", "node": {"template": fields}}},
        ]
    }


# --- authorization: denial happens before any secret or OpenAI call (matrix test references) ---


async def test_denied_flow_creates_no_session_and_reads_no_secret(monkeypatch, flow, user_two):
    key = _no_openai_calls(monkeypatch)

    async with session_scope() as session:
        with pytest.raises(HTTPException) as exc_info:
            await voice_live.create_live_session(
                flow.id, voice_live.LiveSessionRequest(sdp="v=0"), user_two, session, None
            )

    assert exc_info.value.status_code == 404
    key.assert_not_awaited()


async def test_denied_flow_is_not_run_on_delegate(monkeypatch, flow, user_two):
    run = AsyncMock(side_effect=AssertionError("flow ran"))
    monkeypatch.setattr(voice_live, "_run_flow_internal", run)

    async with session_scope() as session:
        with pytest.raises(HTTPException) as exc_info:
            await voice_live.delegate_to_flow(
                flow.id,
                voice_live.LiveDelegateRequest(text="where is my order", session_id="live_1"),
                SimpleNamespace(),
                user_two,
                session,
            )

    assert exc_info.value.status_code == 404
    run.assert_not_awaited()


async def test_routes_are_mounted_and_require_auth(client: AsyncClient):
    for path, body in (("session", {"sdp": "v=0"}), ("delegate", {"text": "hi", "session_id": "s"})):
        response = await client.post(f"api/v1/voice/live/{uuid4()}/{path}", json=body)
        assert response.status_code in {401, 403}, (path, response.status_code)


# --- session route ---


async def test_session_sends_live_payload_and_returns_answer(monkeypatch):
    user = _authorized(monkeypatch)
    seen = _mock_openai(
        monkeypatch,
        lambda _req: httpx.Response(
            201, json={"session": {"id": "live_1"}, "transport": {"type": "webrtc", "sdp": "answer"}}
        ),
    )

    result = await voice_live.create_live_session(
        uuid4(), voice_live.LiveSessionRequest(sdp="offer"), user, SimpleNamespace(), None
    )

    assert result == {"session": {"id": "live_1"}, "transport": {"type": "webrtc", "sdp": "answer"}}
    (request,) = seen
    assert str(request.url) == voice_providers.GPT_LIVE_SESSIONS_URL
    assert request.headers["Authorization"] == "Bearer sk-test"
    sent = json.loads(request.content)
    assert sent["transport"] == {"type": "webrtc", "sdp": "offer"}
    assert sent["session"]["model"] == "gpt-live-1.1"
    assert sent["session"]["delegation"] == {"type": "client"}


async def test_session_uses_the_voice_agent_node_settings(monkeypatch):
    flow_data = _voice_agent_flow(
        model_name={"value": "gpt-live-2"},
        instructions={"value": "Speak like a pirate."},
        api_key={"value": "SUPPORT_OPENAI_KEY", "load_from_db": True},
    )
    user = _authorized(monkeypatch, flow_data=flow_data)
    seen = _mock_openai(monkeypatch, lambda _req: httpx.Response(201, json={"transport": {"sdp": "answer"}}))

    await voice_live.create_live_session(
        uuid4(), voice_live.LiveSessionRequest(sdp="offer"), user, SimpleNamespace(), None
    )

    sent = json.loads(seen[0].content)["session"]
    assert sent["model"] == "gpt-live-2"
    assert sent["instructions"] == "Speak like a pirate."
    voice_live.resolve_openai_key.assert_awaited_once_with(
        SimpleNamespace(), user, variable_name="SUPPORT_OPENAI_KEY", key=None
    )


def test_voice_settings_typed_key_and_blank_fields():
    settings = voice_live._voice_settings(
        _voice_agent_flow(
            api_key={"value": "sk-typed", "load_from_db": False},  # pragma: allowlist secret
            instructions={"value": "  "},
        )
    )

    assert settings.api_key == "sk-typed"  # pragma: allowlist secret
    assert settings.api_key_variable == "OPENAI_API_KEY"  # pragma: allowlist secret
    assert settings.instructions == voice_live.DEFAULT_VOICE_INSTRUCTIONS


def test_voice_settings_default_without_a_voice_agent_node():
    assert voice_live._voice_settings({"nodes": [{"data": {"type": "ChatInput"}}]}) == voice_live.VoiceSettings()
    assert voice_live._voice_settings(None) == voice_live.VoiceSettings()


async def test_session_refuses_unknown_voice_provider_before_reading_a_key(monkeypatch):
    user = _authorized(monkeypatch, flow_data=_voice_agent_flow(provider={"value": "Gemini Live"}))
    monkeypatch.setattr(voice_providers.httpx, "AsyncClient", AssertionError)

    with pytest.raises(HTTPException) as exc_info:
        await voice_live.create_live_session(
            uuid4(), voice_live.LiveSessionRequest(sdp="v=0"), user, SimpleNamespace(), None
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail["code"] == "voice_provider_unsupported"
    voice_live.resolve_openai_key.assert_not_awaited()


async def test_session_reports_gpt_live_rejection_as_502_with_reason(monkeypatch):
    user = _authorized(monkeypatch)
    _mock_openai(monkeypatch, lambda _req: httpx.Response(401, json={"error": {"message": "Incorrect API key"}}))

    with pytest.raises(HTTPException) as exc_info:
        await voice_live.create_live_session(
            uuid4(), voice_live.LiveSessionRequest(sdp="offer"), user, SimpleNamespace(), None
        )

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == {"code": "gpt_live_rejected", "status": 401, "message": "Incorrect API key"}


async def test_session_unreachable_gpt_live_is_502(monkeypatch):
    user = _authorized(monkeypatch)

    def boom(_req):
        msg = "down"
        raise httpx.ConnectError(msg)

    _mock_openai(monkeypatch, boom)

    with pytest.raises(HTTPException) as exc_info:
        await voice_live.create_live_session(
            uuid4(), voice_live.LiveSessionRequest(sdp="offer"), user, SimpleNamespace(), None
        )

    assert exc_info.value.status_code == 502


@pytest.mark.parametrize(("code", "expected"), [("api_key_missing", 400), ("policy_blocked", 403)])
async def test_session_key_errors_map_to_client_status(monkeypatch, code, expected):
    user = _authorized(monkeypatch)
    payload = {"type": "error", "code": code, "message": "no"}
    monkeypatch.setattr(voice_live, "resolve_openai_key", AsyncMock(side_effect=OpenAIKeyError(payload)))
    monkeypatch.setattr(voice_providers.httpx, "AsyncClient", AssertionError)

    with pytest.raises(HTTPException) as exc_info:
        await voice_live.create_live_session(
            uuid4(), voice_live.LiveSessionRequest(sdp="offer"), user, SimpleNamespace(), None
        )

    assert exc_info.value.status_code == expected
    assert exc_info.value.detail == payload


def test_session_request_rejects_oversized_sdp():
    with pytest.raises(ValueError, match="at most"):
        voice_live.LiveSessionRequest(sdp="x" * 64_001)


# --- delegate route ---


async def test_delegate_runs_flow_as_caller_with_text_and_session(monkeypatch):
    user = SimpleNamespace(id=uuid4())
    db_flow = SimpleNamespace(id=uuid4(), data=None)
    monkeypatch.setattr(voice_live, "_get_authorized_voice_flow", AsyncMock(return_value=db_flow))
    monkeypatch.setattr(voice_live.FlowRead, "model_validate", lambda flow, **_: flow)
    # _run_flow_internal returns the serialized v1 body (a JSONResponse). Shape taken from a
    # real /api/v1/run response: results.message nests the text, messages[0].message is plain.
    run = AsyncMock(
        return_value=JSONResponse(
            content={
                "outputs": [
                    {
                        "outputs": [
                            {
                                "results": {"message": {"text_key": "text", "data": {"text": "Ships Dec 9"}}},
                                "messages": [{"message": "Ships Dec 9", "sender": "Machine"}],
                            }
                        ]
                    }
                ]
            }
        )
    )
    monkeypatch.setattr(voice_live, "_run_flow_internal", run)
    http_request = SimpleNamespace()

    response = await voice_live.delegate_to_flow(
        db_flow.id,
        voice_live.LiveDelegateRequest(text="where is order 456", session_id="live_1"),
        http_request,
        user,
        SimpleNamespace(),
    )

    assert response.text == "Ships Dec 9"
    kwargs = run.await_args.kwargs
    assert kwargs["flow"] is db_flow
    assert kwargs["api_key_user"] is user
    assert kwargs["stream"] is False
    assert kwargs["http_request"] is http_request
    assert kwargs["input_request"].input_value == "where is order 456"
    assert kwargs["input_request"].session_id == "live_1"
    assert kwargs["input_request"].tweaks is None


@pytest.mark.parametrize(
    "run_response",
    [
        {},
        {"outputs": []},
        {"outputs": [{"outputs": [{"results": {}}]}]},
        {"outputs": [{"outputs": [{"messages": []}]}]},
        None,
        JSONResponse(content={"outputs": []}),
    ],
)
def test_first_text_is_empty_when_flow_has_no_chat_output(run_response):
    assert voice_live._first_text(run_response) == ""


# --- shared key lookup (voice_mode.resolve_openai_key) ---


def _allow_openai(monkeypatch, get_variable):
    from langflow.api.v1 import voice_mode

    monkeypatch.setattr(
        voice_mode, "aresolve_model_provider_policy", AsyncMock(return_value=SimpleNamespace(require=lambda _p: None))
    )
    monkeypatch.setattr(voice_mode, "get_variable_service", lambda: SimpleNamespace(get_variable=get_variable))
    return voice_mode


async def test_missing_key_variable_falls_back_to_env(monkeypatch):
    voice_mode = _allow_openai(monkeypatch, AsyncMock(side_effect=VariableNotFoundError("OPENAI_API_KEY")))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env")

    assert await voice_mode.resolve_openai_key(SimpleNamespace(), SimpleNamespace(id=uuid4())) == "sk-env"


async def test_missing_key_everywhere_reports_api_key_missing(monkeypatch):
    voice_mode = _allow_openai(monkeypatch, AsyncMock(side_effect=VariableNotFoundError("OPENAI_API_KEY")))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    # voice_mode's own class: another suite reloads the module, so the top-level import can be stale.
    with pytest.raises(voice_mode.OpenAIKeyError) as exc_info:
        await voice_mode.resolve_openai_key(SimpleNamespace(), SimpleNamespace(id=uuid4()))

    assert exc_info.value.payload["code"] == "api_key_missing"


async def test_typed_key_is_used_after_the_policy_check(monkeypatch):
    voice_mode = _allow_openai(monkeypatch, AsyncMock(side_effect=AssertionError("variable read")))

    assert (
        await voice_mode.resolve_openai_key(SimpleNamespace(), SimpleNamespace(id=uuid4()), key="sk-node") == "sk-node"
    )


async def test_policy_denial_blocks_a_typed_key(monkeypatch):
    from langflow.api.v1 import voice_mode
    from lfx.services.model_provider_policy.base import ModelProviderPolicyError, ModelProviderPolicyPurpose

    def deny(_provider):
        provider = "OpenAI"
        raise ModelProviderPolicyError(provider, ModelProviderPolicyPurpose.USE)

    monkeypatch.setattr(
        voice_mode, "aresolve_model_provider_policy", AsyncMock(return_value=SimpleNamespace(require=deny))
    )

    with pytest.raises(voice_mode.OpenAIKeyError):
        await voice_mode.resolve_openai_key(SimpleNamespace(), SimpleNamespace(id=uuid4()), key="sk-node")


async def test_chosen_key_variable_is_looked_up_by_name(monkeypatch):
    get_variable = AsyncMock(return_value="sk-support")
    voice_mode = _allow_openai(monkeypatch, get_variable)

    key = await voice_mode.resolve_openai_key(
        SimpleNamespace(), SimpleNamespace(id=uuid4()), variable_name="SUPPORT_OPENAI_KEY"
    )

    assert key == "sk-support"
    assert get_variable.await_args.kwargs["name"] == "SUPPORT_OPENAI_KEY"


# --- transcript route: turns GPT-Live answered without the flow ---


async def _saved_texts(flow_id, session_id):
    async with session_scope() as session:
        rows = (
            await session.exec(
                select(MessageTable)
                .where(MessageTable.flow_id == flow_id, MessageTable.session_id == session_id)
                .order_by(MessageTable.timestamp)
            )
        ).all()
    return [(row.sender, row.text) for row in rows]


async def test_denied_flow_saves_no_transcript(flow, user_two):
    async with session_scope() as session:
        with pytest.raises(HTTPException) as exc_info:
            await voice_live.save_live_transcript(
                flow.id,
                voice_live.LiveTranscriptRequest(session_id="live_x", user_text="hi", agent_text="hello"),
                user_two,
                session,
            )

    assert exc_info.value.status_code == 404
    assert await _saved_texts(flow.id, "live_x") == []


async def test_transcript_saves_user_then_agent_turn_for_owner(flow, active_user):
    async with session_scope() as session:
        await voice_live.save_live_transcript(
            flow.id,
            voice_live.LiveTranscriptRequest(
                session_id="live_y", user_text=" hi there ", agent_text="Hello! How can I help?"
            ),
            active_user,
            session,
        )

    assert await _saved_texts(flow.id, "live_y") == [("User", "hi there"), ("Machine", "Hello! How can I help?")]


async def test_transcript_skips_blank_turns(flow, active_user):
    async with session_scope() as session:
        await voice_live.save_live_transcript(
            flow.id,
            voice_live.LiveTranscriptRequest(session_id="live_z", user_text="  ", agent_text="Bye!"),
            active_user,
            session,
        )

    assert await _saved_texts(flow.id, "live_z") == [("Machine", "Bye!")]


def test_voice_flow_puts_the_question_in_voice_input_and_answers_from_voice_output():
    flow_data = {
        "nodes": [
            {"id": "VoiceInput-a", "data": {"type": "VoiceInput"}},
            {"id": "VoiceAgent-b", "data": {"type": "VoiceAgent"}},
            {"id": "VoiceOutput-c", "data": {"type": "VoiceOutput"}},
        ]
    }

    request = voice_live._voice_run_request(flow_data, "where is order 456", "call-1")

    assert request.input_value is None
    assert request.tweaks.model_dump() == {"VoiceInput-a": {"input_value": "where is order 456"}}
    assert request.output_component == "VoiceOutput-c"
    assert request.session_id == "call-1"


def test_chat_flow_runs_from_chat_input_as_before():
    request = voice_live._voice_run_request(
        {"nodes": [{"id": "ChatInput-a", "data": {"type": "ChatInput"}}]}, "hi", "s"
    )

    assert request.input_value == "hi"
    assert request.tweaks is None
    assert not request.output_component


def test_first_text_reads_voice_output_results():
    # Shape taken from a real /run with output_component set to a Voice Output node.
    body = {
        "outputs": [
            {"outputs": [{"results": {}, "messages": [], "outputs": {"message": {"message": "Dec 9", "type": "text"}}}]}
        ]
    }

    assert voice_live._first_text(JSONResponse(content=body)) == "Dec 9"
