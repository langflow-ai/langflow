"""Create or revise a playground artifact: the one write path for this feature.

Both the API layer and the artifact tools (PR 2) go through ``create_artifact_revision``,
so the anonymous refusal, the input rules and the version claim cannot be bypassed by
one caller. The function flushes but never commits — the caller's session scope owns
the transaction boundary.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from lfx.log import logger
from lfx.services.authorization.base import PUBLIC_ANONYMOUS_ACTOR_ID
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from langflow.services.database.models.artifact.crud import (
    claim_next_artifact_version,
    find_artifact_by_key,
    save_artifact_version,
    save_new_artifact,
)
from langflow.services.database.models.artifact.model import PlaygroundArtifact, PlaygroundArtifactVersion
from langflow.services.playground_artifacts.exceptions import (
    ANONYMOUS_ACTOR_MESSAGE,
    ArtifactAnonymousActorError,
    ArtifactValidationError,
    ArtifactVersionConflictError,
)
from langflow.services.playground_artifacts.validation import (
    validate_artifact_content,
    validate_artifact_key,
    validate_artifact_kind,
    validate_artifact_language,
    validate_artifact_title,
)

if TYPE_CHECKING:
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession

MAX_VERSION_CLAIM_ATTEMPTS = 3


class ArtifactRevision(NamedTuple):
    artifact: PlaygroundArtifact
    version: PlaygroundArtifactVersion


async def create_artifact_revision(
    session: AsyncSession,
    *,
    actor_id: UUID,
    key: str,
    title: str,
    kind: str,
    content: str,
    language: str | None = None,
    session_id: str | None = None,
    flow_id: UUID | None = None,
    expected_version: int | None = None,
) -> ArtifactRevision:
    """Write version 1 of a new artifact, or the next version of an existing one.

    ``expected_version`` is a precondition: the caller claims it is revising exactly
    that version, and a mismatch is a 409 rather than a silent overwrite of someone
    else's revision. Without it, a lost claim is retried against the version the
    winner left behind, bounded by ``MAX_VERSION_CLAIM_ATTEMPTS``.
    """
    if actor_id == PUBLIC_ANONYMOUS_ACTOR_ID:
        raise ArtifactAnonymousActorError(ANONYMOUS_ACTOR_MESSAGE)

    key = validate_artifact_key(key)
    title = validate_artifact_title(title)
    kind = validate_artifact_kind(kind)
    language = validate_artifact_language(language, kind)
    content = validate_artifact_content(content, kind)

    for attempt in range(MAX_VERSION_CLAIM_ATTEMPTS):
        existing = await find_artifact_by_key(session, actor_id, key)
        if existing is None:
            created = await _insert_first_version(
                session,
                actor_id=actor_id,
                key=key,
                title=title,
                kind=kind,
                language=language,
                content=content,
                session_id=session_id,
                flow_id=flow_id,
            )
            if created is not None:
                return created
            continue  # Another caller created the same key between the read and the insert.

        revised = await _insert_next_version(
            session,
            existing=existing,
            kind=kind,
            language=language,
            content=content,
            session_id=session_id,
            expected_version=expected_version,
        )
        if revised is not None:
            return revised
        if expected_version is not None:
            raise await _conflict(session, existing.id, expected_version)
        await logger.adebug(
            "Artifact version claim lost, retrying (artifact_id=%s, attempt=%d/%d)",
            existing.id,
            attempt + 1,
            MAX_VERSION_CLAIM_ATTEMPTS,
        )

    artifact = await find_artifact_by_key(session, actor_id, key)
    raise await _conflict(session, artifact.id if artifact else None, expected_version)


async def _insert_first_version(
    session: AsyncSession,
    *,
    actor_id: UUID,
    key: str,
    title: str,
    kind: str,
    language: str | None,
    content: str,
    session_id: str | None,
    flow_id: UUID | None,
) -> ArtifactRevision | None:
    """Insert the metadata row plus version 1, or ``None`` if the key was taken meanwhile."""
    try:
        artifact = await save_new_artifact(
            session,
            user_id=actor_id,
            key=key,
            title=title,
            kind=kind,
            language=language,
            flow_id=flow_id,
        )
    except IntegrityError as exc:
        if "uq_artifact_user_key" not in str(exc.orig).lower():
            raise
        return None
    version = await save_artifact_version(
        session, artifact_id=artifact.id, version=1, content=content, session_id=session_id
    )
    await logger.adebug("Artifact created (artifact_id=%s, version=1, session_id=%s)", artifact.id, session_id)
    return ArtifactRevision(artifact, version)


async def _insert_next_version(
    session: AsyncSession,
    *,
    existing: PlaygroundArtifact,
    kind: str,
    language: str | None,
    content: str,
    session_id: str | None,
    expected_version: int | None,
) -> ArtifactRevision | None:
    """Claim and insert the next version, or ``None`` when the claim was lost."""
    if kind != existing.kind:
        msg = (
            f"Artifact kind cannot change between versions: this artifact is '{existing.kind}', "
            f"the revision claims '{kind}'. Use a different key for a different kind."
        )
        raise ArtifactValidationError(msg)
    # A revision that omits the language keeps the stored one; one that names a
    # different language is refused, because the panel renders by (kind, language).
    if language is not None and language != existing.language:
        msg = (
            f"Artifact language cannot change between versions: this artifact is "
            f"'{existing.language}', the revision claims '{language}'."
        )
        raise ArtifactValidationError(msg)

    target = existing.latest_version if expected_version is None else expected_version
    claimed = await claim_next_artifact_version(session, existing.id, target)
    if claimed is None:
        return None
    try:
        version = await save_artifact_version(
            session, artifact_id=existing.id, version=claimed, content=content, session_id=session_id
        )
    except IntegrityError as exc:
        # The unique constraint is the backstop for the claim: a duplicate here means
        # a writer inserted this number without claiming it, so treat the claim as
        # lost and let the bounded loop (or the caller's precondition) decide.
        if "uq_artifact_version_number" not in str(exc.orig).lower():
            raise
        return None
    await logger.adebug(
        "Artifact revised (artifact_id=%s, version=%d, session_id=%s)", existing.id, claimed, session_id
    )
    return ArtifactRevision(existing, version)


async def _conflict(
    session: AsyncSession, artifact_id: UUID | None, expected_version: int | None
) -> ArtifactVersionConflictError:
    """Build the 409 payload by re-reading the version the winner left behind.

    No rollback: a lost claim wrote nothing, and rolling back would expire the
    caller's ORM objects and turn their conflict into an opaque 500.
    """
    current = 0
    if artifact_id is not None:
        current = (
            await session.exec(select(PlaygroundArtifact.latest_version).where(PlaygroundArtifact.id == artifact_id))
        ).first() or 0
    msg = (
        f"Artifact was revised by another writer: expected version {expected_version}, current version is {current}."
        if expected_version is not None
        else f"Artifact version could not be claimed after {MAX_VERSION_CLAIM_ATTEMPTS} attempts; "
        f"current version is {current}."
    )
    return ArtifactVersionConflictError(msg, artifact_id=artifact_id, current_version=int(current))
