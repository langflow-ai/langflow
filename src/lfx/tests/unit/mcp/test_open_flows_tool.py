from __future__ import annotations

import pytest
from lfx.mcp.server import client_scope
from lfx.mcp.tools._common import ToolCallError

from tests.unit.mcp.fake_langflow import FakeLangflow

OPEN = "/flows/events/open"
ON_SCREEN = {"id": "flow-a", "name": "Chatbot", "on_screen": True, "seen_seconds_ago": 1.2}
HIDDEN_TAB = {"id": "flow-b", "name": "RAG", "on_screen": False, "seen_seconds_ago": 3.0}


@pytest.fixture
def fake() -> FakeLangflow:
    return FakeLangflow()


async def test_get_open_flows_lists_the_flows_open_in_the_ui(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.open_flows import get_open_flows

    fake.on("GET", OPEN, {"flows": [ON_SCREEN, HIDDEN_TAB]})
    async with client_scope(fake):
        result = await get_open_flows()

    assert result == {"flows": [ON_SCREEN, HIDDEN_TAB]}


async def test_get_open_flows_says_what_to_do_when_no_flow_is_open(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.open_flows import get_open_flows

    fake.on("GET", OPEN, {"flows": []})
    async with client_scope(fake):
        result = await get_open_flows()

    assert result["flows"] == []
    assert "list_flows" in result["note"]


async def test_get_open_flows_explains_a_langflow_that_cannot_tell(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.open_flows import get_open_flows

    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="does not report which flows are open"):
            await get_open_flows()


async def test_get_open_flows_tells_the_agent_a_flow_may_have_no_name() -> None:
    from lfx.mcp.server import mcp

    tool = next(t for t in await mcp.list_tools() if t.name == "get_open_flows")

    description = tool.description or ""
    assert "name is null" in description
    assert "by its id" in description


def test_get_open_flows_is_read_only_and_loads_by_default() -> None:
    from lfx.mcp.tool_meta import TOOL_META

    meta = TOOL_META["get_open_flows"]
    assert meta.read_only
    assert meta.toolset == "builder"
