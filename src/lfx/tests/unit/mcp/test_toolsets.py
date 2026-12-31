"""Toolsets: LANGFLOW_MCP_TOOLSETS picks tool groups once at startup."""

from __future__ import annotations

import pytest
from lfx.mcp.tool_meta import TOOL_META
from lfx.mcp.toolsets import DEFAULT_TOOLSETS, READ_ONLY, TOOLSETS, ToolsetError, parse_toolsets, tools_outside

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
        ("Read", frozenset({READ_ONLY})),
        ("read,builder", frozenset({READ_ONLY, "builder"})),
    ],
)
def test_parse_toolsets(raw, expected) -> None:
    assert parse_toolsets(raw) == expected


def test_an_unknown_toolset_names_the_valid_ones() -> None:
    with pytest.raises(ToolsetError, match=r"unknown toolset.*'evalz'.*Valid: default, all, read"):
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


@pytest.mark.parametrize("raw", [None, "all", "read", "data"])
def test_an_api_key_hides_login_and_nothing_else(raw: str | None) -> None:
    from lfx.mcp.startup import hidden_tools

    hidden = hidden_tools(raw, dict, api_key="lf-key")

    assert hidden == tools_outside(parse_toolsets(raw)) | {"login"}


@pytest.mark.parametrize("api_key", [None, "", "  "])
@pytest.mark.parametrize("raw", [None, "all", "read", "data"])
def test_login_is_served_without_an_api_key(raw: str | None, api_key: str | None) -> None:
    from lfx.mcp.startup import hidden_tools

    assert hidden_tools(raw, dict, api_key=api_key) == tools_outside(parse_toolsets(raw))


def test_the_entry_point_hides_login_when_the_environment_has_an_api_key(monkeypatch) -> None:
    from lfx.mcp import __main__ as entry
    from lfx.mcp.server import mcp

    removed: list[set[str]] = []
    monkeypatch.setenv("LANGFLOW_API_KEY", "lf-key")
    monkeypatch.setenv("LANGFLOW_MCP_TOOLSETS", "default")
    monkeypatch.setattr(entry, "remove_tools", lambda _server, names: removed.append(names))
    monkeypatch.setattr(mcp, "run", lambda: None)

    entry.main()

    assert removed == [OPT_IN | {"login"}]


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


def served(raw: str) -> set[str]:
    return set(TOOL_META) - tools_outside(parse_toolsets(raw))


def test_read_serves_every_tool_that_only_reads_and_nothing_that_changes() -> None:
    reads = {name for name, meta in TOOL_META.items() if meta.read_only}

    assert served("read") == reads | {"login"}
    assert {"scan_flow_security", "get_open_flows", "list_flows", "get_flow_trace", "read_file"} <= served("read")
    assert not {"run_flow", "add_component", "delete_flow", "save_flow_version", "create_api_key"} & served("read")


def test_read_adds_the_reads_of_other_groups_to_the_groups_it_is_listed_with() -> None:
    builder = {name for name, meta in TOOL_META.items() if meta.toolset == "builder"}

    assert served("read,builder") == builder | served("read")
    assert served("all,read") == set(TOOL_META)
