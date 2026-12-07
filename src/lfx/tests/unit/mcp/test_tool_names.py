"""Tests that externally exposed MCP tool names match the batch dispatch keys.

Both paths must agree so a caller scripting a `batch` can copy tool names
straight from the `list_tools` output without translation.
"""

from __future__ import annotations


async def test_layout_flow_tool_is_exposed_as_layout_flow() -> None:
    """Expose the layout tool as layout_flow.

    The Python function stays named layout_flow_tool to avoid a clash with
    the imported helper, but the MCP-exposed tool name should match what
    batch expects in its dispatch map.
    """
    from lfx.mcp.server import mcp

    tools = await mcp.list_tools()
    names = {t.name for t in tools}

    assert "layout_flow" in names
    assert "layout_flow_tool" not in names


async def test_batch_tool_map_keys_match_exposed_tool_names() -> None:
    """Keep batch dispatch keys in sync with exposed MCP tool names.

    A caller reading the MCP tool list should be able to drive batch
    without translating names, and every tool it lists must be batchable.
    """
    from lfx.mcp.server import _get_tool_map, mcp

    tools = await mcp.list_tools()
    exposed = {t.name for t in tools}
    # batch does not nest, and run_assistant reports progress through the caller's MCP context.
    assert exposed - {"batch", "run_assistant"} == set(_get_tool_map())
