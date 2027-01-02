"""Contract for every tool, checked through a real MCP session in memory.

Client rules this guards: tool names fit Claude Code's 64-character limit after its
``mcp__<server>__`` prefix and use only ``[A-Za-z0-9_-]``; every input schema is a JSON
object; a bad id comes back as an actionable tool error, not a protocol failure; and a
tool marked idempotent can be retried by the client without creating anything twice.
"""

from __future__ import annotations

import re
from contextlib import asynccontextmanager

import pytest
from lfx.mcp.server import client_scope, mcp
from mcp.shared.memory import create_connected_server_and_client_session

from tests.unit.mcp.fake_langflow import FakeLangflow

_NAME = re.compile(r"^[A-Za-z0-9_-]{1,54}$")
_NOT_A_UUID = "not-a-uuid"


@pytest.fixture(autouse=True)
def _no_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DO_NOT_TRACK", "true")


@asynccontextmanager
async def connected(fake: FakeLangflow):
    """Open the session inside the client scope so the in-memory server task inherits the fake client."""
    async with client_scope(fake), create_connected_server_and_client_session(mcp) as session:
        yield session


async def test_every_tool_has_a_portable_name_and_an_object_schema() -> None:
    async with connected(FakeLangflow()) as session:
        tools = (await session.list_tools()).tools
    names = [tool.name for tool in tools]

    assert len(names) == len(set(names))
    assert [name for name in names if not _NAME.match(name)] == []
    assert [tool.name for tool in tools if tool.inputSchema.get("type") != "object"] == []
    assert [tool.name for tool in tools if not (tool.description or "").strip()] == []


async def test_the_tool_list_is_stable_across_calls() -> None:
    async with connected(FakeLangflow()) as session:
        first = [tool.name for tool in (await session.list_tools()).tools]
        second = [tool.name for tool in (await session.list_tools()).tools]

    assert first == second


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("save_flow_version", {"flow_id": _NOT_A_UUID}),
        ("list_flow_versions", {"flow_id": _NOT_A_UUID}),
        ("restore_flow_version", {"flow_id": _NOT_A_UUID, "version_id": _NOT_A_UUID, "flow_token": _NOT_A_UUID}),
        ("get_flow_trace", {"flow_id": _NOT_A_UUID}),
        ("read_file", {"file_id": _NOT_A_UUID}),
        ("schedule_flow", {"flow_id": _NOT_A_UUID, "interval_minutes": 5}),
        ("pause_trigger", {"trigger_id": _NOT_A_UUID}),
        ("run_evaluation", {"flow_id": _NOT_A_UUID, "dataset_id": _NOT_A_UUID}),
        ("get_evaluation_results", {"run_id": _NOT_A_UUID}),
    ],
)
async def test_a_bad_id_is_an_actionable_tool_error(tool: str, arguments: dict) -> None:
    fake = FakeLangflow()
    async with connected(fake) as session:
        result = await session.call_tool(tool, arguments)

    assert result.isError is True
    assert "must be a UUID" in result.content[0].text
    assert fake.requests == []


async def test_new_tools_return_an_object_as_structured_content() -> None:
    fake = FakeLangflow().on("GET", "/variables/", [{"name": "A", "type": "Generic", "value": "v"}])
    async with connected(fake) as session:
        result = await session.call_tool("list_variable_names", {})

    assert result.isError is False
    assert result.structuredContent == {"variables": [{"name": "A", "type": "Generic"}]}


async def test_a_json_looking_description_stays_text() -> None:
    fake = FakeLangflow().on("POST", "/projects/", lambda request: {"id": "p1", **request.json})
    async with connected(fake) as session:
        result = await session.call_tool("create_project", {"name": "p", "description": '{"a": 1}'})

    assert result.isError is False
    assert fake.sent("POST", "/projects/")[0].json["description"] == '{"a": 1}'


async def test_retrying_connect_components_does_not_duplicate_the_edge() -> None:
    from lfx.mcp.server import connect_components

    flow = {
        "id": "f",
        "data": {
            "nodes": [
                {
                    "id": "A",
                    "data": {
                        "id": "A",
                        "type": "ChatInput",
                        "node": {"template": {}, "outputs": [{"name": "message", "types": ["Message"]}]},
                    },
                },
                {
                    "id": "B",
                    "data": {
                        "id": "B",
                        "type": "ChatOutput",
                        "node": {
                            "template": {"input_value": {"input_types": ["Message"], "type": "str"}},
                            "outputs": [],
                        },
                    },
                },
            ],
            "edges": [],
        },
    }
    saved: list[dict] = []

    def save(request):
        flow["data"] = request.json["data"]
        saved.append(request.json)
        return flow

    fake = FakeLangflow().on("GET", "/flows/f", lambda _: flow).on("PATCH", "/flows/f", save)
    async with client_scope(fake):
        for _ in range(2):
            await connect_components("f", "A", "message", "B", "input_value")

    assert len(flow["data"]["edges"]) == 1


async def test_every_page_number_has_an_upper_bound() -> None:
    """A huge page overflows the database integer and comes back as a misleading server error."""
    async with connected(FakeLangflow()) as session:
        tools = (await session.list_tools()).tools
    unbounded = [
        tool.name
        for tool in tools
        if "page" in (tool.inputSchema.get("properties") or {})
        and "maximum" not in tool.inputSchema["properties"]["page"]
    ]

    assert unbounded == []
