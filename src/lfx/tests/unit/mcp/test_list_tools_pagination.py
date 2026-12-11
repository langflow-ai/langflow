"""MCP tool discovery follows tools/list pagination (nextCursor)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import mcp.types as mcp_types
import pytest
from lfx.base.mcp.util import MCPStdioClient, MCPStreamableHttpClient
from mcp.server.lowlevel import Server
from mcp.shared.memory import create_connected_server_and_client_session


def _page(names, next_cursor=None):
    return SimpleNamespace(tools=[SimpleNamespace(name=n) for n in names], nextCursor=next_cursor)


def _client_with_session(client_cls, list_tools):
    client = client_cls()
    session = SimpleNamespace(list_tools=list_tools)
    client._get_or_create_session = AsyncMock(return_value=session)  # type: ignore[method-assign]
    return client, session


@pytest.mark.parametrize("client_cls", [MCPStdioClient, MCPStreamableHttpClient])
async def test_list_tools_follows_next_cursor(client_cls):
    pages = {None: _page(["a", "b"], "p2"), "p2": _page(["c"], "p3"), "p3": _page(["d"])}
    list_tools = AsyncMock(side_effect=lambda params=None: pages[params.cursor if params else None])
    client, _ = _client_with_session(client_cls, list_tools)

    tools = await client._list_tools()

    assert [t.name for t in tools] == ["a", "b", "c", "d"]
    sent = [call.kwargs["params"].cursor if call.kwargs else None for call in list_tools.call_args_list]
    assert sent == [None, "p2", "p3"]


async def test_list_tools_reads_every_page_from_a_paginating_server():
    server = Server("paged")
    all_tools = [mcp_types.Tool(name=f"tool_{i}", inputSchema={"type": "object"}) for i in range(1, 6)]

    @server.list_tools()
    async def list_tools(request: mcp_types.ListToolsRequest) -> mcp_types.ListToolsResult:
        start = int(request.params.cursor) if request.params and request.params.cursor else 0
        next_cursor = str(start + 2) if start + 2 < len(all_tools) else None
        return mcp_types.ListToolsResult(tools=all_tools[start : start + 2], nextCursor=next_cursor)

    async with create_connected_server_and_client_session(server) as session:
        client = MCPStreamableHttpClient()
        client._get_or_create_session = AsyncMock(return_value=session)  # type: ignore[method-assign]

        tools = await client._list_tools()

    assert [t.name for t in tools] == ["tool_1", "tool_2", "tool_3", "tool_4", "tool_5"]


async def test_list_tools_treats_empty_cursor_as_a_cursor():
    pages = {None: _page(["a"], ""), "": _page(["b"])}
    list_tools = AsyncMock(side_effect=lambda params=None: pages[params.cursor if params else None])
    client, _ = _client_with_session(MCPStreamableHttpClient, list_tools)

    tools = await client._list_tools()

    assert [t.name for t in tools] == ["a", "b"]


async def test_list_tools_rejects_repeated_cursor():
    client, _ = _client_with_session(MCPStreamableHttpClient, AsyncMock(return_value=_page(["a"], "same")))

    with pytest.raises(ValueError, match="twice"):
        await client._list_tools()


async def test_list_tools_stops_after_max_pages(monkeypatch):
    monkeypatch.setattr("lfx.base.mcp.util._MAX_TOOL_PAGES", 3)
    counter = iter(range(100))
    list_tools = AsyncMock(side_effect=lambda **_: _page(["t"], f"c{next(counter)}"))
    client, _ = _client_with_session(MCPStreamableHttpClient, list_tools)

    with pytest.raises(ValueError, match="3 pages"):
        await client._list_tools()
    assert list_tools.await_count == 3
