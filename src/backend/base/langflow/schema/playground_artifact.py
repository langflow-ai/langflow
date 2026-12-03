"""Wire shapes for ``/api/v1/artifacts``.

Named ``playground_artifact`` to stay clear of ``lfx.schema.artifact`` (``ArtifactType``,
the flow-pool artifact types) and of the frontend's flow-pool ``artifacts``.
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class ArtifactInfo(BaseModel):
    """One artifact as the gallery and the chat reference see it. No content."""

    id: UUID
    key: str
    title: str
    kind: str
    language: str | None = None
    flow_id: UUID | None = None
    latest_version: int
    created_at: datetime
    updated_at: datetime


class ArtifactVersionInfo(BaseModel):
    """One revision, without its content."""

    version: int
    size_bytes: int
    session_id: str | None = None
    created_at: datetime


class ArtifactDetail(ArtifactInfo):
    versions: list[ArtifactVersionInfo] = Field(default_factory=list)


class ArtifactVersionContent(BaseModel):
    """One revision with the bytes the panel renders."""

    artifact_id: UUID
    version: int
    kind: str
    language: str | None = None
    # The panel header shows the title next to the content, so it ships with it.
    title: str
    content: str
    size_bytes: int
    session_id: str | None = None
    created_at: datetime


class ArtifactListResponse(BaseModel):
    """Paging envelope; same fields as ``PaginatedChunkResponse`` with the list renamed."""

    artifacts: list[ArtifactInfo]
    total: int
    page: int
    limit: int
    total_pages: int


class ArtifactTitleUpdate(BaseModel):
    title: str
