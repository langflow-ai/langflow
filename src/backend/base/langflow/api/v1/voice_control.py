"""Voice assistant routes: which voice model is on, open a session, run a flow tool.

Off unless ``LANGFLOW_VOICE_CONTROLL`` is true. Not related to ``voice_mode.py``, which is the
voice mode of the playground.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from lfx.base.models.unified_models import get_model_providers
from lfx.base.models.unified_models.credentials import model_status_contains
from lfx.base.models.voice_account import (
    DEFAULT_ACTION_MODEL,
    AccountModels,
    action_model_options,
    is_hosted_action_model,
    list_account_models,
    usable_action_model,
    usable_voice_model,
)
from lfx.base.models.voice_constants import VOICE_MODEL_TYPE, voice_assistant_enabled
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
from langflow.services.authorization import VariableAction, ensure_variable_permission
from langflow.voice_control.actions import (
    ActionItem,
    ActionModel,
    ActionModelError,
    ActionStep,
    decide,
    other_action_models,
    read_items,
)
from langflow.voice_control.preferences import read_action_model, replace_voice_model, save_action_model
from langflow.voice_control.redact import redact
from langflow.voice_control.session import (
    VoiceModel,
    VoiceSessionError,
    open_session,
    pick_voice_model,
    provider_variables,
    session_config,
)
from langflow.voice_control.tools import ACTS_ON_FLOW, CREATES_FLOW, FLOW_TOOLS, needs_review, voice_tools

# The provider of the voice models, which can also run its own models inside the voice session.
HOSTED_PROVIDER = "OpenAI"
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


class VoiceModelRead(BaseModel):
    """``shutdown_date`` is the day the provider turns the model off, once it has set one."""

    provider: str
    name: str
    icon: str
    shutdown_date: str | None = None


class VoiceModelsRead(BaseModel):
    """The models in use, and the ones that can decide the actions."""

    voice: VoiceModelRead | None = None
    action: VoiceModelRead | None = None
    action_options: list[VoiceModelRead] = Field(default_factory=list)


class ActionModelChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=300)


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
    """``action_model`` is set when the voice provider does not run it: the browser asks ``/actions`` for each step."""

    session_id: str
    sdp: str
    action_model: ActionModelChoice | None = None


class VoiceActionRequest(BaseModel):
    model: ActionModelChoice
    context: ScreenContext = Field(default_factory=ScreenContext)
    items: list[ActionItem] = Field(min_length=1, max_length=400)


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
        providers={HOSTED_PROVIDER, *get_model_providers()},
        purpose=ModelProviderPolicyPurpose.USE,
        attributes=attributes,
    )


_Active = tuple[VoiceModel, dict[str, str]]


async def _voice_model(
    session: DbSession, user: CurrentActiveUser, policy: ModelProviderPolicySnapshot
) -> _Active | None:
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


async def _voice_in_use(
    session: DbSession, user: CurrentActiveUser, policy: ModelProviderPolicySnapshot, active: _Active
) -> tuple[AccountModels | None, str]:
    """The account's models, and the voice model after replacing one the provider retired."""
    model, variables = active
    account = await asyncio.to_thread(list_account_models, variables)
    disabled = await _get_disabled_models(session=session, current_user=user)

    def allowed(name: str) -> bool:
        off = model_status_contains(disabled, model.provider, name, model_type=VOICE_MODEL_TYPE)
        return not off and policy.allows_model(model.provider, name, model_type=VOICE_MODEL_TYPE)

    return account, usable_voice_model(account, model.name, allowed)


def _hosted_model(name: str) -> ActionModel:
    return ActionModel(HOSTED_PROVIDER, name, HOSTED_PROVIDER)


def _hosted(model: ActionModel) -> bool:
    return model.provider == HOSTED_PROVIDER and is_hosted_action_model(model.name)


def _action_in_use(
    chosen: ActionModel,
    others: list[ActionModel],
    account: AccountModels | None,
    policy: ModelProviderPolicySnapshot,
) -> ActionModel | None:
    """The chosen action model, or the closest one when it was retired, turned off or blocked."""
    if chosen in others and not _hosted(chosen):
        return chosen
    wanted = chosen.name if _hosted(chosen) else DEFAULT_ACTION_MODEL
    name = usable_action_model(account, wanted, _hosted_allowed(policy))
    return _hosted_model(name) if name else next(iter(others), None)


def _hosted_allowed(policy: ModelProviderPolicySnapshot) -> Callable[[str], bool]:
    return lambda name: policy.allows_model(HOSTED_PROVIDER, name, model_type="llm")


@router.get("/models")
async def get_voice_models(
    session: DbSession, current_user: CurrentActiveUser, attributes: ProviderPolicyAttributesDependency
) -> VoiceModelsRead:
    policy = await _policy(current_user, attributes)
    active = await _voice_model(session, current_user, policy)
    if active is None:
        return VoiceModelsRead()
    account, voice = await _voice_in_use(session, current_user, policy, active)
    others = await other_action_models(current_user.id, policy)
    action = _action_in_use(await read_action_model(session, current_user), others, account, policy)
    hosted = [_hosted_model(name) for name in action_model_options(account, _hosted_allowed(policy))]
    options = list(dict.fromkeys([*([action] if action and _hosted(action) else []), *hosted, *others]))

    def read(model: ActionModel) -> VoiceModelRead:
        leaves = (account or {}).get(model.name) if model.provider == HOSTED_PROVIDER else None
        return VoiceModelRead(provider=model.provider, name=model.name, icon=model.icon, shutdown_date=leaves)

    return VoiceModelsRead(
        voice=read(_hosted_model(voice)),
        action=read(action) if action else None,
        action_options=[read(option) for option in options],
    )


@router.put("/action-model")
async def set_action_model(
    body: ActionModelChoice,
    session: DbSession,
    current_user: CurrentActiveUser,
    attributes: ProviderPolicyAttributesDependency,
) -> VoiceModelsRead:
    await ensure_variable_permission(current_user, VariableAction.WRITE, variable_user_id=current_user.id)
    offered = await get_voice_models(session, current_user, attributes)
    chosen = next(
        (option for option in offered.action_options if (option.provider, option.name) == (body.provider, body.name)),
        None,
    )
    if chosen is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"code": "unknown_action_model"})
    await save_action_model(session, current_user, ActionModel(chosen.provider, chosen.name))
    return offered.model_copy(update={"action": chosen})


@router.post("/actions")
async def decide_voice_action(
    body: VoiceActionRequest,
    session: DbSession,
    current_user: CurrentActiveUser,
    attributes: ProviderPolicyAttributesDependency,
) -> ActionStep:
    """The next step of the chosen action model, for a model that the voice provider does not run."""
    policy = await _policy(current_user, attributes)
    if await _voice_model(session, current_user, policy) is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": "no_voice_model"})
    model = ActionModel(body.model.provider, body.model.name)
    if not policy.allows_model(model.provider, model.name, model_type="llm"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"code": "action_model_blocked"})
    try:
        messages = read_items(body.items)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail={"code": "bad_items"}) from exc
    # The model can take a minute, and a request should not hold a database connection that long.
    await session.close()
    tools = await voice_tools(_excluded_tools())
    try:
        return await decide(model, current_user.id, policy, tools, body.context.model_dump(exclude_none=True), messages)
    except ActionModelError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail={"code": "action_model_failed"}) from exc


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
    account, voice = await _voice_in_use(session, current_user, policy, active)
    chosen = await read_action_model(session, current_user)
    others = [] if _hosted(chosen) else await other_action_models(current_user.id, policy)
    action = _action_in_use(chosen, others, account, policy)
    if action is None and _hosted(chosen):
        action = next(iter(await other_action_models(current_user.id, policy)), None)
    if action is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"code": "action_model_blocked"})
    config = session_config(
        voice,
        action.name if _hosted(action) else None,
        await voice_tools(_excluded_tools()),
        body.context.model_dump(exclude_none=True),
        [(turn.role, turn.text) for turn in body.history],
    )
    try:
        answer = await open_session(variables, config, body.sdp)
    except VoiceSessionError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code}) from exc
    if voice != model.name:
        enabled = await _get_enabled_models(session=session, current_user=current_user)
        await replace_voice_model(session, current_user, enabled, model.provider, model.name, voice)
    await logger.ainfo("User %s started a voice session with %s and %s", current_user.id, voice, action.name)
    return VoiceSessionRead(
        **answer,
        action_model=None if _hosted(action) else ActionModelChoice(provider=action.provider, name=action.name),
    )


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
