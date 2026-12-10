"""Persona metadata that presents a chat-capable flow as an agent in the Agents hub."""

from datetime import datetime, timezone
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import ForeignKey
from sqlmodel import JSON, Column, Field, SQLModel


class AgentProfile(SQLModel, table=True):  # type: ignore[call-arg]
    """One row per flow: how the flow looks and greets people in the Agents hub.

    Kept out of the ``flow`` table so the hub can evolve (avatars, voices,
    personas) without widening every flow read. Absent row == defaults derived
    from the flow itself (name, description, icon, gradient).
    """

    __tablename__ = "agent_profile"

    flow_id: UUID = Field(
        sa_column=Column(sa.Uuid(), ForeignKey("flow.id", ondelete="CASCADE"), primary_key=True),
    )
    user_id: UUID = Field(
        sa_column=Column(sa.Uuid(), ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True),
    )
    display_name: str | None = Field(default=None, max_length=80)
    tagline: str | None = Field(default=None, max_length=160)
    # A profile picture path ("People/People Avatar-01-05.svg"), served by
    # /files/profile_pictures like user avatars. None == a seeded default.
    avatar_picture: str | None = Field(default=None, max_length=255)
    greeting: str | None = Field(default=None, sa_column=Column(sa.Text(), nullable=True))
    starter_prompts: list[str] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    pinned: bool = Field(default=False)
    hidden: bool = Field(default=False)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
