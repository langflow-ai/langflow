import asyncio

import pytest
from langflow.services.job_queue.service import JobQueueService


@pytest.mark.asyncio
async def test_cancel_build_finishes_a_waiting_in_memory_reader():
    service = JobQueueService()
    queue, _ = service.create_queue("build")
    running = asyncio.Event()
    waiting = asyncio.Event()
    last_event = ("progress", b"stopping", 1.0)

    async def build():
        running.set()
        try:
            await asyncio.Event().wait()
        finally:
            queue.put_nowait(last_event)

    async def read_events():
        waiting.set()
        return await queue.get(), await queue.get()

    service.start_job("build", build())
    await running.wait()
    reader = asyncio.create_task(read_events())
    await waiting.wait()

    with pytest.raises(asyncio.CancelledError, match="LANGFLOW_USER_CANCELLED"):
        await service.cancel_job("build")
    event, terminal = await asyncio.wait_for(reader, timeout=2)
    assert event == last_event
    assert terminal[:2] == (None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("replace", [False, True], ids=["second-cancel", "replacement"])
async def test_cancel_notifies_only_once_for_the_current_producer(*, replace):
    service = JobQueueService()
    queue, _ = service.create_queue("build")
    running = asyncio.Event()
    stopping = asyncio.Event()
    release = asyncio.Event()

    async def build():
        running.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopping.set()
            await release.wait()

    service.start_job("build", build())
    await running.wait()
    first = asyncio.create_task(service.cancel_job("build"))
    await stopping.wait()
    if replace:
        service.start_job("build", release.wait())
    else:
        with pytest.raises(asyncio.CancelledError):
            await service.cancel_job("build")
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await first

    if not replace:
        assert queue.get_nowait()[:2] == (None, None)
    assert queue.empty()


@pytest.mark.asyncio
async def test_retry_after_cancellation_keeps_unread_events():
    service = JobQueueService()
    queue, _ = service.create_queue("build")
    running = asyncio.Event()
    event = ("progress", b"working", 1.0)

    async def build():
        queue.put_nowait(event)
        running.set()
        await asyncio.Event().wait()

    service.start_job("build", build())
    await running.wait()
    with pytest.raises(asyncio.CancelledError):
        await service.cancel_job("build")
    await service.cancel_job("build")

    assert queue.get_nowait() == event
    assert queue.get_nowait()[:2] == (None, None)
    assert queue.empty()
