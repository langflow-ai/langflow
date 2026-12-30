"""Run Flow hands the parent run's request variables to its child flow (#16891).

The run endpoints check request variables against the flow the request named, and only
that flow's saved data (``_reject_shared_secret_variable_overrides``). A child that Run
Flow loads was never checked, so it may read them only when the run's caller owns it.
These tests save a child flow whose Text Input reads a variable by name, and run it
through the real Run Flow component and the real nested ``run_flow`` helper.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from langflow.api.v1.endpoints import _reject_shared_secret_variable_overrides
from langflow.helpers import flow as flow_helpers
from langflow.services.database.models.flow.model import Flow
from langflow.services.deps import get_settings_service, session_scope
from lfx.base.tools import run_flow as run_flow_module
from lfx.base.tools.run_flow import RunFlowBaseComponent
from lfx.components.flow_controls.run_flow import RunFlowComponent
from lfx.components.input_output import TextInputComponent, TextOutputComponent
from lfx.graph.graph.base import Graph
from lfx.services.authorization import PUBLIC_ANONYMOUS_ACTOR_ID

if TYPE_CHECKING:
    from lfx.graph.vertex.base import Vertex

CACHED_AT = "2026-12-01T00:00:00Z"


def _echo_variable(suffix: str, variable_name: str, *, hidden: bool = False) -> dict:
    """A Text Input -> Text Output pair whose input value is the global variable ``variable_name``.

    ``hidden`` marks the input as a password field, which the read scrubber treats as the
    owner's hidden credential, the way it treats an API key field.
    """
    text_in = TextInputComponent(_id=f"TextInput-{suffix}")
    text_out = TextOutputComponent(_id=f"TextOutput-{suffix}")
    text_out.set(input_value=text_in.text_response)
    data = cast("dict", Graph(start=text_in, end=text_out).dump(name="child")["data"])
    for node in data["nodes"]:
        node_data = node["data"]["node"]
        # get_new_fields skips a node without a field_order, and tool mode would expose nothing.
        node_data["field_order"] = [
            name for name in node_data["template"] if not name.startswith("_") and name != "code"
        ]
        if node["id"] == text_in.get_id():
            node_data["template"]["input_value"].update(value=variable_name, load_from_db=True, password=hidden)
    return data


def _child_flow_data(variable_name: str, *, credential_variable: str | None = None) -> dict:
    data = _echo_variable("child", variable_name)
    if credential_variable is not None:
        credential = _echo_variable("credential", credential_variable, hidden=True)
        data["nodes"] += credential["nodes"]
        data["edges"] += credential["edges"]
    return data


@pytest.fixture
async def save_child(client):  # noqa: ARG001
    """Save child flows straight to the database so no save-time rewrite touches the reference."""
    saved: list = []

    async def _save(owner_id, variable_name: str, *, credential_variable: str | None = None) -> Flow:
        data = _child_flow_data(variable_name, credential_variable=credential_variable)
        async with session_scope() as session:
            flow = Flow(name=f"le-3620-child-{uuid4()}", data=data, user_id=owner_id)
            session.add(flow)
            await session.flush()
            await session.refresh(flow)
            saved.append(flow.id)
            return flow

    yield _save

    async with session_scope() as session:
        for flow_id in saved:
            if flow := await session.get(Flow, flow_id):
                await session.delete(flow)


@pytest.fixture(autouse=True)
def unforwarded_values(monkeypatch):
    """What the child reads for a name no request variable supplies (the env-var fallback)."""
    monkeypatch.setenv("REGION", "east")
    monkeypatch.setenv("OWNER_KEY", "owner-default")
    monkeypatch.setenv("x-api-key", "server-default")


@pytest.fixture
def child_runs(monkeypatch):
    """Record every child graph Run Flow executes; ``seed_context`` is context the child loads with."""
    real_get_graph = RunFlowBaseComponent.get_graph
    real_run_flow = run_flow_module.run_flow
    runs = SimpleNamespace(graphs=[], seed_context=None)

    async def _get_graph(self, *args, **kwargs):
        graph = await real_get_graph(self, *args, **kwargs)
        if graph is not None and runs.seed_context is not None:
            graph.context.update(deepcopy(runs.seed_context))
        return graph

    async def _run_flow(**kwargs):
        runs.graphs.append(kwargs["graph"])
        return await real_run_flow(**kwargs)

    # Patched on the class, so the copy that runs a tool call is covered too.
    monkeypatch.setattr(RunFlowBaseComponent, "get_graph", _get_graph)
    monkeypatch.setattr(run_flow_module, "run_flow", _run_flow)
    return runs


def _run_flow_component(child: Flow, *, caller_id, request_variables: dict | None) -> RunFlowComponent:
    """A Run Flow node inside a parent run made by ``caller_id`` with ``request_variables``."""
    context = {"request_variables": request_variables} if request_variables is not None else None
    parent = Graph(flow_id=str(uuid4()), user_id=str(caller_id), context=context)
    component = RunFlowComponent()
    component.set(flow_name_selected=child.name, flow_id_selected=str(child.id), session_id="le-3620")
    component._vertex = cast("Vertex", SimpleNamespace(graph=parent))
    return component


async def _run(component: RunFlowComponent) -> list[str]:
    run_outputs = await component._run_flow_with_cached_graph(user_id=component.user_id, output_type="any")
    return [
        getattr(value, "text", str(value))
        for run_output in run_outputs
        for result in run_output.outputs
        if result is not None
        for value in (result.results or {}).values()
    ]


def _cache_hit(component: RunFlowComponent, child: Flow, monkeypatch) -> MagicMock:
    """Serve the child from the shared component cache, the way a second run with Cache Flow on does."""
    # The admin-only component policy (on by default) keeps a regular user's graphs out of the cache.
    monkeypatch.setattr(run_flow_module, "custom_component_admin_only_enabled", lambda: False)
    cache = MagicMock()
    cache.get.return_value = {
        "graph_dump": {"data": deepcopy(child.data)},
        "flow_id": str(child.id),
        "user_id": str(child.user_id),
        "updated_at": CACHED_AT,
    }
    component.set(cache_flow=True)
    component._shared_component_cache = cache
    component._cached_flow_updated_at = CACHED_AT
    return cache


@pytest.mark.parametrize("path", ["fresh", "cached"])
async def test_owner_run_passes_request_variables_to_child(save_child, child_runs, active_user, path, monkeypatch):
    """The ticket: the owner's parent run sends REGION=west and the child must see it."""
    child = await save_child(active_user.id, "REGION")
    component = _run_flow_component(child, caller_id=active_user.id, request_variables={"REGION": "west"})
    cache = _cache_hit(component, child, monkeypatch) if path == "cached" else None

    assert await _run(component) == ["west"]
    assert child_runs.graphs[0].context["request_variables"] == {"REGION": "west"}
    if cache is not None:
        # The child must come from the owner's own cache entry, not another user's.
        cache.get.assert_called_once_with(f"run_flow:{active_user.id}:{child.id}")
        cache.set.assert_not_called()


async def test_tool_mode_run_passes_request_variables_to_child(save_child, child_runs, active_user):
    """An agent calling the child as a tool runs a copy of the component, which must forward too."""
    child = await save_child(active_user.id, "REGION")
    parent = Graph(flow_id=str(uuid4()), user_id=str(active_user.id), context={"request_variables": {"REGION": "west"}})
    vertex = SimpleNamespace(
        id="RunFlow-le3620",
        graph=parent,
        outputs=[{"name": "component_as_tool", "method": "to_toolkit", "types": ["Tool"], "selected": "Tool"}],
        data={"node": {"template": {"flow_name_selected": {"selected_metadata": {"id": str(child.id)}}}}},
        outgoing_edges=[],
        edges_source_names={"component_as_tool"},
    )
    component = RunFlowComponent(_vertex=vertex, _id="RunFlow-le3620", _user_id=str(active_user.id))
    component.set_attributes({"flow_name_selected": child.name, "flow_id_selected": str(child.id)})
    component._pre_run_setup()

    tools = await component.to_toolkit()
    await tools[0].coroutine(flow_tweak_data={"TextInput-child~input_value": "REGION"})

    assert [graph.context.get("request_variables") for graph in child_runs.graphs] == [{"REGION": "west"}]


async def test_non_owner_cannot_redirect_child_that_holds_hidden_credential(
    save_child, child_runs, active_user, user_two
):
    """A non-owner's variables stay out of a shared child the run endpoints never checked.

    The child sends the owner's hidden credential next to a value the caller could
    redirect. The run endpoints refuse exactly this override for the child, so Run Flow
    must not hand it over from a parent the caller was allowed to override.
    """
    from tests.unit.services.authorization._policy_double import install_policy_authz

    child = await save_child(active_user.id, "REGION", credential_variable="OWNER_KEY")
    redirect = {"REGION": "caller-chosen"}
    with pytest.raises(HTTPException) as refused:
        _reject_shared_secret_variable_overrides(child, user_two, redirect)
    assert refused.value.status_code == 400

    component = _run_flow_component(child, caller_id=user_two.id, request_variables=redirect)
    with install_policy_authz(get_settings_service()) as policy:
        # A plugin share lets the second user run the owner's child.
        policy.enforce = AsyncMock(return_value=True)
        texts = await _run(component)

    assert sorted(texts) == ["east", "owner-default"]
    assert "request_variables" not in child_runs.graphs[0].context


async def test_anonymous_caller_variables_never_reach_a_child(client, monkeypatch):  # noqa: ARG001
    """A public run cannot load a child today; if it ever could, its variables would still stay behind."""
    seen = []

    class _Child:
        flow_id = str(uuid4())
        flow_name = "child"
        vertices: list = []

        def __init__(self):
            self.context = {}

        async def arun(self, *_args, **_kwargs):
            seen.append(dict(self.context))
            return []

    @asynccontextmanager
    async def _owned_by_someone(**_kwargs):
        yield SimpleNamespace(id=_Child.flow_id, user_id=uuid4())

    monkeypatch.setattr(flow_helpers, "scoped_model_provider_policy_for_target_flow", _owned_by_someone)
    await flow_helpers.run_flow(
        graph=cast("Graph", _Child()),
        user_id=str(PUBLIC_ANONYMOUS_ACTOR_ID),
        output_type="any",
        request_variables={"OWNER_KEY": "caller-chosen"},
    )

    assert seen == [{}]


async def test_run_flow_forwards_session_id_to_child_arun(monkeypatch):
    """The session must reach the child Graph.arun, not just graph.session_id (#17455).

    Graph._run stamps the arun session onto every vertex with a session_id
    input; without the forward that stamp is "", so a nested Run Flow node
    passes an empty session on and the grandchild's chat-history lookup
    queries every chat.
    """
    seen = []

    class _Child:
        flow_id = str(uuid4())
        flow_name = "child"
        vertices: list = []
        session_id = ""

        def __init__(self):
            self.context = {}

        async def arun(self, *_args, **kwargs):
            seen.append(kwargs.get("session_id"))
            return []

    child = _Child()

    @asynccontextmanager
    async def _owned_by_caller(**_kwargs):
        yield SimpleNamespace(id=child.flow_id, user_id=uuid4())

    monkeypatch.setattr(flow_helpers, "scoped_model_provider_policy_for_target_flow", _owned_by_caller)
    monkeypatch.setattr(
        flow_helpers,
        "get_settings_service",
        lambda: SimpleNamespace(settings=SimpleNamespace(fallback_to_env_var=False)),
    )
    await flow_helpers.run_flow(
        graph=cast("Graph", child),
        user_id=str(uuid4()),
        output_type="any",
        session_id="espresso-repair",
    )

    assert seen == ["espresso-repair"]
    assert child.session_id == "espresso-repair"


async def test_auth_header_variables_stay_out_of_child(save_child, child_runs, active_user):
    """The caller's own transport credentials are not request variables a child can read."""
    child = await save_child(active_user.id, "x-api-key")
    component = _run_flow_component(
        child,
        caller_id=active_user.id,
        request_variables={"REGION": "west", "x-api-key": "caller-key", "authorization": "Bearer caller"},
    )

    assert await _run(component) == ["server-default"]
    assert child_runs.graphs[0].context["request_variables"] == {"REGION": "west"}


async def test_child_keeps_its_own_context(save_child, child_runs, active_user):
    """Forwarding adds the parent's variables to the child's context instead of replacing it."""
    child = await save_child(active_user.id, "REGION")
    child_runs.seed_context = {"tenant": "child", "request_variables": {"CHILD_ONLY": "kept"}}
    component = _run_flow_component(child, caller_id=active_user.id, request_variables={"REGION": "west"})

    assert await _run(component) == ["west"]
    context = child_runs.graphs[0].context
    assert context["tenant"] == "child"
    assert context["request_variables"] == {"CHILD_ONLY": "kept", "REGION": "west"}
