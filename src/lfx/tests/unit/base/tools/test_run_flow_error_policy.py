"""Run Flow hands its child graph the error policy of the run that executes it."""

import sys
from contextlib import asynccontextmanager
from importlib import import_module
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from lfx.graph.graph.base import Graph
from lfx.schema.data import Data
from lfx.services.cache.utils import CacheMiss

CHILD_ID = "6f1c2d4e-0000-4000-8000-000000000001"
UPDATED_AT = "2026-01-01T00:00:00Z"


class _DictCache:
    def __init__(self):
        self.entries = {}

    def get(self, key):
        return self.entries.get(key, CacheMiss())

    def set(self, key, value):
        self.entries[key] = value

    def delete(self, key):
        self.entries.pop(key, None)


@pytest.fixture
def run_flow_module(monkeypatch):
    stub = ModuleType("langflow.helpers.flow")
    stub.get_flow_by_id_or_name = MagicMock()
    stub.get_user_is_superuser = MagicMock()
    stub.scoped_model_provider_policy_for_target_flow = MagicMock()
    # The module stays importable for the whole test: a component reads its own source file on init.
    with patch.dict(
        sys.modules,
        {
            "langflow": ModuleType("langflow"),
            "langflow.helpers": ModuleType("langflow.helpers"),
            "langflow.helpers.flow": stub,
        },
    ):
        module = import_module("lfx.base.tools.run_flow")
        monkeypatch.setattr(module, "custom_component_admin_only_enabled", lambda: False)
        yield module


async def _run_children(module, policies):
    """Run the same child once per parent policy and return the child graphs and how often the flow was loaded."""
    loads = []

    @asynccontextmanager
    async def target_flow(**_kwargs):
        def to_data():
            loads.append(1)
            return Data(data={"data": {"nodes": [], "edges": []}, "updated_at": UPDATED_AT})

        yield SimpleNamespace(to_data=to_data)

    children = []

    async def run_flow(*, graph, **_kwargs):
        children.append(graph)
        return []

    component = module.RunFlowBaseComponent()
    component._user_id = "user-1"
    component._shared_component_cache = _DictCache()
    component.cache_flow = True
    component.flow_name_selected = "child"
    component.flow_id_selected = CHILD_ID
    component.session_id = "session"
    component._cached_flow_updated_at = UPDATED_AT
    with (
        patch.object(module, "scoped_model_provider_policy_for_target_flow", target_flow),
        patch.object(module, "run_flow", run_flow),
    ):
        for policy in policies:
            parent = Graph(flow_id="parent")
            parent.expose_error_details = policy
            component._vertex = SimpleNamespace(graph=parent)
            await component._run_flow_with_cached_graph(user_id="user-1")
    return children, len(loads)


@pytest.mark.parametrize("policy", [True, False, None])
async def test_fresh_and_cached_child_graphs_take_the_parent_error_policy(run_flow_module, policy):
    children, loads = await _run_children(run_flow_module, [policy, policy])

    # The first run builds the child and caches it; the second rebuilds it from the cache.
    assert loads == 1
    assert [child.expose_error_details for child in children] == [policy, policy]


async def test_cached_child_graph_never_keeps_an_earlier_callers_policy(run_flow_module):
    children, loads = await _run_children(run_flow_module, [True, False, None])

    assert loads == 1
    assert [child.expose_error_details for child in children] == [True, False, None]
    assert len({id(child) for child in children}) == len(children)
