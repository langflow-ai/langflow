from __future__ import annotations

import asyncio
import datetime
from datetime import timezone
from uuid import uuid4

import pytest
from langflow.services.database.models.flow import Flow as FlowTable
from langflow.services.database.models.message.model import MessageTable
from langflow.services.deps import get_settings_service, get_storage_service, session_scope
from langflow.services.task.temp_flow_cleanup import (
    CleanupWorker,
    VisitorUploadCleanupWorker,
    cleanup_orphaned_records,
    visitor_upload_cleanup_worker,
)
from lfx.utils.file_path_security import flow_storage_scope


@pytest.mark.usefixtures("client")
async def test_cleanup_orphaned_records_no_orphans():
    """Test cleanup when there are no orphaned records."""
    storage_service = get_storage_service()
    flow_id = uuid4()

    async with session_scope() as session:
        # Create a flow and associated message
        flow = FlowTable(
            id=flow_id,
            name="Test Flow",
            data="null",
            updated_at=datetime.datetime.now(timezone.utc),
        )
        message = MessageTable(
            id=uuid4(),
            flow_id=flow_id,
            sender="test_user",
            sender_name="Test User",
            timestamp=datetime.datetime.now(timezone.utc),
            session_id=str(uuid4()),
        )
        session.add(flow)
        session.add(message)
        await session.commit()

    # Write a file for the flow
    await storage_service.save_file(str(flow_id), "test.json", b"test data")

    # Run cleanup
    async with session_scope() as session:
        await cleanup_orphaned_records()

    # Verify message still exists
    async with session_scope() as session:
        message = await session.get(MessageTable, message.id)
        assert message is not None


@pytest.mark.usefixtures("client")
async def test_cleanup_orphaned_records_with_orphans():
    """Test cleanup when there are orphaned records."""
    orphaned_flow_id = uuid4()

    async with session_scope() as session:
        # Create orphaned records without an associated flow
        message = MessageTable(
            id=uuid4(),
            flow_id=orphaned_flow_id,
            sender="test_user",
            sender_name="Test User",
            timestamp=datetime.datetime.now(timezone.utc),
            session_id=str(uuid4()),
        )
        session.add(message)
        await session.commit()

    storage_service = get_storage_service()
    await storage_service.save_file(f"flow-{orphaned_flow_id}", "test.json", b"test data")

    # Run cleanup
    async with session_scope() as session:
        await cleanup_orphaned_records()

    # Verify orphaned message was deleted
    async with session_scope() as session:
        message = await session.get(MessageTable, message.id)
        assert message is None
    assert await storage_service.list_files(f"flow-{orphaned_flow_id}") == []


@pytest.mark.usefixtures("client")
@pytest.mark.parametrize("collides_with_user", [False, True])
async def test_cleanup_removes_only_noncolliding_raw_flow_namespaces(active_user, collides_with_user):
    orphaned_flow_id = active_user.id if collides_with_user else uuid4()
    async with session_scope() as session:
        session.add(
            MessageTable(
                id=uuid4(),
                flow_id=orphaned_flow_id,
                sender="test_user",
                sender_name="Test User",
                timestamp=datetime.datetime.now(timezone.utc),
                session_id=str(uuid4()),
            )
        )
        await session.commit()
    storage_service = get_storage_service()
    await storage_service.save_file(str(orphaned_flow_id), "legacy.json", b"legacy")
    await storage_service.save_file(f"flow-{orphaned_flow_id}", "typed.json", b"typed")

    await cleanup_orphaned_records()

    assert await storage_service.list_files(f"flow-{orphaned_flow_id}") == []
    assert (await storage_service.list_files(str(orphaned_flow_id)) == ["legacy.json"]) is collides_with_user


@pytest.mark.asyncio
async def test_cleanup_worker_start_stop():
    """Test CleanupWorker start and stop functionality."""
    worker = CleanupWorker()
    await worker.start()
    assert worker._task is not None
    assert not worker._stop_event.is_set()
    await worker.stop()
    assert worker._task is None
    assert worker._stop_event.is_set()


@pytest.mark.asyncio
async def test_cleanup_worker_run_with_exception(mocker):
    """Test CleanupWorker handles exceptions gracefully."""
    # Mock the logger to capture log calls
    mock_logger = mocker.patch("langflow.services.task.temp_flow_cleanup.logger")
    mock_logger.adebug = mocker.AsyncMock()
    mock_logger.awarning = mocker.AsyncMock()

    settings = get_settings_service().settings
    settings.public_flow_cleanup_interval = 601  # Minimum valid interval
    worker = CleanupWorker()

    # Start and immediately stop the worker
    await worker.start()
    await worker.stop()

    # Verify the worker was started and stopped properly
    assert worker._task is None
    assert worker._stop_event.is_set()

    # Verify the expected log messages were called
    mock_logger.adebug.assert_any_call("Started database cleanup worker")
    mock_logger.adebug.assert_any_call("Stopping database cleanup worker...")
    mock_logger.adebug.assert_any_call("Database cleanup worker stopped")


@pytest.mark.usefixtures("client")
async def test_the_visitor_upload_worker_removes_an_expired_visitor_upload_only():
    flow_id = uuid4()
    async with session_scope() as session:
        session.add(
            FlowTable(id=flow_id, name="Shared Flow", data="null", updated_at=datetime.datetime.now(timezone.utc))
        )
        await session.commit()
    folder = flow_storage_scope(flow_id)
    expired_visitor = f"2020-01-01_00-00-00_{uuid4().hex}_notes.txt"
    old_owner = "2020-01-01_00-00-00_notes.txt"
    storage_service = get_storage_service()
    await storage_service.save_file(folder, expired_visitor, b"visitor notes")
    await storage_service.save_file(folder, old_owner, b"owner notes")

    worker = VisitorUploadCleanupWorker()
    await worker.start()
    try:
        for _ in range(50):
            if expired_visitor not in await storage_service.list_files(folder):
                break
            await asyncio.sleep(0.1)
    finally:
        await worker.stop()

    assert set(await storage_service.list_files(folder)) == {old_owner}


@pytest.mark.usefixtures("client")
async def test_the_server_starts_the_visitor_upload_worker():
    assert visitor_upload_cleanup_worker._task is not None
