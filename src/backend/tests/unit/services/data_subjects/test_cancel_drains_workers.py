"""Cancellation of erase storage steps must drain active disk workers before releasing their locks."""

from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from langflow.services.data_subjects import end_user_legacy_copies
from langflow.services.database.models.knowledge_base_storage_migration import KnowledgeBaseStorageMigration
from langflow.services.knowledge_base_storage import application_backup

pytestmark = pytest.mark.no_blockbuster


def _track_shared_lock(monkeypatch) -> asyncio.Event:
    real_shared_lock = end_user_legacy_copies.shared_lock
    exited = asyncio.Event()

    @asynccontextmanager
    async def tracked_shared_lock(kb_id):
        try:
            async with real_shared_lock(kb_id):
                yield
        finally:
            exited.set()

    monkeypatch.setattr(end_user_legacy_copies, "shared_lock", tracked_shared_lock)
    return exited


async def test_purge_cancel_keeps_shared_lock_until_remove_finishes(storage_root, monkeypatch):
    lock_exited = _track_shared_lock(monkeypatch)
    started, release = threading.Event(), threading.Event()
    run = KnowledgeBaseStorageMigration(
        kb_id=uuid4(),
        source_generation=0,
        target_generation=1,
        source_identity="owner/kb",
    )

    monkeypatch.setattr(end_user_legacy_copies, "_mentioning", lambda *_args: ([storage_root / "copy"], []))

    def blocked_remove(*_args):
        started.set()
        assert release.wait(5)

    monkeypatch.setattr(end_user_legacy_copies, "_remove", blocked_remove)

    task = asyncio.create_task(end_user_legacy_copies._purge(run, "eu-alice"))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()
        assert not lock_exited.is_set()
    finally:
        release.set()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert lock_exited.is_set()


async def test_purge_cancel_keeps_shared_lock_until_mentioning_finishes(storage_root, monkeypatch):  # noqa: ARG001
    lock_exited = _track_shared_lock(monkeypatch)
    started, release = threading.Event(), threading.Event()
    run = KnowledgeBaseStorageMigration(
        kb_id=uuid4(),
        source_generation=0,
        target_generation=1,
        source_identity="owner/kb",
    )

    def blocked_mentioning(*_args):
        started.set()
        assert release.wait(5)
        return [], []

    monkeypatch.setattr(end_user_legacy_copies, "_mentioning", blocked_mentioning)

    task = asyncio.create_task(end_user_legacy_copies._purge(run, "eu-alice"))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()
        assert not lock_exited.is_set()
    finally:
        release.set()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert lock_exited.is_set()


async def test_discard_cancel_drains_remove_backups_worker(storage_root, monkeypatch):  # noqa: ARG001
    started, release = threading.Event(), threading.Event()

    def blocked_remove_backups(*_args):
        started.set()
        assert release.wait(5)

    monkeypatch.setattr(application_backup, "remove_backups", blocked_remove_backups)

    async def run_under_pass() -> None:
        async with application_backup.upgrade_pass():
            await application_backup.discard_if_finished(inventory_complete=True)

    task = asyncio.create_task(run_under_pass())
    try:
        assert await asyncio.to_thread(started.wait, 2)
        assert application_backup.upgrade_pass().locked()
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()
        assert application_backup.upgrade_pass().locked()
    finally:
        release.set()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert not application_backup.upgrade_pass().locked()


async def test_discard_cancel_drains_retained_backups_worker(storage_root, monkeypatch):  # noqa: ARG001
    started, release = threading.Event(), threading.Event()

    def blocked_retained_backups(*_args):
        started.set()
        assert release.wait(5)
        return 0

    monkeypatch.setattr(application_backup, "retained_backups", blocked_retained_backups)

    async def run_under_pass() -> None:
        async with application_backup.upgrade_pass():
            await application_backup.discard_if_finished(inventory_complete=False)

    task = asyncio.create_task(run_under_pass())
    try:
        assert await asyncio.to_thread(started.wait, 2)
        assert application_backup.upgrade_pass().locked()
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()
        assert application_backup.upgrade_pass().locked()
    finally:
        release.set()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert not application_backup.upgrade_pass().locked()
