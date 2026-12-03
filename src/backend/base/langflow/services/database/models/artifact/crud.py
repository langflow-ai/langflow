"""Persistence for playground artifacts: reads, the version claim, and deletes.

No HTTP and no policy lives here — the service layer (``langflow.services.playground_artifacts``)
validates and decides, this file only talks to the database.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlmodel import col, delete, func, select, update

from langflow.services.database.models.artifact.model import (
    PlaygroundArtifact,
    PlaygroundArtifactVersion,
)

if TYPE_CHECKING:
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession

MAX_ARTIFACT_LIST_LIMIT = 100


async def find_artifact_by_key(session: AsyncSession, user_id: UUID, key: str) -> PlaygroundArtifact | None:
    """Load an artifact by its owner's key, overwriting any stale copy in this session.

    ``populate_existing`` matters for the retry after a lost version claim: without it
    the identity map hands back the ``latest_version`` this session already read, the
    retry re-claims the number it just lost, and every attempt fails for the same
    reason instead of converging on the winner's version.
    """
    stmt = (
        select(PlaygroundArtifact)
        .where(PlaygroundArtifact.user_id == user_id, PlaygroundArtifact.key == key)
        .execution_options(populate_existing=True)
    )
    return (await session.exec(stmt)).first()


async def query_artifacts(
    session: AsyncSession,
    user_id: UUID,
    *,
    limit: int = 50,
    offset: int = 0,
    search: str | None = None,
    kind: str | None = None,
    flow_id: UUID | None = None,
) -> tuple[list[PlaygroundArtifact], int]:
    """Return one page of a user's artifacts, newest update first, with the unpaged total."""
    filters = [PlaygroundArtifact.user_id == user_id]
    if search:
        pattern = f"%{search.strip()}%"
        filters.append(col(PlaygroundArtifact.title).ilike(pattern) | col(PlaygroundArtifact.key).ilike(pattern))
    if kind:
        filters.append(PlaygroundArtifact.kind == kind)
    if flow_id is not None:
        filters.append(PlaygroundArtifact.flow_id == flow_id)

    total = (await session.exec(select(func.count(PlaygroundArtifact.id)).where(*filters))).one()
    rows = (
        await session.exec(
            select(PlaygroundArtifact)
            .where(*filters)
            .order_by(col(PlaygroundArtifact.updated_at).desc(), col(PlaygroundArtifact.id))
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return list(rows), int(total or 0)


async def find_artifact_versions(session: AsyncSession, artifact_id: UUID) -> list[PlaygroundArtifactVersion]:
    """Version rows of one artifact, newest first. Content is included; callers project it away."""
    stmt = (
        select(PlaygroundArtifactVersion)
        .where(PlaygroundArtifactVersion.artifact_id == artifact_id)
        .order_by(col(PlaygroundArtifactVersion.version).desc())
    )
    return list((await session.exec(stmt)).all())


async def find_artifact_version(
    session: AsyncSession, artifact_id: UUID, version: int
) -> PlaygroundArtifactVersion | None:
    stmt = select(PlaygroundArtifactVersion).where(
        PlaygroundArtifactVersion.artifact_id == artifact_id,
        PlaygroundArtifactVersion.version == version,
    )
    return (await session.exec(stmt)).first()


async def claim_next_artifact_version(session: AsyncSession, artifact_id: UUID, expected_version: int) -> int | None:
    """Take the right to write version ``expected_version + 1``, atomically.

    A ``SELECT`` followed by a Python comparison is not enough and ``with_for_update``
    buys nothing: SQLite ignores ``FOR UPDATE``, so every concurrent reviser reads the
    same ``latest_version``, every comparison passes, and all of them write — the same
    lost update that ``claim_version_token`` in ``api/v1/flow_conflict.py`` exists to
    stop. One conditional UPDATE is indivisible on every backend: only the caller that
    moves the row off ``expected_version`` proceeds.

    Returns the claimed version number, or ``None`` when another writer got there first.
    """
    claimed = expected_version + 1
    result = await session.exec(
        update(PlaygroundArtifact)
        .where(PlaygroundArtifact.id == artifact_id, PlaygroundArtifact.latest_version == expected_version)
        .values(latest_version=claimed, updated_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 0:
        return None
    return claimed


async def save_artifact_version(
    session: AsyncSession,
    *,
    artifact_id: UUID,
    version: int,
    content: str,
    session_id: str | None,
) -> PlaygroundArtifactVersion:
    """Insert one version row. ``UNIQUE(artifact_id, version)`` is the last line of defence."""
    row = PlaygroundArtifactVersion(
        artifact_id=artifact_id,
        version=version,
        content=content,
        size_bytes=len(content.encode("utf-8")),
        session_id=session_id,
    )
    # Savepoint: a unique-constraint clash must leave the caller's transaction usable.
    async with session.begin_nested():
        session.add(row)
        await session.flush()
        await session.refresh(row)
    return row


async def save_new_artifact(
    session: AsyncSession,
    *,
    user_id: UUID,
    key: str,
    title: str,
    kind: str,
    language: str | None,
    flow_id: UUID | None,
) -> PlaygroundArtifact:
    """Insert the metadata row at version 1 inside a savepoint, so a unique-key clash is recoverable."""
    artifact = PlaygroundArtifact(
        user_id=user_id,
        key=key,
        title=title,
        kind=kind,
        language=language,
        flow_id=flow_id,
        latest_version=1,
    )
    async with session.begin_nested():
        session.add(artifact)
        await session.flush()
        await session.refresh(artifact)
    return artifact


async def save_artifact_title(session: AsyncSession, artifact: PlaygroundArtifact, title: str) -> PlaygroundArtifact:
    artifact.title = title
    artifact.updated_at = datetime.now(timezone.utc)
    session.add(artifact)
    await session.flush()
    await session.refresh(artifact)
    return artifact


async def delete_artifact(session: AsyncSession, artifact: PlaygroundArtifact) -> None:
    """Delete an artifact and its versions.

    The version rows are removed explicitly because SQLite does not enforce the
    ``ON DELETE CASCADE`` in the DDL; the ORM relationship cascade covers
    ``session.delete``, but this path deletes by id and must not leave orphans.
    """
    await session.exec(delete(PlaygroundArtifactVersion).where(PlaygroundArtifactVersion.artifact_id == artifact.id))
    await session.exec(delete(PlaygroundArtifact).where(PlaygroundArtifact.id == artifact.id))
    await session.flush()
