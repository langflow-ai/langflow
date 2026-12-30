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
    """Run Flow hands run_flow the current parent's request variables, which decides if the child gets them."""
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
        seen.append(kwargs["request_variables"])
        return []

    with patch.object(run_flow_module, "run_flow", _run_flow):
        for parent_context in ({"request_variables": {"REGION": "west"}}, {}):
            component._vertex = MagicMock(graph=Graph(flow_id="parent", context=parent_context))
            await component._run_flow_with_cached_graph(user_id="user")

    # A later run must not hand over an earlier request's variables.
    assert seen == [{"REGION": "west"}, None]
    # Only run_flow may write them, once it knows who owns the child.
    assert "request_variables" not in child.context


async def test_run_flow_inherits_parent_session_when_node_session_empty():
    """A Run Flow node with no Session ID of its own runs its child in the parent's session (#17455).

    Without the fallback the child runs sessionless and its chat-history
    lookup queries every chat. An explicit Session ID on the node still wins.
    """
    run_flow_module = _load_run_flow_module()

    class _RunFlow(run_flow_module.RunFlowBaseComponent):
        async def get_graph(self, **_kwargs):
            return child

        def _build_flow_tweak_data(self):
            return None

        def _build_inputs(self, _tweaks):
            return None

    child = Graph(flow_id="child")
    parent = Graph(flow_id="parent")
    parent.session_id = "espresso-repair"
    component = _RunFlow.__new__(_RunFlow)
    component.flow_name_selected = "child"
    component.flow_id_selected = "child"
    component._cached_flow_updated_at = None
    component._vertex = MagicMock(graph=parent)
    seen = []

    async def _run_flow(**kwargs):
        seen.append(kwargs["session_id"])
        return []

    with patch.object(run_flow_module, "run_flow", _run_flow):
        component.session_id = ""
        await component._run_flow_with_cached_graph(user_id="user")
        component.session_id = "explicit-session"
        await component._run_flow_with_cached_graph(user_id="user")
        parent.session_id = ""
        component.session_id = ""
        await component._run_flow_with_cached_graph(user_id="user")

    assert seen == ["espresso-repair", "explicit-session", ""]


async def test_standalone_run_flow_forwards_session_id_to_arun():
    """The session must reach Graph.arun, which stamps it onto session_id vertices (#17455).

    Setting only graph.session_id left that stamp empty, so a nested Run Flow
    node passed an empty session to its own child.
    """
    from lfx.helpers.flow import run_flow

    child = MagicMock(spec=Graph)
    child.context = {}
    child.vertices = []
    seen = []

    async def _arun(*_args, **kwargs):
        seen.append(kwargs.get("session_id"))
        return []

    child.arun = _arun
    await run_flow(graph=child, user_id="user", output_type="any", session_id="espresso-repair")

    assert seen == ["espresso-repair"]
    assert child.session_id == "espresso-repair"


async def test_nested_run_flow_calls_inherit_parent_session():
    """Two nested Run Flow levels keep the session passed to the parent Graph.arun (#17455)."""
    from uuid import uuid4

    from lfx.components.input_output import ChatInput, ChatOutput
    from lfx.custom.custom_component.component import Component
    from lfx.helpers.flow import run_flow as lfx_run_flow
    from lfx.inputs.inputs import MessageTextInput
    from lfx.schema.message import Message
    from lfx.template.field.base import Output

    run_flow_module = _load_run_flow_module()
    user_id = str(uuid4())
    seen = {}

    class EchoSession(Component):
        display_name = "EchoSession"
        inputs = [
            MessageTextInput(name="input_value", display_name="Input"),
            MessageTextInput(name="session_id", display_name="Session ID", advanced=True),
        ]
        outputs = [Output(display_name="Output", name="message", method="echo")]

        def echo(self) -> Message:
            # graph.session_id is what the Agent chat-history lookup keys on.
            seen["graph_session"] = self.graph.session_id
            seen["input_session"] = self.session_id
            return Message(text=self.graph.session_id)

    def make_run_flow(child_graph, comp_id):
        class _RunFlow(run_flow_module.RunFlowBaseComponent):
            display_name = "RunFlowStub"
            inputs = run_flow_module.RunFlowBaseComponent._base_inputs
            outputs = [Output(display_name="Output", name="message", method="run_child")]

            async def get_graph(self, **_kwargs):
                return child_graph

            async def run_child(self) -> Message:
                outputs = await self._get_cached_run_outputs(user_id=user_id, output_type="any")
                texts = [
                    getattr(value, "text", str(value))
                    for output in outputs
                    for result in (output.outputs or [])
                    if result is not None
                    for value in (result.results or {}).values()
                ]
                return Message(text=";".join(texts))

        component = _RunFlow(_id=comp_id, _user_id=user_id)
        component.set(flow_name_selected="child", flow_id_selected=str(child_graph.flow_id))
        return component

    def wrap(component, method):
        flow_id = str(uuid4())
        chat_in = ChatInput(_id=f"in-{flow_id[:4]}", input_value="hi")
        chat_in.set(should_store_message=False)
        chat_out = ChatOutput(_id=f"out-{flow_id[:4]}")
        chat_out.set(input_value=getattr(component, method), should_store_message=False)
        graph = Graph(flow_id=flow_id, user_id=user_id)
        graph.add_component(chat_in)
        graph.add_component(component)
        graph.add_component(chat_out)
        graph.prepare()
        return graph

    grandchild = wrap(EchoSession(_id="echo"), "echo")
    middle = wrap(make_run_flow(grandchild, "inner_run"), "run_child")
    parent = wrap(make_run_flow(middle, "outer_run"), "run_child")

    # The component's run_flow resolves to the langflow helper when langflow
    # is installed, which needs a saved flow row; the lfx helper shares the
    # session handling under test.
    with patch.object(run_flow_module, "run_flow", lfx_run_flow):
        await parent.arun(
            [{"input_value": "hi"}],
            outputs=[vertex.id for vertex in parent.vertices if vertex.is_output],
            session_id="espresso-repair",
        )

    assert seen == {"graph_session": "espresso-repair", "input_session": "espresso-repair"}


async def test_standalone_run_flow_does_not_forward_request_variables():
    """Without a flow store lfx cannot tell who owns the child, so it keeps the variables out."""
    from lfx.helpers.flow import run_flow

    child = MagicMock(spec=Graph)
    child.context = {}
    child.vertices = []
    seen = []

    async def _arun(*_args, **_kwargs):
        seen.append(dict(child.context))
        return []

    child.arun = _arun
    await run_flow(graph=child, user_id="user", output_type="any", request_variables={"REGION": "west"})

    assert seen == [{}]
