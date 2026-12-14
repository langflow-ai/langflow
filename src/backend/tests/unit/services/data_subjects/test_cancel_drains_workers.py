"""Cancelling an erase must not release its lock while a disk worker still runs."""

from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langflow.services.data_subjects import end_user_legacy_copies
from langflow.services.knowledge_base_storage import application_backup

pytestmark = pytest.mark.no_blockbuster


async def _wait_entered(entered: threading.Event) -> None:
    for _ in range(500):
        if entered.is_set():
            return
        await asyncio.sleep(0.01)
    msg = "worker thread never started"
    raise AssertionError(msg)


async def test_purge_cancel_keeps_shared_lock_until_remove_finishes(monkeypatch, tmp_path):
    entered, release = threading.Event(), threading.Event()
    lock_released = threading.Event()

    @asynccontextmanager
    async def fake_shared_lock(_kb_id):
        try:
            yield
        finally:
            lock_released.set()

    @asynccontextmanager
    async def fake_session_scope():
        class _Session:
            async def get(self, _model, _pk):
                return None

        yield _Session()

    def blocking_remove(_root, _copies, _files):
        entered.set()
        release.wait(timeout=10)

    monkeypatch.setattr(end_user_legacy_copies, "shared_lock", fake_shared_lock)
    monkeypatch.setattr(end_user_legacy_copies, "session_scope", fake_session_scope)
    monkeypatch.setattr(end_user_legacy_copies, "storage_root", lambda: tmp_path)
    monkeypatch.setattr(
        end_user_legacy_copies, "_mentioning", lambda _root, _run, _end_user_id: ([tmp_path / "copy"], [])
    )
    monkeypatch.setattr(end_user_legacy_copies, "_remove", blocking_remove)

    run = SimpleNamespace(kb_id=uuid4(), target_generation=1)
    task = asyncio.create_task(end_user_legacy_copies._purge(run, "alice"))
    await _wait_entered(entered)
    task.cancel()
    await asyncio.sleep(0.1)
    try:
        assert not task.done(), "cancellation propagated while the removal thread was still running"
        assert not lock_released.is_set(), "shared lock released while the removal thread was still running"
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert lock_released.is_set()


async def test_discard_cancel_drains_retained_backups_worker(monkeypatch, tmp_path):
    entered, release = threading.Event(), threading.Event()

    def blocking_retained(_root):
        entered.set()
        release.wait(timeout=10)
        return 0

    monkeypatch.setattr(application_backup, "_backed_up_database", lambda: Path("app.db"))
    monkeypatch.setattr(application_backup, "storage_root", lambda: tmp_path)
    monkeypatch.setattr(application_backup, "retained_backups", blocking_retained)

    task = asyncio.create_task(application_backup.discard_if_finished(inventory_complete=False))
    await _wait_entered(entered)
    task.cancel()
    await asyncio.sleep(0.1)
    try:
        assert not task.done(), "cancellation propagated while the backup scan thread was still running"
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
