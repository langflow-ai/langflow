"""Agents hub: present each chat-capable flow as an agent with a persona.

A flow is an *agent* here when a message can enter (``ChatInput``) and a reply
can leave (``ChatOutput``). The hub reads persona metadata from
``agent_profile`` and falls back to the flow's own name, description, icon and
gradient when no profile row exists, so every chat flow shows up without any
setup. Execution and history reuse the existing ``/run/session`` and
``/monitor/messages`` routes; this router only owns the persona layer.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator
from sqlmodel import col, select

from langflow.api.utils import CurrentActiveUser, DbSession
from langflow.services.authorization import FlowAction, ensure_flow_permission
from langflow.services.authorization.fetch import authorized_or_owner_scoped, deny_to_404
from langflow.services.database.models.agent_profile.model import AgentProfile
from langflow.services.database.models.flow.model import Flow, is_virtual_flow_id, persisted_flow_history_filter
from langflow.services.deps import get_settings_service

router = APIRouter(prefix="/agents", tags=["Agents"])

_CHAT_INPUT_TYPES = frozenset({"ChatInput"})
_CHAT_OUTPUT_TYPES = frozenset({"ChatOutput"})
_MAX_STARTER_PROMPTS = 4
_MAX_STARTER_PROMPT_LENGTH = 200
_MAX_GREETING_LENGTH = 1000

# Agent avatars reuse the profile pictures users pick for themselves
# (``<folder>/<file>`` under profile_pictures, e.g. "People/People Avatar-01-05.svg").
_PICTURE_PATH = re.compile(r"^[A-Za-z0-9_-]+/[A-Za-z0-9 _.-]+\.(svg|png|jpe?g|webp)$")


def profile_picture_exists(path: str) -> bool:
    """True when ``path`` names a profile picture the files API can serve."""
    folder, _, name = path.partition("/")
    if not _PICTURE_PATH.match(path) or ".." in path:
        return False
    from langflow.initial_setup import setup

    bases = [Path(setup.__file__).parent / "profile_pictures"]
    config_dir = get_settings_service().settings.config_dir
    if config_dir:
        bases.insert(0, Path(config_dir) / "profile_pictures")
    return any((base / folder / name).is_file() for base in bases)


def is_chat_capable(data: dict | None) -> bool:
    """True when the flow graph has both a chat entry and a chat reply node."""
    if not isinstance(data, dict):
        return False
    has_input = has_output = False
    for node in data.get("nodes") or []:
        node_type = (node.get("data") or {}).get("type") if isinstance(node, dict) else None
        if node_type in _CHAT_INPUT_TYPES:
            has_input = True
        elif node_type in _CHAT_OUTPUT_TYPES:
            has_output = True
        if has_input and has_output:
            return True
    return False


class AgentRead(BaseModel):
    """An agent card: the flow's identity merged with its (optional) profile."""

    id: UUID
    flow_name: str
    display_name: str
    tagline: str | None = None
    description: str | None = None
    avatar_picture: str | None = None
    icon: str | None = None
    gradient: str | None = None
    greeting: str | None = None
    starter_prompts: list[str] = Field(default_factory=list)
    pinned: bool = False
    hidden: bool = False
    has_profile: bool = False
    updated_at: datetime | None = None


class AgentProfileUpdate(BaseModel):
    """Partial persona update; omitted fields keep their stored value."""

    display_name: str | None = Field(default=None, max_length=80)
    tagline: str | None = Field(default=None, max_length=160)
    avatar_picture: str | None = Field(default=None, max_length=255)
    greeting: str | None = Field(default=None, max_length=_MAX_GREETING_LENGTH)
    starter_prompts: list[str] | None = None
    pinned: bool | None = None
    hidden: bool | None = None

    @field_validator("avatar_picture")
    @classmethod
    def _check_picture(cls, value: str | None) -> str | None:
        if value in (None, ""):
            return None
        if not profile_picture_exists(value):
            msg = 'avatar_picture must be an existing profile picture such as "People/People Avatar-01-05.svg"'
            raise ValueError(msg)
        return value

    @field_validator("starter_prompts")
    @classmethod
    def _check_prompts(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = [prompt.strip() for prompt in value if prompt and prompt.strip()]
        if len(cleaned) > _MAX_STARTER_PROMPTS:
            msg = f"At most {_MAX_STARTER_PROMPTS} starter prompts are allowed"
            raise ValueError(msg)
        if any(len(prompt) > _MAX_STARTER_PROMPT_LENGTH for prompt in cleaned):
            msg = f"Starter prompts must be at most {_MAX_STARTER_PROMPT_LENGTH} characters"
            raise ValueError(msg)
        return cleaned


def _to_agent(flow: Flow, profile: AgentProfile | None) -> AgentRead:
    return AgentRead(
        id=flow.id,
        flow_name=flow.name,
        display_name=(profile.display_name if profile and profile.display_name else flow.name),
        tagline=profile.tagline if profile else None,
        description=flow.description,
        # A picture that no longer exists falls back to the frontend's seeded
        # default (the avatar shows that one when the image fails to load).
        avatar_picture=profile.avatar_picture if profile else None,
        icon=flow.icon,
        gradient=flow.gradient,
        greeting=profile.greeting if profile else None,
        starter_prompts=list(profile.starter_prompts or []) if profile else [],
        pinned=bool(profile and profile.pinned),
        hidden=bool(profile and profile.hidden),
        has_profile=profile is not None,
        updated_at=flow.updated_at,
    )


async def _load_flow_or_404(session: DbSession, *, flow_id: UUID, user: CurrentActiveUser, action: FlowAction) -> Flow:
    flow = None
    if not is_virtual_flow_id(flow_id):
        flow = await authorized_or_owner_scoped(
            session,
            Flow,
            id_column=Flow.id,
            resource_id=flow_id,
            owner_column=Flow.user_id,
            owner_id=user.id,
        )
    if flow is None or flow.is_component:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")
    try:
        await ensure_flow_permission(
            user,
            action,
            flow_id=flow.id,
            flow_user_id=flow.user_id,
            workspace_id=getattr(flow, "workspace_id", None),
            folder_id=getattr(flow, "folder_id", None),
        )
    except HTTPException as exc:
        raise deny_to_404(exc, "Agent not found") from exc
    return flow


@router.get("", response_model=list[AgentRead])
@router.get("/", response_model=list[AgentRead], include_in_schema=False)
async def list_agents(
    session: DbSession,
    current_user: CurrentActiveUser,
    include_hidden: Annotated[bool, Query()] = False,  # noqa: FBT002
) -> list[AgentRead]:
    """List the caller's chat-capable flows as agents, pinned first then most recent."""
    flows = (
        await session.exec(
            select(Flow)
            .where(Flow.user_id == current_user.id)
            .where(col(Flow.is_component).is_not(True))
            .where(persisted_flow_history_filter())
        )
    ).all()
    agent_flows = [flow for flow in flows if is_chat_capable(flow.data)]
    if not agent_flows:
        return []

    profiles = {
        profile.flow_id: profile
        for profile in (
            await session.exec(
                select(AgentProfile).where(col(AgentProfile.flow_id).in_([flow.id for flow in agent_flows]))
            )
        ).all()
    }
    agents = [_to_agent(flow, profiles.get(flow.id)) for flow in agent_flows]
    if not include_hidden:
        agents = [agent for agent in agents if not agent.hidden]
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    agents.sort(key=lambda agent: (agent.pinned, _as_aware(agent.updated_at) or epoch), reverse=True)
    return agents


def _as_aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


@router.get("/{flow_id}", response_model=AgentRead)
async def get_agent(flow_id: UUID, session: DbSession, current_user: CurrentActiveUser) -> AgentRead:
    flow = await _load_flow_or_404(session, flow_id=flow_id, user=current_user, action=FlowAction.READ)
    if not is_chat_capable(flow.data):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")
    profile = await session.get(AgentProfile, flow.id)
    return _to_agent(flow, profile)


@router.patch("/{flow_id}/profile", response_model=AgentRead)
async def update_agent_profile(
    flow_id: UUID,
    update: AgentProfileUpdate,
    session: DbSession,
    current_user: CurrentActiveUser,
) -> AgentRead:
    """Create or update the agent persona for a flow the caller can write."""
    flow = await _load_flow_or_404(session, flow_id=flow_id, user=current_user, action=FlowAction.WRITE)
    profile = await session.get(AgentProfile, flow.id)
    if profile is None:
        # Owned by the flow owner, not the editor, so it follows the flow.
        profile = AgentProfile(flow_id=flow.id, user_id=flow.user_id or current_user.id)

    for field_name, value in update.model_dump(exclude_unset=True).items():
        if field_name in {"pinned", "hidden"} and value is None:
            continue
        setattr(profile, field_name, value)
    profile.updated_at = datetime.now(timezone.utc)
    session.add(profile)
    await session.commit()
    await session.refresh(profile)
    return _to_agent(flow, profile)
