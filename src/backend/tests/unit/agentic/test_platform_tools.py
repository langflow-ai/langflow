"""General-chat platform tools: MCP toolkit functions bound to the caller."""

from __future__ import annotations

from langflow.agentic.services.platform_tools import (
    PLATFORM_TOOL_NAMES,
    build_platform_tools,
    current_platform_client,
)


class _FakeClient:
    def __init__(self) -> None:
        self.paths: list[str] = []

    async def get(self, path, **_kwargs):
        self.paths.append(path)
        return [{"id": "agent-1", "display_name": "Ana"}]


def test_no_tools_without_a_bound_caller():
    assert build_platform_tools() == []


async def test_tools_run_as_the_bound_caller():
    client = _FakeClient()
    token = current_platform_client.set(client)
    try:
        tools = build_platform_tools()
    finally:
        current_platform_client.reset(token)

    assert [tool.name for tool in tools] == list(PLATFORM_TOOL_NAMES)
    list_agents = next(tool for tool in tools if tool.name == "list_agents")
    # Invoked after the context var is gone: the tool keeps its own caller.
    result = await list_agents.ainvoke({})
    assert result == [{"id": "agent-1", "display_name": "Ana"}]
    assert client.paths == ["/agents"]


def test_existing_tool_names_are_not_shadowed():
    token = current_platform_client.set(_FakeClient())
    try:
        tools = build_platform_tools(exclude={"list_flows"})
    finally:
        current_platform_client.reset(token)
    assert "list_flows" not in {tool.name for tool in tools}


def test_schedule_tool_schema_reaches_the_model():
    token = current_platform_client.set(_FakeClient())
    try:
        tools = {tool.name: tool for tool in build_platform_tools()}
    finally:
        current_platform_client.reset(token)
    schema = tools["create_schedule"].args_schema.model_json_schema()
    assert {"flow_id", "cron", "input_value", "timezone"} <= set(schema["properties"])
    assert set(schema["required"]) == {"flow_id", "cron"}
