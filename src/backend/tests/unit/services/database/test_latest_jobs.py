from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from langflow.services.database.models.jobs.crud import get_latest_jobs_by_asset_ids
from langflow.services.database.models.jobs.model import Job
from sqlalchemy import event
from sqlmodel.ext.asyncio.session import AsyncSession


@pytest.mark.asyncio
async def test_latest_jobs_loads_only_one_row_per_requested_asset(async_session: AsyncSession):
    first, second, other, missing = (uuid4() for _ in range(4))
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    for number, asset, seconds in [(1, first, 0), (2, first, 1), (3, second, 0), (4, second, 0), (5, other, 2)]:
        async_session.add(
            Job(
                job_id=UUID(int=number),
                flow_id=uuid4(),
                asset_id=asset,
                created_timestamp=start + timedelta(seconds=seconds),
            )
        )
    await async_session.flush()
    async_session.expunge_all()
    loaded = []

    @event.listens_for(async_session.sync_session, "loaded_as_persistent")
    def record_job(_session, instance):
        if isinstance(instance, Job):
            loaded.append(instance.job_id)

    jobs = await get_latest_jobs_by_asset_ids(async_session, [first, second, first, missing])

    assert sorted(loaded) == [UUID(int=2), UUID(int=4)]
    assert {key: job.job_id for key, job in jobs.items()} == {first: UUID(int=2), second: UUID(int=4)}
    assert await get_latest_jobs_by_asset_ids(async_session, []) == {}
