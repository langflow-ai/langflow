"""Every MCP tool declares a title and all four behavior hints.

Clients read the hints to decide when to ask the person before a call, so a
tool without them falls back to the spec's most cautious defaults, or worse,
is shown as safe when it is not.
"""

from __future__ import annotations

import re
from importlib.metadata import version

import pytest
from lfx.mcp.tool_meta import TOOL_META


@pytest.fixture
async def tools():
    from lfx.mcp.server import mcp

    return await mcp.list_tools()


async def test_every_tool_has_a_title_and_all_hints(tools) -> None:
    missing = []
    for tool in tools:
        hints = tool.annotations
        if not tool.title or hints is None:
            missing.append(tool.name)
            continue
        values = (hints.readOnlyHint, hints.destructiveHint, hints.idempotentHint, hints.openWorldHint)
        if any(value is None for value in values):
            missing.append(tool.name)

    assert not missing, f"tools without a title or a hint: {sorted(missing)}"


async def test_metadata_table_matches_the_registered_tools(tools) -> None:
    registered = {tool.name for tool in tools}

    assert set(TOOL_META) == registered


async def test_read_only_tools_are_never_destructive(tools) -> None:
    conflicting = [t.name for t in tools if t.annotations.readOnlyHint and t.annotations.destructiveHint]

    assert not conflicting


async def test_tools_that_delete_or_replace_content_are_destructive(tools) -> None:
    by_name = {tool.name: tool for tool in tools}

    for name in (
        "delete_flow",
        "remove_component",
        "disconnect_components",
        "update_flow_from_spec",
        "restore_flow_version",
        "save_flow_version",
    ):
        assert by_name[name].annotations.destructiveHint is True, name
        assert by_name[name].annotations.readOnlyHint is False, name


async def test_tools_that_remove_or_overwrite_work_ask_the_person_first(tools) -> None:
    # A short request such as "delete flow X" never loads a skill, so the rule lives where the model reads it.
    by_name = {tool.name: tool for tool in tools}

    for name in (
        "delete_flow",
        "remove_component",
        "disconnect_components",
        "update_flow_from_spec",
        "restore_flow_version",
        "batch",
    ):
        description = (by_name[name].description or "").lower()
        assert "ask the person to confirm" in description, name
        assert "even when they asked for" in description, name


async def test_tools_that_run_a_flow_or_call_a_provider_are_open_world(tools) -> None:
    by_name = {tool.name: tool for tool in tools}

    for name in (
        "run_flow",
        "build_flow",
        "validate_flow",
        "create_flow_from_spec",
        "schedule_flow",
        "run_evaluation",
        "create_knowledge_base",
    ):
        assert by_name[name].annotations.openWorldHint is True, name


async def test_descriptions_do_not_tell_the_model_to_call_another_tool(tools) -> None:
    names = {tool.name for tool in tools}
    pattern = re.compile(r"\bUse (" + "|".join(sorted(names, key=len, reverse=True)) + r")\b")

    offenders = [tool.name for tool in tools if pattern.search(tool.description or "")]

    assert not offenders, f"move cross-tool guidance to the server instructions: {offenders}"


def test_server_reports_the_lfx_version_not_the_sdk_version() -> None:
    from lfx.mcp.server import mcp

    options = mcp._mcp_server.create_initialization_options()

    assert options.server_version == version("lfx")
