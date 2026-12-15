"""Toolsets: LANGFLOW_MCP_TOOLSETS picks tool groups once at startup."""

from __future__ import annotations

import pytest
from lfx.mcp.tool_meta import TOOL_META
from lfx.mcp.toolsets import DEFAULT_TOOLSETS, TOOLSETS, ToolsetError, parse_toolsets, tools_outside

OPT_IN = {
    "upload_file",
    "list_files",
    "read_file",
    "create_knowledge_base",
    "get_knowledge_base",
    "schedule_flow",
    "list_triggers",
    "pause_trigger",
    "create_dataset",
    "run_evaluation",
    "get_evaluation_results",
    "create_api_key",
}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, DEFAULT_TOOLSETS),
        ("", DEFAULT_TOOLSETS),
        (" , ", DEFAULT_TOOLSETS),
        ("all", frozenset(TOOLSETS)),
        ("default, Evals", DEFAULT_TOOLSETS | {"evals"}),
        ("core", frozenset({"core"})),
    ],
)
def test_parse_toolsets(raw, expected) -> None:
    assert parse_toolsets(raw) == expected


def test_an_unknown_toolset_names_the_valid_ones() -> None:
    with pytest.raises(ToolsetError, match=r"unknown toolset.*'evalz'.*Valid: default, all"):
        parse_toolsets("default,evalz")


def test_every_tool_belongs_to_a_known_toolset() -> None:
    assert {meta.toolset for meta in TOOL_META.values()} == set(TOOLSETS)


@pytest.mark.parametrize("raw", ["core", "data", "evals,access", "automation"])
def test_login_is_served_with_any_toolset(raw: str) -> None:
    assert "login" not in tools_outside(parse_toolsets(raw))


def test_the_default_leaves_out_exactly_the_opt_in_groups() -> None:
    assert tools_outside(DEFAULT_TOOLSETS) == OPT_IN
    assert tools_outside(frozenset(TOOLSETS)) == set()


def test_startup_asks_the_server_for_its_flags_only_when_eval_tools_would_be_served() -> None:
    from lfx.mcp.startup import hidden_tools

    asked: list[bool] = []

    def config() -> dict:
        asked.append(True)
        return {"feature_flags": {"evals": False}}

    assert hidden_tools(None, config) == OPT_IN
    assert asked == []
    assert hidden_tools("all", config) == {"create_dataset", "run_evaluation", "get_evaluation_results"}
    assert asked == [True]


async def test_instructions_name_every_opt_in_and_core_tool_within_the_client_limit() -> None:
    from lfx.mcp.server import mcp

    text = mcp.instructions or ""

    assert len(text) <= 4096
    missing = [name for name, meta in TOOL_META.items() if meta.toolset != "builder" and name not in text]
    assert not missing


@pytest.mark.parametrize("module", ["lfx.mcp.tools.catalog", "lfx.mcp.tools.files", "lfx.mcp.tools.variables"])
def test_each_tool_module_can_be_imported_first(module: str) -> None:
    import subprocess
    import sys

    result = subprocess.run(  # noqa: S603 - fixed interpreter and module names
        [sys.executable, "-c", f"import {module}"], capture_output=True, text=True, timeout=120, check=False
    )

    assert result.returncode == 0, result.stderr[-500:]
