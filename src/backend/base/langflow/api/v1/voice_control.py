"""Voice assistant routes: which voice model is on, open a session, run a flow tool.

Off unless ``LANGFLOW_VOICE_CONTROLL`` is true. Not related to ``voice_mode.py``, which is the
voice mode of the playground.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from lfx.base.models.voice_constants import VOICE_MODELS_DETAILED, voice_assistant_enabled
from lfx.log.logger import logger
from lfx.mcp.server import client_scope
from lfx.mcp.server import mcp as lfx_mcp
from lfx.mcp.tool_meta import TOOL_META
from lfx.services.model_provider_policy import (
    ModelProviderPolicyPurpose,
    ModelProviderPolicySnapshot,
    aresolve_model_provider_policy,
)
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field

from langflow.api.utils import CurrentActiveUser, DbSession
from langflow.api.v1.agentic_mcp import _excluded_tools, _loopback_client
from langflow.api.v1.model_provider_policy_scope import ProviderPolicyAttributes, ProviderPolicyAttributesDependency
from langflow.api.v1.models import _get_disabled_models, _get_enabled_models
from langflow.voice_control.redact import redact
from langflow.voice_control.session import (
    ACTION_MODEL,
    VoiceModel,
    VoiceSessionError,
    open_session,
    pick_voice_model,
    provider_variables,
    session_config,
)
from langflow.voice_control.tools import ACTS_ON_FLOW, CREATES_FLOW, FLOW_TOOLS, needs_review, voice_tools

MAX_SDP_CHARS = 64 * 1024
MAX_RESULT_CHARS = 12_000
# Read past the cut, so that a key on it is seen whole.
_REDACT_MARGIN = 1000
# Enough to pick a flow by voice. The diagrams that come with each one would crowd the others out.
_LISTED_FLOW_FIELDS = ("id", "name", "node_count")


def require_voice_assistant() -> None:
    if not voice_assistant_enabled():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")


router = APIRouter(
    prefix="/voice-control",
    tags=["Voice Control"],
    include_in_schema=False,
    dependencies=[Depends(require_voice_assistant)],
)


class VoiceStatus(BaseModel):
    """``model`` is null until the user turns a voice model on; the assistant stays hidden until then."""

    model: str | None


class ScreenContext(BaseModel):
    """What the person has on screen when they start talking."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(default="", max_length=300)
    flow_id: str | None = Field(default=None, max_length=64)
    flow_name: str | None = Field(default=None, max_length=300)


class VoiceTurn(BaseModel):
    """One earlier turn, so a woken assistant remembers what was being talked about."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    text: str = Field(min_length=1, max_length=500)


class VoiceSessionRequest(BaseModel):
    sdp: str = Field(min_length=1, max_length=MAX_SDP_CHARS)
    context: ScreenContext = Field(default_factory=ScreenContext)
    history: list[VoiceTurn] = Field(default_factory=list, max_length=12)


class VoiceSessionRead(BaseModel):
    session_id: str
    sdp: str


class VoiceToolRequest(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)
    # The flow on the person's canvas, for a call that names none.
    open_flow_id: str | None = Field(default=None, max_length=64)
    # Whether that flow is on the canvas, where the person can undo an edit.
    on_canvas: bool = False
    # Set by the browser after the person approved the call on screen, never by the model.
    approved: bool = False


class VoiceToolResult(BaseModel):
    """``is_error`` reports a tool that ran and failed, so the model can correct itself.

    ``changed`` and ``flow_id`` tell the browser which canvas to repaint.
    """

    result: str
    is_error: bool = False
    changed: bool = False
    flow_id: str | None = None


async def _policy(user: CurrentActiveUser, attributes: ProviderPolicyAttributes) -> ModelProviderPolicySnapshot:
    return await aresolve_model_provider_policy(
        user_id=user.id,
        providers={row["provider"] for row in VOICE_MODELS_DETAILED},
        purpose=ModelProviderPolicyPurpose.USE,
        attributes=attributes,
    )


async def _voice_model(
    session: DbSession, user: CurrentActiveUser, policy: ModelProviderPolicySnapshot
) -> tuple[VoiceModel, dict[str, str]] | None:
    """The voice model in use and its provider's variables, or None when the assistant is not set up."""
    model = pick_voice_model(
        await _get_enabled_models(session=session, current_user=user),
        await _get_disabled_models(session=session, current_user=user),
        policy,
    )
    if model is None:
        return None
    variables = await provider_variables(user.id, model.provider)
    return (model, variables) if variables.get("OPENAI_API_KEY") else None


@router.get("/status")
async def get_voice_status(
    session: DbSession, current_user: CurrentActiveUser, attributes: ProviderPolicyAttributesDependency
) -> VoiceStatus:
    policy = await _policy(current_user, attributes)
    active = await _voice_model(session, current_user, policy)
    return VoiceStatus(model=active[0].name if active else None)


@router.post("/sessions", status_code=status.HTTP_201_CREATED)
async def create_voice_session(
    body: VoiceSessionRequest,
    session: DbSession,
    current_user: CurrentActiveUser,
    attributes: ProviderPolicyAttributesDependency,
) -> VoiceSessionRead:
    policy = await _policy(current_user, attributes)
    active = await _voice_model(session, current_user, policy)
    if active is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": "no_voice_model"})
    model, variables = active
    if not policy.allows_model(model.provider, ACTION_MODEL, model_type="llm"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"code": "action_model_blocked"})
    config = session_config(
        model,
        await voice_tools(_excluded_tools()),
        body.context.model_dump(exclude_none=True),
        [(turn.role, turn.text) for turn in body.history],
    )
    try:
        answer = await open_session(variables, config, body.sdp)
    except VoiceSessionError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code}) from exc
    await logger.ainfo("User %s started a voice session with %s", current_user.id, model.name)
    return VoiceSessionRead(**answer)


def _created_flow_id(text: str) -> str | None:
    try:
        created = json.loads(text)
    except ValueError:
        return None
    return created.get("id") if isinstance(created, dict) else None


def _listed_flow(text: str) -> str:
    flow = json.loads(text)
    return json.dumps({key: flow[key] for key in _LISTED_FLOW_FIELDS if key in flow}, ensure_ascii=False)


def _result_parts(output: Any) -> list[str]:
    content = output[0] if isinstance(output, tuple) else output
    return [item.text for item in content if getattr(item, "text", None)]


def _shown(text: str) -> str:
    """What the provider may read of a result: no keys, and not enough to fill the model's context."""
    return redact(text[: MAX_RESULT_CHARS + _REDACT_MARGIN])[:MAX_RESULT_CHARS]


def _result_text(name: str, parts: list[str]) -> str:
    text = "\n".join(map(_listed_flow, parts) if name == "list_flows" else parts)
    if len(text) <= MAX_RESULT_CHARS:
        return _shown(text)
    return f"{_shown(text)}\n[cut: {len(text) - MAX_RESULT_CHARS} more characters]"


@router.post("/tools/{name}")
async def run_voice_tool(
    name: Annotated[str, Path(max_length=64)],
    body: VoiceToolRequest,
    request: Request,
    session: DbSession,
    current_user: CurrentActiveUser,
) -> VoiceToolResult:
    """Run one flow tool with the caller's own credentials, so the API authorizes every operation."""
    if name not in FLOW_TOOLS or name in _excluded_tools():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown tool")
    arguments = {**body.arguments}
    if body.open_flow_id and name in ACTS_ON_FLOW:
        arguments.setdefault("flow_id", body.open_flow_id)
    on_canvas = body.on_canvas and arguments.get("flow_id") == body.open_flow_id
    reviewed = needs_review(name, on_canvas=on_canvas)
    if reviewed and not body.approved:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": "review_required"})
    flow_id = arguments.get("flow_id") if isinstance(arguments.get("flow_id"), str) else None
    changed = not TOOL_META[name].read_only
    if reviewed:
        await logger.ainfo("User %s approved %s in the voice assistant", current_user.id, name)
    # The tool calls this server back. On SQLite that call waits for the connection this request holds.
    await session.close()
    # No events: the tab that runs the tool repaints its own canvas, and an event would lock it meanwhile.
    client = await _loopback_client(request, post_events=False)
    try:
        async with client_scope(client):
            output = await lfx_mcp.call_tool(name, arguments)
    except ToolError as exc:
        # A tool can fail after it saved part of its work, so the canvas still repaints.
        return VoiceToolResult(result=_shown(str(exc)), is_error=True, changed=changed, flow_id=flow_id)
    finally:
        await client.aclose()
    parts = _result_parts(output)
    if name in CREATES_FLOW:
        flow_id = _created_flow_id("\n".join(parts))
    return VoiceToolResult(result=_result_text(name, parts), changed=changed, flow_id=flow_id)
