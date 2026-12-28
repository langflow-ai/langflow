from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession

from sqlalchemy import func, update
from sqlmodel import col, or_, select

from langflow.services.database.models.jobs.model import Job, JobStatus


async def get_jobs_by_flow_id(db: AsyncSession, flow_id: UUID, page: int = 1, size: int = 10) -> list[Job]:
    """Get jobs by flow ID with pagination.

    Args:
        db: Async database session
        flow_id: The flow ID to filter jobs by
        page: Page number (1-indexed)
        size: Number of jobs per page

    Returns:
        List of Job objects for the specified flow
    """
    statement = (
        select(Job)
        .where(Job.flow_id == flow_id)
        .order_by(col(Job.created_timestamp).desc())
        .offset((page - 1) * size)
        .limit(size)
    )

    result = await db.exec(statement)
    return list(result.all())


async def get_job_by_job_id(db: AsyncSession, job_id: UUID, user_id: UUID | None = None) -> Job | None:
    """Get a single job by its UUID.

    Args:
        db: Async database session
        job_id: The job ID to fetch
        user_id: When provided, restricts the result to jobs owned by this user
            or legacy jobs with no owner (user_id IS NULL).

    Returns:
        Job object or None if not found (or not accessible by the given user)
    """
    statement = select(Job).where(Job.job_id == job_id)
    if user_id is not None:
        statement = statement.where(or_(Job.user_id == user_id, col(Job.user_id).is_(None)))
    result = await db.exec(statement)
    return result.first()


async def update_job_status(
    db: AsyncSession,
    job_id: UUID,
    status: JobStatus,
    *,
    finished_timestamp: datetime | None = None,
) -> Job | None:
    """Update the status of a job.

    Args:
        db: Async database session
        job_id: The job ID to update
        status: The new status value
        finished_timestamp: Optional timestamp to set atomically with the status

    Returns:
        Updated Job object or None if not found
    """
    values = {"status": status}
    if finished_timestamp is not None:
        values["finished_timestamp"] = finished_timestamp

    # RETURNING hands back the updated row in the same round trip, so a status
    # change does not pay for a second SELECT. populate_existing refreshes a Job
    # the caller's session already holds.
    result = await db.exec(
        update(Job)
        .where(Job.job_id == job_id)
        .values(**values)
        .returning(Job)
        .execution_options(synchronize_session=False, populate_existing=True)
    )
    return result.scalar_one_or_none()


async def get_latest_jobs_by_asset_ids(db: AsyncSession, asset_ids: Sequence[UUID]) -> dict[UUID, Job]:
    """Get the latest job for each asset ID in a single query.

    Args:
        db: Async database session
        asset_ids: List of asset IDs to fetch jobs for

    Returns:
        Dictionary mapping asset_id to the latest Job object
    """
    if not asset_ids:
        return {}

    # Rank only IDs so historical job payloads stay in the database.
    rank = func.row_number().over(
        partition_by=col(Job.asset_id),
        order_by=(col(Job.created_timestamp).desc(), col(Job.job_id).desc()),
    )
    ranked = select(col(Job.job_id), rank.label("position")).where(col(Job.asset_id).in_(asset_ids)).subquery()
    statement = (
        select(Job)
        .join(ranked, col(Job.job_id) == ranked.c.job_id)
        .where(ranked.c.position == 1)
        .order_by(col(Job.created_timestamp).desc())
    )
    result = await db.exec(statement)
    return {job.asset_id: job for job in result.all() if job.asset_id is not None}
