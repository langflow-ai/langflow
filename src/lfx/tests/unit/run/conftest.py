"""Fixtures for the pause tests."""

from __future__ import annotations

import pytest
from lfx.graph.checkpoint.store import set_default_checkpoint_store
from lfx.services.deps import get_settings_service
from lfx.services.durable.sqlite_checkpoints import SqliteCheckpointStore


@pytest.fixture
def store(tmp_path):
    """A durable store for graph checkpoints and, as the default store, for Agent approval state."""
    store = SqliteCheckpointStore(tmp_path / "checkpoints.sqlite")
    set_default_checkpoint_store(store)
    yield store
    set_default_checkpoint_store(None)


@pytest.fixture
def _allow_test_components(monkeypatch):
    # The stand-in Run Flow builds its child from test-defined components.
    monkeypatch.setattr(get_settings_service().settings, "custom_component_admin_only", False)
