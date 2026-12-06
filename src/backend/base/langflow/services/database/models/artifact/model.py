"""Playground artifact tables: one metadata row plus its append-only version rows.

The chat message keeps only a small reference (artifact id + version); the rendered
content lives here, in ``artifact_version.content``, so a long HTML page or code file
never has to travel inside message history.

Naming: the word "artifact" is already taken twice in this codebase — the flow-pool
artifacts in the frontend (``types/api/index.ts``) and ``lfx.schema.artifact``'s
``ArtifactType``. The SQLModel classes are therefore ``PlaygroundArtifact`` /
``PlaygroundArtifactVersion`` while the tables keep the plain ``artifact`` /
``artifact_version`` names the erase inventory registers.

``user_id`` is a real, non-null FK: an anonymous public-playground actor has no
``user`` row, so it cannot own an artifact (the service refuses it). ``flow_id`` is
nullable with ``ON DELETE SET NULL`` because a public or virtual flow id may have no
``flow`` row at all, and because an artifact outlives the flow that produced it.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Text, UniqueConstraint, func
from sqlalchemy.sql.naming import conv
from sqlmodel import Field, Relationship, SQLModel

if TYPE_CHECKING:
    from langflow.services.database.models.user.model import User

ARTIFACT_KEY_MAX_LENGTH = 128
ARTIFACT_TITLE_MAX_LENGTH = 255
ARTIFACT_LANGUAGE_MAX_LENGTH = 32
ARTIFACT_CONTENT_MAX_BYTES = 2 * 1024 * 1024
# The only ``<script src>`` values a document artifact may name. They are tokens,
# not URLs: the frontend's srcdoc builder rewrites them to the libraries bundled
# with the app (``playground-artifact-libs.manifest.ts``), so an artifact can never
# pull code from a CDN or pin a version of its own.
ARTIFACT_SCRIPT_LIB_TOKENS: tuple[str, ...] = ("artifact-lib:chartjs", "artifact-lib:mermaid")


class ArtifactKind(str, Enum):
    """What the panel beside the chat should render. Mirrored by the migration's check constraint."""

    HTML = "html"
    MARKDOWN = "markdown"
    SVG = "svg"
    MERMAID = "mermaid"
    CODE = "code"


ARTIFACT_KIND_VALUES: tuple[str, ...] = tuple(kind.value for kind in ArtifactKind)


class PlaygroundArtifact(SQLModel, table=True):  # type: ignore[call-arg]
    __tablename__ = "artifact"
    __table_args__ = (
        UniqueConstraint("user_id", "key", name="uq_artifact_user_key"),
        CheckConstraint(
            "kind IN (" + ", ".join(f"'{value}'" for value in ARTIFACT_KIND_VALUES) + ")",
            name=conv("ck_artifact_kind"),
        ),
        CheckConstraint("latest_version >= 1", name=conv("ck_artifact_latest_version")),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    key: str = Field(index=True, nullable=False, max_length=ARTIFACT_KEY_MAX_LENGTH)
    title: str = Field(nullable=False, max_length=ARTIFACT_TITLE_MAX_LENGTH)
    kind: str = Field(nullable=False)
    language: str | None = Field(default=None, nullable=True, max_length=ARTIFACT_LANGUAGE_MAX_LENGTH)
    user_id: UUID = Field(
        sa_column=Column(sa.Uuid(), ForeignKey("user.id", ondelete="CASCADE"), index=True, nullable=False),
    )
    flow_id: UUID | None = Field(
        default=None,
        sa_column=Column(sa.Uuid(), ForeignKey("flow.id", ondelete="SET NULL"), index=True, nullable=True),
    )
    latest_version: int = Field(default=1, nullable=False)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True, server_default=func.now()),
    )

    user: "User" = Relationship(back_populates="artifacts")
    # SQLite never enforces ON DELETE, so the ORM cascade is what actually reaps
    # versions when an artifact row is deleted through the session.
    versions: list["PlaygroundArtifactVersion"] = Relationship(
        back_populates="artifact",
        sa_relationship_kwargs={"cascade": "all, delete, delete-orphan"},
    )


class PlaygroundArtifactVersion(SQLModel, table=True):  # type: ignore[call-arg]
    __tablename__ = "artifact_version"
    __table_args__ = (
        UniqueConstraint("artifact_id", "version", name="uq_artifact_version_number"),
        CheckConstraint("version >= 1", name=conv("ck_artifact_version_number")),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    artifact_id: UUID = Field(
        sa_column=Column(sa.Uuid(), ForeignKey("artifact.id", ondelete="CASCADE"), index=True, nullable=False),
    )
    version: int = Field(nullable=False)
    content: str = Field(sa_column=Column(Text, nullable=False))
    size_bytes: int = Field(nullable=False)
    session_id: str | None = Field(default=None, nullable=True)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )

    artifact: PlaygroundArtifact = Relationship(back_populates="versions")
