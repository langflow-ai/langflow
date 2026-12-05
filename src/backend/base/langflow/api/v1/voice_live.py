"""Full-duplex voice on OpenAI GPT-Live, with the flow as the agent's tool.

The browser streams audio straight to GPT-Live over WebRTC. Langflow never relays
audio: it only signs the session (so the OpenAI key stays on the server) and runs
the flow when GPT-Live hands a question off. The flow sees plain text, exactly as
from ``/api/v1/run``.

1. ``POST /voice/live/{flow_id}/session``: the browser's SDP offer goes in, GPT-Live's
   SDP answer comes back. With ``server_control`` Langflow also attaches to the call
   (``voice_providers``) and does steps 2 and 3 itself, so the app only plays audio.
2. ``POST /voice/live/{flow_id}/delegate``: on ``session.delegation.created`` the
   browser sends the caller's words; the flow's text answer comes back, and the
   browser passes it to GPT-Live with ``session.commentary.append``.
3. ``POST /voice/live/{flow_id}/transcript``: a turn GPT-Live answered itself (a
   greeting, small talk) never reaches the flow, so the browser saves it here.

The call's provider, model, instructions and key are fields on the flow's Voice
Agent node, so they are set on the canvas; a flow without one uses the defaults.
"""

import json
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from lfx.components.models_and_agents.voice_agent import (
    DEFAULT_VOICE_INSTRUCTIONS,
    GPT_LIVE_MODEL,
    GPT_LIVE_PROVIDER,
)
from lfx.log import logger
from lfx.utils.constants import (
    MESSAGE_SENDER_AI,
    MESSAGE_SENDER_NAME_AI,
    MESSAGE_SENDER_NAME_USER,
    MESSAGE_SENDER_USER,
)
from pydantic import BaseModel, Field

from langflow.api.utils import CurrentActiveUser, DbSession, release_db_transaction
from langflow.api.v1.endpoints import _run_flow_internal
from langflow.api.v1.schemas import SimplifiedAPIRequest
from langflow.api.v1.voice_mode import OpenAIKeyError, _get_authorized_voice_flow, resolve_openai_key
from langflow.api.v1.voice_providers import PROVIDERS, VoiceProviderError, run_in_background
from langflow.memory import aadd_messagetables
from langflow.schema.properties import Properties
from langflow.services.database.models.flow.model import FlowRead
from langflow.services.database.models.message.model import MessageTable
from langflow.services.database.models.user.model import User
from langflow.services.deps import session_scope

router = APIRouter(prefix="/voice/live", tags=["Voice"], include_in_schema=False)

VOICE_AGENT_TYPE = "VoiceAgent"
VOICE_INPUT_TYPE = "VoiceInput"
VOICE_OUTPUT_TYPE = "VoiceOutput"


class LiveSessionRequest(BaseModel):
    # An SDP offer is a few KB; the cap stops the route being used to post large bodies to OpenAI.
    sdp: str = Field(min_length=1, max_length=64_000)
    # Langflow answers handoffs and saves turns itself over the provider's control
    # channel, so the app only plays audio. Off keeps the browser-driven flow above.
    server_control: bool = False
    # Chat session the call's turns are saved under; defaults to the flow id like /run.
    session_id: str | None = Field(default=None, min_length=1, max_length=256)


class LiveDelegateRequest(BaseModel):
    text: str = Field(min_length=1, max_length=8_000)
    session_id: str = Field(min_length=1, max_length=256)


class LiveDelegateResponse(BaseModel):
    text: str


class LiveTranscriptRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=256)
    user_text: str = Field(default="", max_length=8_000)
    agent_text: str = Field(default="", max_length=8_000)


def _key_error_status(exc: OpenAIKeyError) -> int:
    return status.HTTP_400_BAD_REQUEST if exc.payload.get("code") == "api_key_missing" else status.HTTP_403_FORBIDDEN


class VoiceSettings(BaseModel):
    """The call settings shown on the flow's Voice Agent node."""

    provider: str = GPT_LIVE_PROVIDER
    model: str = GPT_LIVE_MODEL
    instructions: str = DEFAULT_VOICE_INSTRUCTIONS
    # Set when the node holds a typed key; otherwise the global variable named below.
    api_key: str | None = None
    api_key_variable: str = "OPENAI_API_KEY"


def _field_value(template: dict[str, Any], name: str) -> str:
    return str((template.get(name) or {}).get("value") or "").strip()


def _voice_settings(flow_data: dict[str, Any] | None) -> VoiceSettings:
    """Read the Voice Agent node's fields; a flow without one gets the defaults.

    The first Voice Agent node wins. A blank field keeps its default, as a blank
    API Key falls back to the global provider key on the other model components.
    """
    for node in (flow_data or {}).get("nodes", []):
        node_data = node.get("data") or {}
        if node_data.get("type") != VOICE_AGENT_TYPE:
            continue
        template = (node_data.get("node") or {}).get("template") or {}
        settings = VoiceSettings(
            provider=_field_value(template, "provider") or GPT_LIVE_PROVIDER,
            model=_field_value(template, "model_name") or GPT_LIVE_MODEL,
            instructions=_field_value(template, "instructions") or DEFAULT_VOICE_INSTRUCTIONS,
        )
        if key := _field_value(template, "api_key"):
            if (template.get("api_key") or {}).get("load_from_db"):
                settings.api_key_variable = key
            else:
                settings.api_key = key
        return settings
    return VoiceSettings()


def _first_text(run_response: Any) -> str:
    """Text of the flow's first chat output, or "" when the flow produced none.

    ``_run_flow_internal`` returns the v1 ``/run`` body already serialized as a
    ``JSONResponse``, so the body is parsed back. ``messages[0].message`` is the plain
    chat text; ``results.message`` nests it differently across serializer versions.
    """
    try:
        data = json.loads(run_response.body) if isinstance(run_response, Response) else jsonable_encoder(run_response)
        output = data["outputs"][0]["outputs"][0]
        if output.get("messages"):
            return str(output["messages"][0]["message"] or "")
        # Voice Output is not a chat component: /run leaves messages and results empty
        # and puts its reply under outputs.<output name>.message.
        return str(output["outputs"]["message"]["message"] or "")
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return ""


def _voice_run_request(flow_data: dict[str, Any] | None, question: str, session_id: str) -> SimplifiedAPIRequest:
    """How one handed-over question runs the flow.

    A flow built from Voice Input / Voice Output gets the question in Voice Input and
    answers from Voice Output; any other flow runs like ``/run`` from its Chat Input.
    """
    ids = {(n.get("data") or {}).get("type"): n.get("id") for n in (flow_data or {}).get("nodes", [])}
    voice_input = ids.get(VOICE_INPUT_TYPE)
    if not voice_input:
        return SimplifiedAPIRequest(input_value=question, session_id=session_id)
    return SimplifiedAPIRequest(
        session_id=session_id,
        tweaks={voice_input: {"input_value": question}},
        output_component=ids.get(VOICE_OUTPUT_TYPE) or ids.get(VOICE_AGENT_TYPE),
    )


@router.post("/{flow_id}/session", status_code=status.HTTP_201_CREATED)
async def create_live_session(
    flow_id: UUID,
    body: LiveSessionRequest,
    current_user: CurrentActiveUser,
    session: DbSession,
    request: Request,
) -> dict[str, Any]:
    """Open a voice call for this flow and return the provider's SDP answer.

    The provider, model, instructions and key come from the flow's Voice Agent node.
    """
    flow = await _get_authorized_voice_flow(str(flow_id), current_user, session)
    voice = _voice_settings(flow.data)
    provider = PROVIDERS.get(voice.provider)
    if provider is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "voice_provider_unsupported", "message": f"Unsupported voice provider: {voice.provider}"},
        )
    try:
        key = await resolve_openai_key(session, current_user, variable_name=voice.api_key_variable, key=voice.api_key)
    except OpenAIKeyError as exc:
        raise HTTPException(status_code=_key_error_status(exc), detail=exc.payload) from exc
    # The provider call holds no DB state; release the read transaction before network I/O.
    await release_db_transaction(session)

    try:
        call = await provider.start(sdp=body.sdp, model=voice.model, instructions=voice.instructions, key=key)
    except VoiceProviderError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    if not body.server_control:
        return call.answer

    chat_session_id = body.session_id or str(flow_id)

    async def ask(question: str) -> str:
        return await _ask_flow(flow_id, question, chat_session_id, current_user, request)

    async def save_turn(user_text: str, agent_text: str) -> None:
        async with session_scope() as db:
            await _save_turn(flow_id, current_user.id, chat_session_id, user_text, agent_text, db)

    async def control() -> None:
        try:
            await provider.control(session_id=call.session_id, key=key, ask=ask, save_turn=save_turn)
        except Exception as exc:  # noqa: BLE001
            # Runs after the response is sent; nothing else would report it.
            await logger.aerror(f"Voice call control for {call.session_id} failed: {exc!r}")

    run_in_background(control(), name=f"voice-call-{call.session_id}")
    return {**call.answer, "server_control": True}


async def _ask_flow(flow_id: UUID, question: str, session_id: str, user: User, request: Request | None) -> str:
    """Run the flow with one question as ``user``; the text of its chat output comes back.

    Access is checked again on every question, so a flow unshared mid-call stops
    answering. Goes through the same internal path as ``POST /api/v1/run``.
    """
    async with session_scope() as db:
        flow = await _get_authorized_voice_flow(str(flow_id), user, db)
        flow_read = FlowRead.model_validate(flow, from_attributes=True)
    result = await _run_flow_internal(
        flow=flow_read,
        input_request=_voice_run_request(flow_read.data, question, session_id),
        stream=False,
        api_key_user=user,
        context=None,
        http_request=request,
    )
    return _first_text(result)


async def _save_turn(flow_id: UUID, user_id: UUID, session_id: str, user_text: str, agent_text: str, db) -> None:
    turns = (
        (MESSAGE_SENDER_USER, MESSAGE_SENDER_NAME_USER, user_text),
        (MESSAGE_SENDER_AI, MESSAGE_SENDER_NAME_AI, agent_text),
    )
    rows = [
        MessageTable(
            text=text.strip(),
            sender=sender,
            sender_name=sender_name,
            session_id=session_id,
            flow_id=flow_id,
            user_id=user_id,
            files=[],
            properties=Properties().model_dump(),
            content_blocks=[],
            category="message",
        )
        for sender, sender_name, text in turns
        if text.strip()
    ]
    if rows:
        await aadd_messagetables(rows, db)


@router.post("/{flow_id}/delegate")
async def delegate_to_flow(
    flow_id: UUID,
    body: LiveDelegateRequest,
    request: Request,
    current_user: CurrentActiveUser,
    session: DbSession,
) -> LiveDelegateResponse:
    """Run the flow with the caller's words; GPT-Live speaks the returned text.

    Goes through the same internal path as ``POST /api/v1/run`` so tweaks, telemetry,
    serving scope and error handling match a normal run. ``session_id`` is the GPT-Live
    session id, which gives the flow memory across the turns of one conversation.
    """
    flow = await _get_authorized_voice_flow(str(flow_id), current_user, session)
    result = await _run_flow_internal(
        flow=FlowRead.model_validate(flow, from_attributes=True),
        input_request=_voice_run_request(flow.data, body.text, body.session_id),
        stream=False,
        api_key_user=current_user,
        context=None,
        http_request=request,
    )
    return LiveDelegateResponse(text=_first_text(result))


@router.post("/{flow_id}/transcript", status_code=status.HTTP_204_NO_CONTENT)
async def save_live_transcript(
    flow_id: UUID,
    body: LiveTranscriptRequest,
    current_user: CurrentActiveUser,
    session: DbSession,
) -> None:
    """Save a turn GPT-Live answered without the flow, so the whole call shows in the chat.

    Turns handed to the flow are saved by the flow run itself; the browser sends only
    the rest. Saving them also lets the flow's Message History see the small talk.
    """
    flow = await _get_authorized_voice_flow(str(flow_id), current_user, session)
    await _save_turn(flow.id, current_user.id, body.session_id, body.user_text, body.agent_text, session)
