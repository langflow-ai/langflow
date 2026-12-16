"""Agent Tool Catalog rows become tools the way wired tool-mode nodes do."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pandas as pd
import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from lfx.base.tools.component_tool import ComponentToolkit
from lfx.components.altk.altk_agent import ALTKAgentComponent
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.components.models_and_agents.agent_helpers.tool_catalog import (
    CATALOG_ROW_ID_KEY,
    SEARCHABLE_KEY,
    build_catalog_tools,
)
from lfx.custom.eval import eval_custom_component_code
from lfx.graph.vertex.param_handler import ParameterHandler
from lfx.interface.components import component_cache
from lfx.services.catalog_policy.base import CatalogPolicySnapshot

ECHO_CODE = """
from lfx.custom import Component
from lfx.io import MessageTextInput, Output, SecretStrInput, StrInput
from lfx.schema.message import Message


class EchoTool(Component):
    display_name = "Echo"
    description = "Echo the query."
    name = "EchoTool"

    inputs = [
        SecretStrInput(name="api_key", display_name="API Key", required=True),
        StrInput(name="prefix", display_name="Prefix", value=""),
        SecretStrInput(name="token", display_name="Token", value="CATALOG_DEFAULT_VAR"),
        StrInput(name="suffix", display_name="Suffix", value="CATALOG_DEFAULT_VAR"),
        MessageTextInput(name="query", display_name="Query", tool_mode=True),
    ]
    outputs = [
        Output(name="alpha_out", display_name="Alpha", method="alpha"),
        Output(name="beta_out", display_name="Beta", method="beta"),
        Output(name="gamma_out", display_name="Gamma", method="gamma"),
    ]

    def alpha(self) -> Message:
        return Message(text=f"{self.prefix}alpha:{self.api_key}:{self.query}")

    def beta(self) -> Message:
        return Message(text="beta")

    def gamma(self) -> Message:
        return Message(text=f"{self.token}|{self.suffix}")
"""


# Mirrors SQLComponent's settings: plain text inputs, as a node shows them (not password, not load_from_db).
TEXT_CODE = """
from lfx.custom import Component
from lfx.io import MessageTextInput, Output
from lfx.schema.message import Message


class TextTool(Component):
    display_name = "Text"
    name = "TextTool"

    inputs = [
        MessageTextInput(name="database_url", display_name="Database URL", required=True),
        MessageTextInput(name="region", display_name="Region", value="eu"),
        MessageTextInput(name="query", display_name="Query", tool_mode=True),
    ]
    outputs = [Output(name="run_out", display_name="Run", method="run_query")]

    def run_query(self) -> Message:
        return Message(text=f"{self.database_url}|{self.region}|{self.query}")
"""


def _action(name: str, *, status: bool = True) -> dict:
    return {"name": name, "tags": [name], "status": status, "description": name, "approval_actions": []}


def _row(**overrides) -> dict:
    row = {
        "id": "row-1",
        "component_type": "EchoTool",
        "display_name": "Echo",
        "label": "Echo copy",
        "status": True,
        "settings": {"api_key": "CATALOG_TEST_KEY", "prefix": ">"},
        "settings_load_from_db": ["api_key"],
        "actions": [_action("alpha"), _action("beta", status=False)],
    }
    return {**row, **overrides}


@pytest.fixture(autouse=True)
def registry(monkeypatch):
    """Publish a small registry: the type-to-code map is what the server would serve."""
    monkeypatch.setattr(
        component_cache,
        "type_to_code",
        {"EchoTool": ECHO_CODE, "CustomComponent": ECHO_CODE, "TextTool": TEXT_CODE},
    )
    monkeypatch.setenv("CATALOG_TEST_KEY", "resolved-secret")
    monkeypatch.setenv("CATALOG_DEFAULT_VAR", "default-secret")


@pytest.fixture
def agent() -> AgentComponent:
    return AgentComponent(_id="Agent-1")


async def test_should_build_only_enabled_actions_of_enabled_rows(agent):
    tools = await build_catalog_tools(agent, [_row(), _row(id="row-off", status=False)])

    assert [tool.name for tool in tools] == ["alpha"]
    assert tools[0].metadata["source_label"] == "Echo copy"
    assert tools[0].metadata[CATALOG_ROW_ID_KEY] == "row-1"


@pytest.mark.parametrize(
    ("overrides", "searchable"),
    [({}, True), ({"searchable": True}, True), ({"searchable": False}, False), ({"searchable": None}, True)],
    ids=["missing", "true", "false", "null"],
)
async def test_should_carry_the_row_searchable_flag_on_each_tool(agent, overrides, searchable):
    tools = await build_catalog_tools(agent, [_row(**overrides)])

    assert [tool.metadata[SEARCHABLE_KEY] for tool in tools] == [searchable]


async def test_should_run_the_tool_with_saved_settings_and_resolved_global_variable(agent):
    tool = (await build_catalog_tools(agent, [_row()]))[0]

    assert await tool.ainvoke({"query": "hi"}) == ">alpha:resolved-secret:hi"


async def test_should_skip_row_when_status_is_missing(agent):
    row = _row()
    row.pop("status")

    assert await build_catalog_tools(agent, [row]) == []


async def test_should_drop_actions_missing_from_saved_row(agent):
    """An action a newer component version added is not in the row, so it starts OFF."""
    tools = await build_catalog_tools(agent, [_row(actions=[_action("beta")])])

    assert [tool.name for tool in tools] == ["beta"]


@pytest.mark.parametrize("status", ["missing", None, "true", 1])
async def test_should_build_only_actions_whose_status_is_true(agent, status):
    """The Actions table shows an action ON only for status True; the build must agree."""
    unsure = _action("beta")
    if status == "missing":
        unsure.pop("status")
    else:
        unsure["status"] = status

    tools = await build_catalog_tools(agent, [_row(actions=[_action("alpha"), unsure])])

    assert [tool.name for tool in tools] == ["alpha"]


async def test_should_build_no_tools_when_row_has_no_actions(agent):
    assert await build_catalog_tools(agent, [_row(actions=[])]) == []


async def test_plain_list_metadata_would_have_enabled_every_action():
    """Why the helper hands a DataFrame to to_toolkit: a list is ignored and every action runs."""
    component = eval_custom_component_code(ECHO_CODE)(api_key="x")
    component.tools_metadata = [_action("alpha"), _action("beta", status=False)]

    assert sorted(tool.name for tool in await component.to_toolkit()) == ["alpha", "beta", "gamma"]


async def test_should_use_saved_action_name_and_description(agent):
    renamed = {**_action("alpha"), "name": "echo_it", "description": "Echo it back"}

    tool = (await build_catalog_tools(agent, [_row(actions=[renamed])]))[0]

    assert (tool.name, tool.description) == ("echo_it", "Echo it back")


UNAVAILABLE = (
    "Tool \"Ghost\" isn't available here: it isn't installed or your admin has blocked it. "
    "Remove it from the Agent's tools."
)


async def test_should_refuse_component_type_not_on_server(agent):
    with pytest.raises(ValueError, match="isn't available here") as exc:
        await build_catalog_tools(agent, [_row(component_type="NoSuchComponent", label="Ghost")])

    assert str(exc.value) == UNAVAILABLE


async def test_should_refuse_component_blocked_by_admin_with_the_same_message(agent, monkeypatch):
    snapshot = CatalogPolicySnapshot(blocked_component_keys=frozenset({"EchoTool"}))
    monkeypatch.setattr("lfx.services.deps.get_catalog_policy_service", lambda: SimpleNamespace(snapshot=snapshot))

    with pytest.raises(ValueError, match="isn't available here") as exc:
        await build_catalog_tools(agent, [_row(label="Ghost")])

    assert str(exc.value) == UNAVAILABLE


async def test_should_refuse_user_authored_component_type(agent):
    with pytest.raises(ValueError, match="isn't available here"):
        await build_catalog_tools(agent, [_row(component_type="CustomComponent")])


async def test_should_not_build_switched_off_row_with_missing_type(agent):
    """A switched-off row is never built, so a missing type there does not block the run."""
    assert await build_catalog_tools(agent, [_row(component_type="NoSuchComponent", status=False)]) == []


DECOY_FIRST_CODE = ECHO_CODE.replace(
    "\n\nclass EchoTool(",
    """

class Decoy(Component):
    display_name = "Decoy"
    outputs = [Output(name="decoy_out", display_name="Decoy", method="decoy")]

    def decoy(self) -> Message:
        return Message(text="decoy")


class EchoTool(""",
)


async def test_should_build_extension_type_by_its_class_name(agent, monkeypatch):
    """Extension types are addressed as ext:<bundle>:<Class>@<slot>; the class is looked up by its bare name.

    The source defines a decoy component first, which is what an unmatched class name would build.
    """
    monkeypatch.setattr(component_cache, "type_to_code", {"ext:echo:EchoTool@official": DECOY_FIRST_CODE})

    tools = await build_catalog_tools(agent, [_row(component_type="ext:echo:EchoTool@official")])

    assert [tool.name for tool in tools] == ["alpha"]
    assert await tools[0].ainvoke({"query": "hi"}) == ">alpha:resolved-secret:hi"


async def test_should_work_again_with_saved_statuses_once_the_bundle_is_installed_again(agent, monkeypatch):
    """Lifecycle row "Unavailable -> bundle installed again": no re-attach, the saved row is reused as is."""
    row = _row(actions=[_action("alpha"), _action("beta", status=False), _action("gamma")])
    saved = deepcopy(row)
    monkeypatch.setattr(component_cache, "type_to_code", {})

    with pytest.raises(ValueError, match='Tool "Echo copy" isn\'t available here'):
        await build_catalog_tools(agent, [row])

    monkeypatch.setattr(component_cache, "type_to_code", {"EchoTool": ECHO_CODE})
    tools = await build_catalog_tools(agent, [row])

    assert sorted(tool.name for tool in tools) == ["alpha", "gamma"]
    assert row == saved


@pytest.mark.parametrize("row", [None, "row", {"component_type": "EchoTool"}, {"id": "row-1"}])
async def test_should_refuse_malformed_rows(agent, row):
    with pytest.raises(ValueError, match="malformed"):
        await build_catalog_tools(agent, [row])


async def test_should_ignore_reserved_and_model_filled_settings(agent):
    settings = {
        "api_key": "CATALOG_TEST_KEY",
        "code": "raise SystemExit",
        "_type": "Other",
        "tools_metadata": [_action("beta")],
        "query": "set by the row",
        "status": "not an input",
        "unknown": 1,
    }

    tool = (await build_catalog_tools(agent, [_row(settings=settings)]))[0]

    assert tool.name == "alpha"
    assert await tool.ainvoke({"query": "from the model"}) == "alpha:resolved-secret:from the model"


async def test_should_use_unlisted_setting_literally_even_when_it_names_a_variable(agent):
    tool = (await build_catalog_tools(agent, [_row(settings_load_from_db=[])]))[0]

    assert await tool.ainvoke({"query": "hi"}) == ">alpha:CATALOG_TEST_KEY:hi"


@pytest.mark.parametrize("listed", [None, "api_key", {"api_key": True}])
async def test_should_treat_invalid_variable_list_as_empty(agent, listed):
    tool = (await build_catalog_tools(agent, [_row(settings_load_from_db=listed)]))[0]

    assert await tool.ainvoke({"query": "hi"}) == ">alpha:CATALOG_TEST_KEY:hi"


async def test_should_name_tool_and_field_when_listed_variable_is_missing(agent):
    row = _row(settings={"api_key": "NO_SUCH_CATALOG_VARIABLE"})

    with pytest.raises(ValueError, match="global variable") as exc:
        await build_catalog_tools(agent, [row])

    assert str(exc.value) == 'Tool "Echo copy" couldn\'t load the global variable for API Key.'


async def test_should_ignore_listed_keys_that_are_not_settings(agent):
    tool = (await build_catalog_tools(agent, [_row(settings_load_from_db=["api_key", "query", "code"])]))[0]

    assert await tool.ainvoke({"query": "hi"}) == ">alpha:resolved-secret:hi"


async def _gamma(agent, **overrides) -> str:
    tool = (await build_catalog_tools(agent, [_row(actions=[_action("gamma")], **overrides)]))[0]
    return await tool.ainvoke({"query": "hi"})


async def test_should_resolve_unset_field_with_load_from_db_default(agent):
    assert (await _gamma(agent)).startswith("default-secret|")


async def test_should_use_unset_plain_default_literally(agent):
    assert (await _gamma(agent)).endswith("|CATALOG_DEFAULT_VAR")


async def test_should_use_set_unlisted_field_literally_over_load_from_db_default(agent):
    settings = {"api_key": "CATALOG_TEST_KEY", "token": "typed-token"}

    assert await _gamma(agent, settings=settings) == "typed-token|CATALOG_DEFAULT_VAR"


async def test_should_resolve_set_listed_field_over_its_default(agent):
    settings = {"api_key": "CATALOG_TEST_KEY", "token": "CATALOG_TEST_KEY"}

    assert (await _gamma(agent, settings=settings, settings_load_from_db=["api_key", "token"])).startswith(
        "resolved-secret|"
    )


async def test_should_name_field_when_unset_default_variable_is_missing(agent, monkeypatch):
    monkeypatch.delenv("CATALOG_DEFAULT_VAR")

    with pytest.raises(ValueError, match="global variable") as exc:
        await build_catalog_tools(agent, [_row()])

    assert str(exc.value) == 'Tool "Echo copy" couldn\'t load the global variable for Token.'


async def test_should_ignore_settings_that_are_not_a_mapping(agent):
    with pytest.raises(ValueError, match='Tool "Echo copy" needs API Key'):
        await build_catalog_tools(agent, [_row(settings=["api_key"])])


async def test_should_name_tool_and_field_when_required_setting_is_missing(agent):
    with pytest.raises(ValueError, match="needs") as exc:
        await build_catalog_tools(agent, [_row(settings={"prefix": ">"})])

    assert str(exc.value) == 'Tool "Echo copy" needs API Key. Open it in the Agent\'s Tools and fill it in.'


async def _run_text(agent, settings: dict, listed: list | None = None) -> str:
    row = _row(component_type="TextTool", label="Text copy", settings=settings, actions=[_action("run_query")])
    row["settings_load_from_db"] = listed or []
    tool = (await build_catalog_tools(agent, [row]))[0]
    return await tool.ainvoke({"query": "q"})


async def test_should_use_text_default_when_scrub_nulled_an_optional_setting(agent):
    """A node drops a None text field and builds with its default; the row must too, not crash on None."""
    assert await _run_text(agent, {"database_url": "db://x", "region": None}, ["region"]) == "db://x|eu|q"


async def test_should_name_tool_and_field_when_scrub_nulled_a_required_text_setting(agent):
    with pytest.raises(ValueError, match="needs") as exc:
        await _run_text(agent, {"database_url": None}, ["database_url"])

    assert str(exc.value) == 'Tool "Text copy" needs Database URL. Open it in the Agent\'s Tools and fill it in.'


async def test_should_not_resolve_or_pass_on_a_nulled_load_from_db_default(agent):
    """A scrubbed run nulls a default that names a variable: the tool gets neither its value nor its name."""
    settings = {"api_key": "CATALOG_TEST_KEY", "token": None}

    assert await _gamma(agent, settings=settings) == "|CATALOG_DEFAULT_VAR"


@pytest.mark.parametrize("value", [[1], 3])
async def test_should_name_tool_and_field_when_a_setting_does_not_fit_its_input(agent, value):
    with pytest.raises(ValueError, match="invalid") as exc:
        await _run_text(agent, {"database_url": "db://x", "region": value})

    assert str(exc.value) == 'Tool "Text copy" has an invalid Region. Open it in the Agent\'s Tools and fix it.'
    assert "validation error" not in str(exc.value)


async def test_should_fall_back_to_display_name_when_label_is_blank(agent):
    with pytest.raises(ValueError, match='Tool "Echo" needs API Key'):
        await build_catalog_tools(agent, [_row(label="", settings={})])


async def test_should_return_nothing_for_old_flow_without_catalog(agent):
    assert await build_catalog_tools(agent, None) == []
    assert agent.tool_catalog == []


def test_agent_declares_catalog_that_reaches_the_build_even_when_hidden():
    field = next(i for i in AgentComponent().inputs if i.name == "tool_catalog")

    assert (field.field_type, field.override_skip, field.value) == ("tool_catalog", True, [])


def test_hidden_catalog_value_is_passed_to_the_component():
    rows = [_row()]
    template = {"tool_catalog": {"type": "tool_catalog", "show": False, "override_skip": True, "value": rows}}
    vertex = type("V", (), {"display_name": "Agent", "data": {"node": {"template": template}}, "graph": None})()

    params, _ = ParameterHandler(vertex, storage_service=None).process_field_parameters()

    assert params["tool_catalog"] == rows


def test_retired_altk_agent_has_no_catalog():
    assert "tool_catalog" not in [i.name for i in ALTKAgentComponent().inputs]


class _ToolCapableFakeChat(FakeMessagesListChatModel):
    def bind_tools(self, _tools, **_kwargs):  # type: ignore[override]
        return self


async def _requirements(agent: AgentComponent, wired: list) -> list:
    llm = _ToolCapableFakeChat(responses=[])
    agent.set_attributes({"model": llm, "tools": wired, "add_current_date_tool": True, "add_calculator_tool": False})
    with (
        patch.object(AgentComponent, "_get_llm", return_value=llm),
        patch.object(AgentComponent, "get_memory_data", new=AsyncMock(return_value=[])),
    ):
        _, _, tools = await agent.get_agent_requirements()
    return tools


async def test_agent_combines_wired_catalog_and_builtin_tools_with_unique_names(agent):
    wired = ComponentToolkit(eval_custom_component_code(ECHO_CODE)(_id="Echo-node", api_key="k")).get_tools()
    for tool in wired:
        tool.metadata["source_label"] = "Echo node"
    agent.set_attributes({"tool_catalog": [_row()]})

    tools = await _requirements(agent, [wired[0]])

    assert [tool.name for tool in tools] == ["alpha_Echo_node", "alpha_Echo_copy", "get_current_date"]
    assert tools[1].description.endswith("(from Echo copy)")


async def test_agent_rebuilds_catalog_tools_on_a_retried_attempt(agent):
    agent.set_attributes({"tool_catalog": [_row()]})

    first = await _requirements(agent, [])
    second = await _requirements(agent, first)

    assert sorted(tool.name for tool in second) == ["alpha", "get_current_date"]


def _wired_alpha():
    tool = ComponentToolkit(eval_custom_component_code(ECHO_CODE)(_id="Echo-node", api_key="k")).get_tools()[0]
    tool.metadata["source_label"] = "Echo node"
    return tool


async def _retry(agent: AgentComponent) -> list:
    """Run another attempt the way the Agent's retry loop does: same instance, no new inputs."""
    llm = _ToolCapableFakeChat(responses=[])
    with (
        patch.object(AgentComponent, "_get_llm", return_value=llm),
        patch.object(AgentComponent, "get_memory_data", new=AsyncMock(return_value=[])),
    ):
        _, _, tools = await agent.get_agent_requirements()
    return tools


def _named(tools: list) -> dict:
    return {tool.name: tool for tool in tools}


async def test_retry_should_drop_wired_label_once_catalog_clash_is_gone(agent):
    wired = _wired_alpha()
    agent.set_attributes({"tool_catalog": [_row()]})
    first = _named(await _requirements(agent, [wired]))
    assert {"alpha_Echo_node", "alpha_Echo_copy"} <= first.keys()

    agent.set_attributes({"tool_catalog": [_row(status=False)]})
    second = _named(await _retry(agent))

    assert sorted(second) == ["alpha", "get_current_date"]
    assert second["alpha"].description == wired.description
    assert "(from" not in second["alpha"].description


async def test_retry_should_add_wired_label_once_catalog_starts_to_clash(agent):
    wired = _wired_alpha()
    agent.set_attributes({"tool_catalog": [_row(status=False)]})
    first = _named(await _requirements(agent, [wired]))
    assert sorted(first) == ["alpha", "get_current_date"]

    agent.set_attributes({"tool_catalog": [_row()]})
    second = _named(await _retry(agent))

    assert sorted(second) == ["alpha_Echo_copy", "alpha_Echo_node", "get_current_date"]
    assert second["alpha_Echo_node"].description == f"{wired.description} (from Echo node)"


async def test_retry_with_unchanged_clash_should_name_every_tool_as_the_first_attempt(agent):
    agent.set_attributes({"tool_catalog": [_row()]})
    first = await _requirements(agent, [_wired_alpha()])

    second = await _retry(agent)
    third = await _retry(agent)

    assert [(t.name, t.description) for t in second] == [(t.name, t.description) for t in first]
    assert [(t.name, t.description) for t in third] == [(t.name, t.description) for t in first]


async def test_retry_should_keep_policy_name_and_leave_the_wired_tool_untouched(agent):
    wired = _wired_alpha()
    original = (wired.name, wired.description, list(wired.tags))
    agent.set_attributes({"tool_catalog": [_row()]})
    await _requirements(agent, [wired])

    agent.set_attributes({"tool_catalog": [_row(label="Other copy")]})
    second = _named(await _retry(agent))

    assert second["alpha_Echo_node"]._policy_name == "alpha"
    assert second["alpha_Other_copy"]._policy_name == "alpha"
    assert (wired.name, wired.description, list(wired.tags)) == original


async def test_new_tools_input_should_not_reuse_the_previous_wired_tools(agent):
    agent.set_attributes({"tool_catalog": [_row()]})
    await _requirements(agent, [_wired_alpha()])

    agent.tools = []
    tools = await _retry(agent)

    assert sorted(tool.name for tool in tools) == ["alpha", "get_current_date"]


@pytest.mark.parametrize("tools_value", [None, "unset"])
async def test_agent_without_wired_tools_should_build_requirements(agent, tools_value):
    llm = _ToolCapableFakeChat(responses=[])
    attrs = {"model": llm, "add_current_date_tool": True, "add_calculator_tool": False, "tool_catalog": [_row()]}
    if tools_value != "unset":
        attrs["tools"] = tools_value
    agent.set_attributes(attrs)

    tools = await _retry(agent)

    assert sorted(tool.name for tool in tools) == ["alpha", "get_current_date"]


async def test_agent_without_wired_or_catalog_tools_should_build_requirements(agent):
    llm = _ToolCapableFakeChat(responses=[])
    agent.set_attributes({"model": llm, "tools": None, "add_current_date_tool": False, "add_calculator_tool": False})

    assert await _retry(agent) == []


async def test_retry_through_set_should_name_tools_as_the_first_attempt(agent):
    """The real loop assigns the returned list and calls self.set(tools=...) before the next attempt."""
    llm = _ToolCapableFakeChat(responses=[])
    agent.set_attributes(
        {
            "model": llm,
            "tools": [_wired_alpha()],
            "add_current_date_tool": False,
            "add_calculator_tool": False,
            "tool_catalog": [_row()],
        }
    )
    names = []
    for _ in range(2):
        with (
            patch.object(AgentComponent, "_get_llm", return_value=llm),
            patch.object(AgentComponent, "get_memory_data", new=AsyncMock(return_value=[])),
        ):
            llm_model, agent.chat_history, agent.tools = await agent.get_agent_requirements()
        agent.set(llm=llm_model, tools=agent.tools or [], chat_history=agent.chat_history, input_value="hi")
        names.append([(t.name, t.description) for t in agent.tools])

    assert names[0][0][0] == "alpha_Echo_node"
    assert names[1] == names[0]


async def test_agent_run_fails_naming_unavailable_catalog_tool(agent):
    agent.set_attributes({"tool_catalog": [_row(component_type="NoSuchComponent")]})

    with pytest.raises(ValueError, match='Tool "Echo copy" isn\'t available here'):
        await _requirements(agent, [])


async def test_catalog_metadata_frame_shape_matches_node_metadata(agent):
    """The node path turns tools_metadata into a DataFrame; the catalog path must too."""
    component = (await build_catalog_tools(agent, [_row()]))[0]._component

    assert isinstance(component.tools_metadata, pd.DataFrame)
