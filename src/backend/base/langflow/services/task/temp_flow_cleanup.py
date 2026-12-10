from __future__ import annotations

import asyncio
import contextlib
import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, ClassVar

from lfx.log.logger import logger
from lfx.utils.file_path_security import flow_storage_scope
from sqlmodel import col, delete, select

from langflow.services.database.models.message.model import MessageTable
from langflow.services.database.models.transactions.model import TransactionTable
from langflow.services.database.models.user.model import User
from langflow.services.database.models.vertex_builds.model import VertexBuildTable
from langflow.services.deps import get_settings_service, get_storage_service, session_scope

if TYPE_CHECKING:
    from uuid import UUID

    from langflow.services.storage.service import StorageService

# The public upload route names a visitor's file "<UTC time>_<32 hex>_<name>" (_store_flow_upload in
# api/v1/files.py). An owner's upload has no hex part, so the sweep never matches it.
VISITOR_UPLOAD_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})_[0-9a-f]{32}_.")
UPLOAD_TIME_FORMAT = "%Y-%m-%d_%H-%M-%S"


async def cleanup_orphaned_records() -> None:
    """Clean up all records that reference non-existent flows."""
    from langflow.services.database.models.flow.model import Flow

    async with session_scope() as session:
        # Create a subquery of existing flow IDs
        flow_ids_subquery = select(Flow.id)

        # Tables that have flow_id foreign keys
        tables: list[type[VertexBuildTable | MessageTable | TransactionTable]] = [
            MessageTable,
            VertexBuildTable,
            TransactionTable,
        ]

        for table in tables:
            try:
                # Get distinct orphaned flow IDs from the table
                orphaned_flow_ids = (
                    await session.exec(
                        select(col(table.flow_id).distinct()).where(col(table.flow_id).not_in(flow_ids_subquery))
                    )
                ).all()

                if orphaned_flow_ids:
                    logger.debug(f"Found {len(orphaned_flow_ids)} orphaned flow IDs in {table.__name__}")

                    # Delete all orphaned records in a single query
                    await session.exec(delete(table).where(col(table.flow_id).in_(orphaned_flow_ids)))

                    # Clean up any associated storage files
                    storage_service: StorageService = get_storage_service()
                    for flow_id in orphaned_flow_ids:
                        namespaces = [flow_storage_scope(flow_id)]
                        if await session.get(User, flow_id) is None:
                            namespaces.append(str(flow_id))
                        for namespace in namespaces:
                            try:
                                files = await storage_service.list_files(namespace)
                                for file in files:
                                    try:
                                        await storage_service.delete_file(namespace, file)
                                    except Exception as exc:  # noqa: BLE001
                                        logger.error(f"Failed to delete file {file} for flow {flow_id}: {exc!s}")
                                # Delete the flow directory after all files are deleted
                                flow_dir = storage_service.data_dir / namespace
                                if await flow_dir.exists():
                                    await flow_dir.rmdir()
                            except Exception as exc:  # noqa: BLE001
                                logger.error(f"Failed to list files for flow {flow_id}: {exc!s}")

                    logger.debug(f"Successfully deleted orphaned records from {table.__name__}")

            except Exception as exc:  # noqa: BLE001
                logger.error(f"Error cleaning up orphaned records in {table.__name__}: {exc!s}")


def _visitor_upload_time(file_name: str) -> datetime | None:
    match = VISITOR_UPLOAD_NAME.match(file_name)
    if match is None:
        return None
    try:
        return datetime.strptime(match.group(1), UPLOAD_TIME_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


async def _remove_expired_visitor_uploads(storage_service: StorageService, flow_id: UUID, cutoff: datetime) -> None:
    folder = flow_storage_scope(flow_id)
    for file_name in await storage_service.list_files(folder):
        uploaded_at = _visitor_upload_time(file_name)
        if uploaded_at is not None and uploaded_at < cutoff:
            await storage_service.delete_file(folder, file_name)


async def cleanup_expired_visitor_uploads(*, now: datetime | None = None) -> None:
    """Delete shareable-playground visitor uploads older than ``public_flow_expiration``.

    Anyone with a public flow's link can upload, and nothing else frees that space while the flow
    exists. Every flow is swept, not only the public ones, so a flow made private still loses its
    visitors' files.
    """
    from langflow.services.database.models.flow.model import Flow

    expiration = timedelta(seconds=get_settings_service().settings.public_flow_expiration)
    cutoff = (now or datetime.now(timezone.utc)) - expiration
    async with session_scope() as session:
        flow_ids = (await session.exec(select(Flow.id))).all()
    storage_service = get_storage_service()
    for flow_id in flow_ids:
        try:
            await _remove_expired_visitor_uploads(storage_service, flow_id, cutoff)
        except Exception as exc:  # noqa: BLE001
            await logger.aerror(f"Failed to remove expired visitor uploads for flow {flow_id}: {exc!s}")


class CleanupWorker:
    label: ClassVar[str] = "database cleanup worker"

    def __init__(self) -> None:
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task | None = None

    async def start(self):
        """Start the cleanup worker."""
        if self._task is not None:
            await logger.awarning("Cleanup worker is already running")
            return

        self._task = asyncio.create_task(self._run())
        await logger.adebug(f"Started {self.label}")

    async def stop(self):
        """Stop the cleanup worker gracefully."""
        if self._task is None:
            await logger.awarning("Cleanup worker is not running")
            return

        await logger.adebug(f"Stopping {self.label}...")
        self._stop_event.set()
        await self._task
        self._task = None
        await logger.adebug(f"{self.label.capitalize()} stopped")

    async def _run(self):
        """Run the cleanup worker until stopped."""
        settings = get_settings_service().settings
        while not self._stop_event.is_set():
            try:
                await self._sweep()
            except Exception as exc:  # noqa: BLE001
                await logger.aerror(f"Error in cleanup worker: {exc!s}")

            try:
                # Create a task for the timeout
                sleep_task = asyncio.create_task(asyncio.sleep(settings.public_flow_cleanup_interval))
                # Create a task for the stop event
                stop_task = asyncio.create_task(self._stop_event.wait())

                # Wait for either the timeout or the stop event
                done, pending = await asyncio.wait([sleep_task, stop_task], return_when=asyncio.FIRST_COMPLETED)

                # Cancel any pending tasks
                for task in pending:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task

                # If the stop event completed, break the loop
                if stop_task in done:
                    break

            except Exception as exc:  # noqa: BLE001
                logger.error(f"Error in cleanup worker sleep: {exc!s}")
                # Sleep a minimum amount in case of errors
                await asyncio.sleep(60)

    async def _sweep(self) -> None:
        await cleanup_orphaned_records()


class VisitorUploadCleanupWorker(CleanupWorker):
    """Sweeps expired shareable-playground visitor uploads on the public flow cleanup interval."""

    label: ClassVar[str] = "visitor upload cleanup worker"

    async def _sweep(self) -> None:
        await cleanup_expired_visitor_uploads()


# Create a global instance of the worker
cleanup_worker = CleanupWorker()
visitor_upload_cleanup_worker = VisitorUploadCleanupWorker()
