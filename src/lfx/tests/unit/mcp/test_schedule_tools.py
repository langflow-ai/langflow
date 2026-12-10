"""Schedule MCP tools: thin wrappers over the /schedules REST facade."""

from __future__ import annotations

from unittest.mock import patch

import pytest

_SCHEDULE = {
    "id": "s-1",
    "flow_id": "f-1",
    "flow_name": "Briefing",
    "cron": "0 9 * * 1-5",
    "timezone": "America/Sao_Paulo",
    "input_value": "Resuma o dia",
    "enabled": True,
    "state": "active",
    "internal_only": "dropped",
}


class _RecordingClient:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def get(self, path, **kwargs):
        self.calls.append(("GET", path, kwargs.get("params")))
        return [_SCHEDULE]

    async def post(self, path, json_data=None, **_kwargs):
        self.calls.append(("POST", path, json_data))
        return _SCHEDULE

    async def patch(self, path, json_data=None, **_kwargs):
        self.calls.append(("PATCH", path, json_data))
        return {**_SCHEDULE, **(json_data or {})}

    async def delete(self, path, **_kwargs):
        self.calls.append(("DELETE", path, None))
        return {}


@pytest.fixture
def client():
    from lfx.mcp import server

    recording = _RecordingClient()
    with patch.object(server, "_get_client", return_value=recording):
        yield recording


async def test_create_schedule_posts_cron_and_message(client):
    from lfx.mcp import server

    result = await server.create_schedule(
        "f-1", "0 9 * * 1-5", input_value="Resuma o dia", timezone="America/Sao_Paulo"
    )

    assert client.calls == [
        (
            "POST",
            "/schedules",
            {
                "flow_id": "f-1",
                "cron": "0 9 * * 1-5",
                "input_value": "Resuma o dia",
                "timezone": "America/Sao_Paulo",
                "enabled": True,
            },
        )
    ]
    assert result["link"] == "/scheduled"
    assert "internal_only" not in result


async def test_list_schedules_filters_by_flow(client):
    from lfx.mcp import server

    assert (await server.list_schedules())[0]["id"] == "s-1"
    await server.list_schedules(flow_id="f-1")
    assert client.calls == [("GET", "/schedules", None), ("GET", "/schedules", {"flow_id": "f-1"})]


async def test_update_schedule_sends_only_changes_and_requires_one(client):
    from lfx.mcp import server

    result = await server.update_schedule("s-1", enabled=False)
    assert client.calls == [("PATCH", "/schedules/s-1", {"enabled": False})]
    assert result["enabled"] is False

    with pytest.raises(ValueError, match="at least one"):
        await server.update_schedule("s-1")


async def test_delete_and_run_now(client):
    from lfx.mcp import server

    assert await server.delete_schedule("s-1") == {"deleted": "s-1"}
    await server.run_schedule_now("s-1")
    assert client.calls == [("DELETE", "/schedules/s-1", None), ("POST", "/schedules/s-1/run", None)]


async def test_schedule_tools_are_exposed_and_batchable():
    from lfx.mcp.server import _get_tool_map, mcp

    names = {tool.name for tool in await mcp.list_tools()}
    expected = {
        "list_agents",
        "list_schedules",
        "create_schedule",
        "update_schedule",
        "delete_schedule",
        "run_schedule_now",
    }
    assert expected <= names
    assert expected <= set(_get_tool_map())
