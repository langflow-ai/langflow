"""set_agent_profile: the MCP step that turns a built chat flow into a hub agent."""

from __future__ import annotations

from unittest.mock import patch

import pytest


class _RecordingClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def patch(self, path: str, json_data=None, **_kwargs):
        self.calls.append((path, json_data))
        return {"id": "flow-1", "display_name": json_data.get("display_name", "Flow")}


async def test_sends_only_the_fields_given_to_the_agents_profile_route():
    from lfx.mcp import server

    client = _RecordingClient()
    with patch.object(server, "_get_client", return_value=client):
        result = await server.set_agent_profile(
            "flow-1",
            display_name="Ana",
            avatar_picture="People/People Avatar-01-05.svg",
            starter_prompts=["Resuma o setor"],
            pinned=False,
        )

    assert client.calls == [
        (
            "/agents/flow-1/profile",
            {
                "display_name": "Ana",
                "avatar_picture": "People/People Avatar-01-05.svg",
                "starter_prompts": ["Resuma o setor"],
                "pinned": False,
            },
        )
    ]
    assert result["link"] == "/agents/flow-1"


async def test_requires_at_least_one_field():
    from lfx.mcp import server

    client = _RecordingClient()
    with patch.object(server, "_get_client", return_value=client), pytest.raises(ValueError, match="at least one"):
        await server.set_agent_profile("flow-1")
    assert client.calls == []


async def test_is_exposed_and_batchable():
    from lfx.mcp.server import _get_tool_map, mcp

    names = {tool.name for tool in await mcp.list_tools()}
    assert "set_agent_profile" in names
    assert "set_agent_profile" in _get_tool_map()
