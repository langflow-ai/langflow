"""Agent Tool Catalog settings resolve global variables from the database, as a wired node's fields do."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from langflow.services.deps import get_variable_service
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.components.models_and_agents.agent_helpers.tool_catalog import build_catalog_tools
from lfx.graph.graph.base import Graph
from lfx.interface.components import component_cache
from lfx.services.deps import session_scope

KEYED_TOOL_CODE = """
from lfx.custom import Component
from lfx.io import MessageTextInput, Output, SecretStrInput
from lfx.schema.message import Message


class KeyedTool(Component):
    display_name = "Keyed"
    name = "KeyedTool"
    inputs = [
        SecretStrInput(name="api_key", display_name="API Key", required=True, value="CATALOG_KEYED_DEFAULT"),
        MessageTextInput(name="query", display_name="Query", tool_mode=True),
    ]
    outputs = [Output(name="reveal_out", display_name="Reveal", method="reveal")]

    def reveal(self) -> Message:
        return Message(text=f"{self.api_key}:{self.query}")
"""


def _row(variable_name: str) -> dict:
    action = {"name": "reveal", "tags": ["reveal"], "status": True, "approval_actions": []}
    return {
        "id": "row-1",
        "component_type": "KeyedTool",
        "label": "Keyed copy",
        "status": True,
        "settings": {"api_key": variable_name},
        "settings_load_from_db": ["api_key"],
        "actions": [action],
    }


@pytest.fixture
def keyed_registry(monkeypatch):
    monkeypatch.setattr(component_cache, "type_to_code", {"KeyedTool": KEYED_TOOL_CODE})


@pytest.mark.usefixtures("client", "keyed_registry")
async def test_should_resolve_listed_setting_from_the_users_database_variable(active_user, monkeypatch):
    variable_name = f"CATALOG_DB_KEY_{uuid4().hex[:8].upper()}"
    # Same name in the environment: the database value must win, so the env path cannot satisfy the test.
    monkeypatch.setenv(variable_name, "env-value")
    async with session_scope() as session:
        await get_variable_service().create_variable(
            user_id=active_user.id, name=variable_name, value="db-value", session=session
        )
    agent = AgentComponent(_id="Agent-1", _user_id=str(active_user.id))

    tool = (await build_catalog_tools(agent, [_row(variable_name)]))[0]

    assert await tool.ainvoke({"query": "hi"}) == "db-value:hi"


@pytest.mark.usefixtures("client", "keyed_registry")
async def test_should_name_tool_and_field_when_database_variable_is_missing(active_user, monkeypatch):
    variable_name = f"CATALOG_DB_MISSING_{uuid4().hex[:8].upper()}"
    monkeypatch.delenv(variable_name, raising=False)
    agent = AgentComponent(_id="Agent-1", _user_id=str(active_user.id))

    with pytest.raises(ValueError, match="global variable") as exc:
        await build_catalog_tools(agent, [_row(variable_name)])

    assert str(exc.value) == 'Tool "Keyed copy" couldn\'t load the global variable for API Key.'


@pytest.mark.usefixtures("client", "keyed_registry")
async def test_should_prefer_the_runs_request_variable_over_the_database_as_a_node_does(active_user):
    variable_name = f"CATALOG_REQ_KEY_{uuid4().hex[:8].upper()}"
    async with session_scope() as session:
        await get_variable_service().create_variable(
            user_id=active_user.id, name=variable_name, value="db-value", session=session
        )
    agent = AgentComponent(_id="Agent-1", _user_id=str(active_user.id))
    # The Agent's node carries the run's context, as the graph gives a node with X-LANGFLOW-GLOBAL-VAR-* headers.
    agent._vertex = SimpleNamespace(
        graph=Graph(user_id=str(active_user.id), context={"request_variables": {variable_name: "req"}})
    )

    tool = (await build_catalog_tools(agent, [_row(variable_name)]))[0]

    assert await tool.ainvoke({"query": "hi"}) == "req:hi"


@pytest.mark.usefixtures("client", "keyed_registry")
async def test_should_not_take_request_variable_for_a_setting_the_row_does_not_list(active_user):
    agent = AgentComponent(_id="Agent-1", _user_id=str(active_user.id))
    agent._vertex = SimpleNamespace(
        graph=Graph(user_id=str(active_user.id), context={"request_variables": {"LITERAL": "req"}})
    )
    row = {**_row("LITERAL"), "settings_load_from_db": []}

    tool = (await build_catalog_tools(agent, [row]))[0]

    assert await tool.ainvoke({"query": "hi"}) == "LITERAL:hi"
