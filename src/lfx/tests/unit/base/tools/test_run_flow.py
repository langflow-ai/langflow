import sys
from importlib import import_module
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest
from lfx.graph.graph.base import Graph
from lfx.graph.vertex.base import Vertex


def _load_run_flow_module():
    langflow_flow_module = ModuleType("langflow.helpers.flow")
    langflow_flow_module.get_flow_by_id_or_name = MagicMock()
    langflow_flow_module.get_user_is_superuser = MagicMock()
    langflow_flow_module.scoped_model_provider_policy_for_target_flow = MagicMock()
    with patch.dict(
        sys.modules,
        {
            "langflow": ModuleType("langflow"),
            "langflow.helpers": ModuleType("langflow.helpers"),
            "langflow.helpers.flow": langflow_flow_module,
        },
    ):
        return import_module("lfx.base.tools.run_flow")


def _vertex(vertex_id, component_type, template):
    vertex = MagicMock(spec=Vertex)
    vertex.id = vertex_id
    vertex.data = {"type": component_type, "node": {"template": template}}
    # A real Vertex carries these; the shared helper writes the accepted value to
    # params as well as through update_raw_params.
    vertex.params = {}
    vertex.load_from_db_fields = []
    return vertex


def test_process_tweaks_on_graph_filters_undeclared_and_protected_fields():
    """The Run Flow component now uses the shared graph-level helper.

    The private copy it used to carry applied the protected-field floor but not
    the deployment tweak policy, so `off` and `declared` were silently ignored
    for tweaks routed into a sub-flow. The shared helper enforces both, and
    reports refusals instead of dropping them.
    """
    from lfx.exceptions.tweaks import TweakRefusedError
    from lfx.processing.process import process_tweaks_on_graph

    graph = MagicMock(spec=Graph)
    runnable = _vertex(
        "runnable",
        "PythonFunction",
        {
            "param": {"type": "str"},
            "code": {"type": "code"},
            "function_code": {"type": "str"},
            "malformed": "not-a-field",
        },
    )
    invalid_template = _vertex("invalid-template", "TextInput", [])
    protected_only = _vertex("protected-only", "PythonFunction", {"code": {"type": "code"}})
    graph.vertices = [runnable, invalid_template, protected_only]

    tweaks = {
        "runnable": {
            "param": "safe",
            "code": "blocked",
            "function_code": "blocked",
            "malformed": "ignored",
            "undeclared": "ignored",
        },
        "invalid-template": {"param": "ignored"},
        "protected-only": {"code": "blocked"},
    }

    with pytest.raises(TweakRefusedError) as exc:
        process_tweaks_on_graph(graph, tweaks)

    # The floor refuses the code fields, and the refusal is now reported rather
    # than logged and dropped.
    assert exc.value.refused == ["code", "function_code"]

    # Nothing is applied when anything is refused. The graph here is cached and
    # reused by the Run Flow component, so a half-applied payload would survive
    # into later runs of the same sub-flow.
    runnable.update_raw_params.assert_not_called()
    invalid_template.update_raw_params.assert_not_called()
    protected_only.update_raw_params.assert_not_called()


async def test_cached_child_graph_uses_current_parent_request_variables():
    """Components in the sub-flow resolve variables from their own graph's context."""
    run_flow_module = _load_run_flow_module()

    class _RunFlow(run_flow_module.RunFlowBaseComponent):
        async def get_graph(self, **_kwargs):
            return child

        def _build_flow_tweak_data(self):
            return None

        def _build_inputs(self, _tweaks):
            return None

    child = Graph(flow_id="child")
    component = _RunFlow.__new__(_RunFlow)
    component.flow_name_selected = "child"
    component.flow_id_selected = "child"
    component.session_id = "session"
    component._cached_flow_updated_at = None
    seen = []

    async def _run_flow(**kwargs):
        seen.append(kwargs["graph"].context.get("request_variables"))
        return []

    with patch.object(run_flow_module, "run_flow", _run_flow):
        for parent_context in ({"request_variables": {"REGION": "west"}}, {}):
            component._vertex = MagicMock(graph=Graph(flow_id="parent", context=parent_context))
            await component._run_flow_with_cached_graph(user_id="user")

    # The child graph is cached, so a later run must not see an earlier request's variables.
    assert seen == [{"REGION": "west"}, None]
