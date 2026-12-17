"""A ``kind: "created"`` catalog row builds a project's created tool from the definition the host fills in."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, patch

import pytest
from langchain_core.messages import AIMessage
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.components.models_and_agents.agent_helpers.tool_catalog import build_catalog_tools
from lfx.graph.graph.base import Graph
from lfx.services.auth.base import BaseAuthService

from tests.unit.components.models_and_agents.agent_helpers.test_tool_catalog import ECHO_CODE, _ToolCapableFakeChat

# User-authored code: not in the registry, so only a created tool (never a wave A row) can run it.
POST_CODE = """
from lfx.custom import Component
from lfx.io import MessageTextInput, Output, StrInput
from lfx.schema.message import Message


class PostMessage(Component):
    display_name = "Post"
    name = "PostMessage"

    inputs = [
        StrInput(name="channel", display_name="Channel", required=True),
        MessageTextInput(name="message", display_name="Message", tool_mode=True),
        StrInput(name="token", display_name="Token"),
    ]
    outputs = [Output(name="post_out", display_name="Post", method="post")]

    def post(self) -> Message:
        return Message(text=f"{self.channel}|{self.message}|{self.token}")
"""


def _definition(**overrides) -> dict:
    definition = {
        "name": "post_to_support",
        "description": "Post a message to support.",
        "code": POST_CODE,
        "template": {"channel": {"value": "#support"}, "token": {"value": "CREATED_TOOL_TOKEN", "load_from_db": True}},
        "fields": {"channel": "fixed", "message": "model", "token": "fixed"},
        "digest": "digest-1",
    }
    return {**definition, **overrides}


def _row(**overrides) -> dict:
    row = {
        "kind": "created",
        "tool_id": "tool-1",
        "id": "row-c",
        "label": "post_to_support",
        "status": True,
        "actions": [{"name": "stale", "tags": ["post"], "status": True, "approval_actions": []}],
    }
    return {**row, **overrides}


class FakeHost:
    """The host's side of the contract: a stored definition and the per-call recheck."""

    def __init__(self, definition: dict | None) -> None:
        self.definition = definition
        self.lookups: list[dict] = []
        self.checks: list[dict] = []

    async def get_created_tool(self, **kwargs):
        self.lookups.append(kwargs)
        return self.definition

    async def validate_tool_call(self, **kwargs):
        self.checks.append(kwargs)

    async def validate_execution_user(self, *_args, **_kwargs):
        return None

    def run_sync_validation(self, validate):
        BaseAuthService.run_sync_validation(cast("Any", self), validate)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("CREATED_TOOL_TOKEN", "resolved-token")


def _agent(*, public: bool = False) -> AgentComponent:
    graph = Graph(flow_id="flow-1", user_id="user-1")
    if public:
        graph.source_flow_id = "flow-1"
    agent = AgentComponent(_id="Agent-1")
    agent._vertex = cast("Any", SimpleNamespace(graph=graph, id="Agent-1", display_name="Agent"))
    return agent


async def _build(host: FakeHost, rows: list[dict], *, public: bool = False):
    with patch("lfx.services.deps.get_auth_service", return_value=host):
        return await build_catalog_tools(_agent(public=public), rows)


async def test_created_row_builds_from_the_definition_with_only_model_fields_in_the_schema():
    host = FakeHost(_definition())

    tools = await _build(host, [_row()])

    assert [tool.name for tool in tools] == ["post_to_support"]
    assert tools[0].description == "Post a message to support."
    assert set(tools[0].args_schema.model_json_schema()["properties"]) == {"message"}
    assert host.lookups[0]["tool_id"] == "tool-1"
    assert host.lookups[0]["flow_id"] == "flow-1"


async def test_created_tool_applies_fixed_values_and_resolved_variables():
    tools = await _build(FakeHost(_definition()), [_row()])

    with patch("lfx.services.deps.get_auth_service", return_value=FakeHost(_definition())):
        result = await tools[0].ainvoke({"message": "hi"})

    assert result == "#support|hi|resolved-token"


@pytest.mark.parametrize("args", [{"message": "hi", "channel": "#general"}, {"channel": "#general"}])
async def test_model_argument_for_a_fixed_field_is_refused_not_dropped(args):
    host = FakeHost(_definition())
    tools = await _build(host, [_row()])

    with patch("lfx.services.deps.get_auth_service", return_value=host):
        result = await tools[0].ainvoke(args)

    assert result == "channel is fixed for this tool and can't be set."


async def test_fixed_field_is_refused_when_the_tool_has_no_model_fields():
    host = FakeHost(_definition(fields={"channel": "fixed", "message": "fixed"}))
    tools = await _build(host, [_row()])

    assert tools[0].args_schema.model_json_schema().get("properties", {}) == {}
    with patch("lfx.services.deps.get_auth_service", return_value=host):
        result = await tools[0].ainvoke({"message": "x"})

    assert result == "message is fixed for this tool and can't be set."


async def test_per_call_check_gets_the_run_snapshot_digest():
    host = FakeHost(_definition())
    tools = await _build(host, [_row()])

    with patch("lfx.services.deps.get_auth_service", return_value=host):
        await tools[0].ainvoke({"message": "hi"})

    assert host.checks[0]["catalog_row_id"] == "row-c"
    assert host.checks[0]["created_tool_digest"] == "digest-1"
    assert host.checks[0]["tool_name"] == "post_to_support"
    assert host.checks[0]["tool_tag"] == "post"


async def test_missing_definition_fails_the_run_naming_the_tool():
    with pytest.raises(ValueError, match=r"Tool \"post_to_support\" isn't available in this project\. Remove it"):
        await _build(FakeHost(None), [_row()])


async def test_public_run_skips_created_rows_and_never_asks_the_host():
    host = FakeHost(_definition())

    assert await _build(host, [_row()], public=True) == []
    assert host.lookups == []


async def test_switched_off_created_row_is_not_looked_up():
    host = FakeHost(None)

    assert await _build(host, [_row(status=False)]) == []
    assert host.lookups == []


@pytest.mark.parametrize("row", [_row(tool_id=None), _row(kind="other")])
async def test_malformed_created_rows_are_refused(row):
    with pytest.raises(ValueError, match="malformed"):
        await _build(FakeHost(_definition()), [row])


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"message": "hello"}, "#support|hello|resolved-token"),
        ({"message": "hello", "channel": "#general"}, "channel is fixed for this tool and can't be set."),
    ],
)
async def test_agent_runs_a_custom_code_created_tool_a_fake_model_calls(args, expected):
    from langchain.agents import create_agent

    host = FakeHost(_definition())
    agent = _agent()
    call = {"name": "post_to_support", "args": args, "id": "call-1", "type": "tool_call"}
    llm = _ToolCapableFakeChat(responses=[AIMessage(content="", tool_calls=[call]), AIMessage(content="done")])
    agent.set_attributes(
        {"model": llm, "tools": [], "tool_catalog": [_row()], "add_current_date_tool": False, "input_value": "go"}
    )
    agent.add_calculator_tool = False
    with (
        patch("lfx.services.deps.get_auth_service", return_value=host),
        patch.object(AgentComponent, "_get_llm", return_value=llm),
        patch.object(AgentComponent, "get_memory_data", new=AsyncMock(return_value=[])),
    ):
        _, _, tools = await agent.get_agent_requirements()
        state = await create_agent(model=llm, tools=tools).ainvoke({"messages": [("user", "go")]})

    assert [tool.name for tool in tools] == ["post_to_support"]
    assert state["messages"][2].content == expected


async def test_wave_a_row_without_kind_still_builds_from_the_registry(monkeypatch):
    from lfx.interface.components import component_cache

    monkeypatch.setattr(component_cache, "type_to_code", {"EchoTool": ECHO_CODE})
    monkeypatch.setenv("CATALOG_TEST_KEY", "k")
    monkeypatch.setenv("CATALOG_DEFAULT_VAR", "d")
    row = {
        "id": "row-1",
        "component_type": "EchoTool",
        "status": True,
        "settings": {"api_key": "CATALOG_TEST_KEY"},
        "settings_load_from_db": ["api_key"],
        "actions": [{"name": "alpha", "tags": ["alpha"], "status": True}],
    }
    host = FakeHost(None)

    tools = await _build(host, [row, {**row, "id": "row-2", "kind": "component"}])

    assert [tool.name for tool in tools] == ["alpha", "alpha"]
    assert host.lookups == []


# Two outputs, so each tool is named <action_name>_<output tool>.
REPORT_CODE = """
from lfx.custom import Component
from lfx.io import MessageTextInput, Output
from lfx.schema.message import Message


class Reports(Component):
    display_name = "Reports"
    name = "Reports"

    inputs = [MessageTextInput(name="query", display_name="Query", tool_mode=True)]
    outputs = [
        Output(name="daily_out", display_name="Daily", method="fetch_daily_report"),
        Output(name="weekly_out", display_name="Weekly", method="fetch_weekly_report"),
    ]

    def fetch_daily_report(self) -> Message:
        return Message(text="daily")

    def fetch_weekly_report(self) -> Message:
        return Message(text="weekly")
"""


async def test_multi_output_names_stay_within_the_provider_limit_and_unique():
    long_name = "a" * 64
    definition = _definition(code=REPORT_CODE, template={}, fields={"query": "model"}, name=long_name)
    actions = [{"tags": [tag], "status": True} for tag in ("fetch_daily_report", "fetch_weekly_report")]

    tools = await _build(FakeHost(definition), [_row(actions=actions)])

    names = [tool.name for tool in tools]
    assert len(names) == 2
    assert len(set(names)) == 2
    assert all(len(name) <= 64 for name in names)
    assert names[0].endswith("_fetch_daily_report")
    assert names[1].endswith("_fetch_weekly_report")


def test_output_names_that_truncate_alike_get_an_ordinal():
    from lfx.components.models_and_agents.agent_helpers.tool_catalog import _output_tool_name

    taken: set[str] = set()
    first = _output_tool_name("tool", "x" * 70 + "_one", taken)
    second = _output_tool_name("tool", "x" * 70 + "_two", taken)

    assert first != second
    assert len(first) <= 64
    assert len(second) <= 64
