"""Owner-scoped routes for playground artifacts. Orchestration only — no business rules here."""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Query

from langflow.api.utils import CurrentActiveUser, DbSession
from langflow.schema.playground_artifact import (
    ArtifactDetail,
    ArtifactInfo,
    ArtifactListResponse,
    ArtifactTitleUpdate,
    ArtifactVersionContent,
    ArtifactVersionInfo,
)
from langflow.services.authorization.fetch import authorized_or_owner_scoped
from langflow.services.database.models.artifact.crud import (
    delete_artifact,
    find_artifact_version,
    find_artifact_versions,
    query_artifacts,
    save_artifact_title,
)
from langflow.services.database.models.artifact.model import PlaygroundArtifact
from langflow.services.playground_artifacts.exceptions import (
    ArtifactAnonymousActorError,
    ArtifactEmptyInputError,
    ArtifactNotFoundError,
    ArtifactValidationError,
    ArtifactVersionConflictError,
    PlaygroundArtifactError,
)
from langflow.services.playground_artifacts.validation import validate_artifact_kind, validate_artifact_title

router = APIRouter(tags=["Artifacts"], prefix="/artifacts")

ARTIFACT_NOT_FOUND = "Artifact not found"
VERSION_NOT_FOUND = "Artifact version not found"
MAX_ARTIFACT_PAGE_SIZE = 100


def artifact_http_error(exc: PlaygroundArtifactError) -> HTTPException:
    """Map a service refusal to its HTTP class. Shared with the artifact tools (PR 2)."""
    if isinstance(exc, ArtifactEmptyInputError):
        return HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=str(exc))
    if isinstance(exc, ArtifactValidationError):
        return HTTPException(status_code=HTTPStatus.UNPROCESSABLE_ENTITY, detail=str(exc))
    if isinstance(exc, ArtifactNotFoundError):
        return HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=str(exc))
    if isinstance(exc, ArtifactAnonymousActorError):
        return HTTPException(status_code=HTTPStatus.FORBIDDEN, detail=str(exc))
    if isinstance(exc, ArtifactVersionConflictError):
        return HTTPException(
            status_code=HTTPStatus.CONFLICT,
            detail={
                "code": "artifact_version_conflict",
                "artifact_id": str(exc.artifact_id) if exc.artifact_id is not None else None,
                "current_version": exc.current_version,
                "message": str(exc),
            },
        )
    return HTTPException(status_code=HTTPStatus.INTERNAL_SERVER_ERROR, detail="Artifact operation failed")


async def fetch_artifact(artifact_id: UUID, current_user: CurrentActiveUser, session: DbSession) -> PlaygroundArtifact:
    """Load one artifact for this caller, or 404.

    Share-aware fetch: under the OSS pass-through this is the owner-scoped query, so
    another user's artifact answers 404 rather than 403 and UUIDs stay unprobeable.
    An authorization plugin that supports cross-user fetch resolves a share grant here.
    """
    artifact = await authorized_or_owner_scoped(
        session,
        PlaygroundArtifact,
        id_column=PlaygroundArtifact.id,
        resource_id=artifact_id,
        owner_column=PlaygroundArtifact.user_id,
        owner_id=current_user.id,
    )
    if artifact is None:
        raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=ARTIFACT_NOT_FOUND)
    return artifact


def _info(artifact: PlaygroundArtifact) -> ArtifactInfo:
    return ArtifactInfo.model_validate(artifact, from_attributes=True)


@router.get("", status_code=HTTPStatus.OK)
@router.get("/", status_code=HTTPStatus.OK)
async def list_artifacts(
    current_user: CurrentActiveUser,
    session: DbSession,
    limit: Annotated[int, Query(ge=1, le=MAX_ARTIFACT_PAGE_SIZE)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    search: Annotated[str | None, Query()] = None,
    kind: Annotated[str | None, Query()] = None,
    flow_id: Annotated[UUID | None, Query()] = None,
) -> ArtifactListResponse:
    """One page of the caller's artifacts, most recently updated first."""
    if kind is not None:
        try:
            kind = validate_artifact_kind(kind)
        except PlaygroundArtifactError as exc:
            raise artifact_http_error(exc) from exc

    rows, total = await query_artifacts(
        session,
        current_user.id,
        limit=limit,
        offset=offset,
        search=search,
        kind=kind,
        flow_id=flow_id,
    )
    return ArtifactListResponse(
        artifacts=[_info(row) for row in rows],
        total=total,
        page=offset // limit + 1,
        limit=limit,
        total_pages=-(-total // limit),
    )


@router.get("/{artifact_id}", status_code=HTTPStatus.OK)
async def read_artifact(
    artifact_id: UUID,
    current_user: CurrentActiveUser,
    session: DbSession,
) -> ArtifactDetail:
    """Metadata plus the version list. Content is fetched one version at a time."""
    artifact = await fetch_artifact(artifact_id, current_user, session)
    versions = await find_artifact_versions(session, artifact.id)
    return ArtifactDetail(
        **_info(artifact).model_dump(),
        versions=[ArtifactVersionInfo.model_validate(version, from_attributes=True) for version in versions],
    )


@router.get("/{artifact_id}/versions/{version}", status_code=HTTPStatus.OK)
async def read_artifact_version(
    artifact_id: UUID,
    version: Annotated[int, Path(ge=1)],
    current_user: CurrentActiveUser,
    session: DbSession,
) -> ArtifactVersionContent:
    artifact = await fetch_artifact(artifact_id, current_user, session)
    row = await find_artifact_version(session, artifact.id, version)
    if row is None:
        raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=VERSION_NOT_FOUND)
    return ArtifactVersionContent(
        artifact_id=artifact.id,
        version=row.version,
        kind=artifact.kind,
        language=artifact.language,
        title=artifact.title,
        content=row.content,
        size_bytes=row.size_bytes,
        session_id=row.session_id,
        created_at=row.created_at,
    )


@router.patch("/{artifact_id}", status_code=HTTPStatus.OK)
async def rename_artifact(
    artifact_id: UUID,
    payload: ArtifactTitleUpdate,
    current_user: CurrentActiveUser,
    session: DbSession,
) -> ArtifactInfo:
    """Rename an artifact. Title is the only mutable field; content arrives as a new version."""
    artifact = await fetch_artifact(artifact_id, current_user, session)
    try:
        title = validate_artifact_title(payload.title)
    except PlaygroundArtifactError as exc:
        raise artifact_http_error(exc) from exc
    return _info(await save_artifact_title(session, artifact, title))


@router.delete("/{artifact_id}", status_code=HTTPStatus.NO_CONTENT)
async def remove_artifact(
    artifact_id: UUID,
    current_user: CurrentActiveUser,
    session: DbSession,
) -> None:
    """Delete an artifact and every version of it."""
    artifact = await fetch_artifact(artifact_id, current_user, session)
    await delete_artifact(session, artifact)
