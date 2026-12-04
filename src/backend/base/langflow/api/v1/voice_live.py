"""Full-duplex voice on OpenAI GPT-Live, with the flow as the agent's tool.

The browser streams audio straight to GPT-Live over WebRTC. Langflow never relays
audio: it only signs the session (so the OpenAI key stays on the server) and runs
the flow when GPT-Live hands a question off. The flow sees plain text, exactly as
from ``/api/v1/run``.

1. ``POST /voice/live/{flow_id}/session``: the browser's SDP offer goes in, GPT-Live's
   SDP answer comes back.
2. ``POST /voice/live/{flow_id}/delegate``: on ``session.delegation.created`` the
   browser sends the caller's words; the flow's text answer comes back, and the
   browser passes it to GPT-Live with ``session.commentary.append``.
"""

import json
from typing import Any
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from lfx.log import logger
from pydantic import BaseModel, Field

from langflow.api.utils import CurrentActiveUser, DbSession, release_db_transaction
from langflow.api.v1.endpoints import _run_flow_internal
from langflow.api.v1.schemas import SimplifiedAPIRequest
from langflow.api.v1.voice_mode import OpenAIKeyError, _get_authorized_voice_flow, resolve_openai_key
from langflow.services.database.models.flow.model import FlowRead

router = APIRouter(prefix="/voice/live", tags=["Voice"], include_in_schema=False)

GPT_LIVE_SESSIONS_URL = "https://api.openai.com/v1/live/sessions"
GPT_LIVE_MODEL = "gpt-live-1.1"
# GPT-Live answers general questions itself unless told otherwise; in testing it
# guessed store hours instead of asking the flow. The flow is the only source of
# business facts, so every business question must be delegated.
GPT_LIVE_INSTRUCTIONS = (
    "You are the voice of this assistant. Keep answers short and natural for speech. "
    "You know nothing about this business yourself: its data, orders, hours, locations, "
    "prices and policies are only known to your tool. Delegate every question about the "
    "business, even if it seems general, and never guess. Only greetings and small talk may "
    "be answered without delegating. Say a short filler while you wait, then speak the result."
)


class LiveSessionRequest(BaseModel):
    # An SDP offer is a few KB; the cap stops the route being used to post large bodies to OpenAI.
    sdp: str = Field(min_length=1, max_length=64_000)


class LiveDelegateRequest(BaseModel):
    text: str = Field(min_length=1, max_length=8_000)
    session_id: str = Field(min_length=1, max_length=256)


class LiveDelegateResponse(BaseModel):
    text: str


def _key_error_status(exc: OpenAIKeyError) -> int:
    return status.HTTP_400_BAD_REQUEST if exc.payload.get("code") == "api_key_missing" else status.HTTP_403_FORBIDDEN


def _first_text(run_response: Any) -> str:
    """Text of the flow's first chat output, or "" when the flow produced none.

    ``_run_flow_internal`` returns the v1 ``/run`` body already serialized as a
    ``JSONResponse``, so the body is parsed back. ``messages[0].message`` is the plain
    chat text; ``results.message`` nests it differently across serializer versions.
    """
    try:
        data = json.loads(run_response.body) if isinstance(run_response, Response) else jsonable_encoder(run_response)
        output = data["outputs"][0]["outputs"][0]
        return str(output["messages"][0]["message"] or "")
    except (KeyError, IndexError, TypeError, ValueError):
        return ""


@router.post("/{flow_id}/session", status_code=status.HTTP_201_CREATED)
async def create_live_session(
    flow_id: UUID,
    body: LiveSessionRequest,
    current_user: CurrentActiveUser,
    session: DbSession,
) -> dict[str, Any]:
    """Create a GPT-Live WebRTC session for this flow and return GPT-Live's SDP answer."""
    await _get_authorized_voice_flow(str(flow_id), current_user, session)
    try:
        openai_key = await resolve_openai_key(session, current_user)
    except OpenAIKeyError as exc:
        raise HTTPException(status_code=_key_error_status(exc), detail=exc.payload) from exc
    # The OpenAI call holds no DB state; release the read transaction before network I/O.
    await release_db_transaction(session)

    payload = {
        "session": {
            "model": GPT_LIVE_MODEL,
            "instructions": GPT_LIVE_INSTRUCTIONS,
            # client delegation: the browser asks /delegate, so the flow runs as this user.
            "delegation": {"type": "client"},
        },
        "transport": {"type": "webrtc", "sdp": body.sdp},
    }
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                GPT_LIVE_SESSIONS_URL, json=payload, headers={"Authorization": f"Bearer {openai_key}"}
            )
    except httpx.HTTPError as exc:
        await logger.aerror(f"GPT-Live session request failed: {exc!r}")
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Could not reach GPT-Live") from exc

    if response.status_code >= status.HTTP_400_BAD_REQUEST:
        # OpenAI's error says why (bad key, no access to the model); it holds no secret.
        try:
            message = response.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = response.text[:500]
        await logger.awarning(f"GPT-Live rejected session ({response.status_code}): {message}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "gpt_live_rejected", "status": response.status_code, "message": message},
        )
    return response.json()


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
        input_request=SimplifiedAPIRequest(input_value=body.text, session_id=body.session_id),
        stream=False,
        api_key_user=current_user,
        context=None,
        http_request=request,
    )
    return LiveDelegateResponse(text=_first_text(result))
