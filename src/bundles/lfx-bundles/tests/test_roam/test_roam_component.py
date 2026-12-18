"""Unit tests for ``RoamComponent``.

The MCP engine (``lfx.base.mcp.util.update_tools``) is patched at the preset
base module, so no request reaches Roam. The tests cover the fixed endpoint,
the bearer header, Tool-Mode wiring, and the direct-run path.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from lfx_bundles.roam import RoamComponent
from lfx_bundles.roam.roam import ROAM_MCP_URL, ROAM_TOOLS

UPDATE_TOOLS_TARGET = "lfx.base.mcp.preset.update_tools"

# Placeholder credential for the mocked server (not a real token).
TOKEN = "rmp-test-placeholder"  # noqa: S105  # pragma: allowlist secret


def _tool(name: str, result=None):
    async def coroutine(**kwargs):
        if result is not None:
            return result
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps({"echo": kwargs}))])

    return SimpleNamespace(name=name, description=f"{name} tool", coroutine=coroutine)


def _engine(tools):
    return AsyncMock(return_value=("Streamable_HTTP", tools, {t.name: t for t in tools}))


@pytest.fixture
def component() -> RoamComponent:
    c = RoamComponent()
    c.access_token = TOKEN
    c.tool = ""
    c.tool_arguments = "{}"
    c.tool_execution_timeout = 0.0
    return c


def test_component_metadata():
    """Class name and component name are permanent identifiers for saved flows."""
    assert RoamComponent.__name__ == "RoamComponent"
    assert RoamComponent.name == "Roam"
    assert RoamComponent.icon == "Roam"
    assert RoamComponent.add_tool_output is True
    assert RoamComponent.documentation == "https://docs.langflow.org/bundles-roam"


def test_tool_dropdown_seeded_with_documented_tools():
    tool_input = next(i for i in RoamComponent.inputs if i.name == "tool")
    assert tool_input.options == ROAM_TOOLS
    assert tool_input.options == [
        "meeting_search",
        "meeting_list",
        "meeting_info",
        "meeting_transcript",
        "chat_list",
        "chat_search",
        "chat_history",
        "chat_post",
        "calendar_list",
        "calendar_event_create",
        "meeting_link_create",
        "meeting_link_update",
    ]


def test_hidden_tool_mode_trigger_present():
    trigger = next(i for i in RoamComponent.inputs if i.name == "tool_mode_trigger")
    assert trigger.tool_mode is True
    assert trigger.show is False


def test_token_input_is_a_required_secret():
    token_input = next(i for i in RoamComponent.inputs if i.name == "access_token")
    assert token_input.password is True
    assert token_input.required is True
    assert not token_input.value


def test_ssl_verification_cannot_be_turned_off(component):
    assert "verify_ssl" not in {i.name for i in RoamComponent.inputs}
    component.verify_ssl = False
    _, config = component._mcp_server_config()
    assert config["verify_ssl"] is True


def test_mcp_server_config_targets_roam_with_bearer_token(component):
    component.access_token = f"  {TOKEN}\n"
    name, config = component._mcp_server_config()
    assert name == "roam"
    assert config == {
        "url": "https://api.ro.am/mcp",
        "headers": {"Authorization": f"Bearer {TOKEN}"},
        "mode": "Streamable_HTTP",
        "verify_ssl": True,
    }
    assert ROAM_MCP_URL == "https://api.ro.am/mcp"


@pytest.mark.parametrize("token", ["", "   ", None])
async def test_missing_token_fails_before_connecting(component, token):
    component.access_token = token
    component.tool = "meeting_list"
    engine = _engine([_tool("meeting_list")])
    with patch(UPDATE_TOOLS_TARGET, new=engine), pytest.raises(ValueError, match="Personal Access Token is required"):
        await component.run_tool()
    engine.assert_not_awaited()


async def test_get_tools_passes_endpoint_and_header_to_engine(component):
    tools = [_tool("meeting_search"), _tool("chat_post")]
    with patch(UPDATE_TOOLS_TARGET, new=_engine(tools)) as upd:
        got = await component._get_tools()
    assert [t.name for t in got] == ["meeting_search", "chat_post"]
    server_name, server_config = upd.await_args.args[:2]
    assert server_name == "roam"
    assert server_config["url"] == ROAM_MCP_URL
    assert server_config["headers"] == {"Authorization": f"Bearer {TOKEN}"}


async def test_get_tools_raises_when_server_returns_nothing(component):
    with (
        patch(UPDATE_TOOLS_TARGET, new=AsyncMock(return_value=("", [], {}))),
        pytest.raises(ValueError, match="No tools"),
    ):
        await component._get_tools()


async def test_run_tool_executes_selected_tool_with_json_arguments(component):
    tools = [_tool("meeting_search")]
    component.tool = "meeting_search"
    component.tool_arguments = json.dumps({"query": "pricing decision"})
    with patch(UPDATE_TOOLS_TARGET, new=_engine(tools)):
        frame = await component.run_tool()
    assert frame.to_dict(orient="records") == [{"echo": {"query": "pricing decision"}}]


async def test_run_tool_flattens_a_json_list_result(component):
    result = SimpleNamespace(
        content=[SimpleNamespace(type="text", text=json.dumps([{"id": "m1"}, {"id": "m2"}]))],
    )
    component.tool = "meeting_list"
    with patch(UPDATE_TOOLS_TARGET, new=_engine([_tool("meeting_list", result=result)])):
        frame = await component.run_tool()
    assert frame.to_dict(orient="records") == [{"id": "m1"}, {"id": "m2"}]


async def test_run_tool_requires_a_selection(component):
    with pytest.raises(ValueError, match="Select a tool"):
        await component.run_tool()


async def test_run_tool_unknown_tool_lists_available(component):
    component.tool = "nope"
    with (
        patch(UPDATE_TOOLS_TARGET, new=_engine([_tool("meeting_list")])),
        pytest.raises(ValueError, match="Available tools: meeting_list"),
    ):
        await component.run_tool()


async def test_pending_admin_approval_error_reaches_the_caller(component):
    """Until a Roam admin approves the connection, every tool call fails; the reason must surface."""
    message = "MCP tool 'meeting_list' failed: A Roam admin needs to approve this connection."

    async def pending(**_kwargs):
        raise ValueError(message)

    tool = SimpleNamespace(name="meeting_list", description="", coroutine=pending)
    component.tool = "meeting_list"
    with patch(UPDATE_TOOLS_TARGET, new=_engine([tool])), pytest.raises(ValueError, match="admin needs to approve"):
        await component.run_tool()


async def test_update_build_config_refreshes_tool_options(component):
    names = [*ROAM_TOOLS, "meeting_participants"]
    build_config = {"tool": {"options": list(ROAM_TOOLS), "value": "chat_post"}}
    with patch(UPDATE_TOOLS_TARGET, new=_engine([_tool(n) for n in names])):
        out = await component.update_build_config(build_config, "", field_name="tool")
    assert out["tool"]["options"] == names
    assert out["tool"]["value"] == "chat_post"


async def test_update_build_config_keeps_defaults_on_failure(component):
    build_config = {"tool": {"options": list(ROAM_TOOLS), "value": ""}}
    with patch(UPDATE_TOOLS_TARGET, new=AsyncMock(side_effect=ConnectionError("down"))):
        out = await component.update_build_config(build_config, "", field_name="tool")
    assert out["tool"]["options"] == ROAM_TOOLS


async def test_update_build_config_without_token_keeps_defaults(component):
    component.access_token = ""
    build_config = {"tool": {"options": list(ROAM_TOOLS), "value": ""}}
    engine = _engine([_tool("meeting_list")])
    with patch(UPDATE_TOOLS_TARGET, new=engine):
        out = await component.update_build_config(build_config, "", field_name="tool")
    assert out["tool"]["options"] == ROAM_TOOLS
    engine.assert_not_awaited()
