"""Which tool actions count as acting: MCP action names, read actions, and tools that write files."""

from __future__ import annotations

from typing import Any

import pytest
from lfx.mcp.flow_scan.actions import mcp_writes
from lfx.mcp.flow_scan.scanner import scan_flow

from tests.unit.mcp.flow_scan.flows import agent, flow, node, tool_edge


def actions(flow_json: dict[str, Any]) -> list[dict[str, Any]]:
    return [finding for finding in scan_flow(flow_json)["findings"] if finding["rule"] == "actions-without-approval"]


@pytest.mark.parametrize(
    "name",
    [
        "update_status",
        "set_status",
        "delete_history",
        "clear_history",
        "create_list",
        "order_pizza",
        "kubectl_apply",
        "call_aws",
        "fork_repository",
        "browser_click",
        "puppeteer_evaluate",
        "Bash",
        "Write",
        "delete",
        "send",
    ],
)
def test_mcp_actions_led_by_a_write_verb_act(name: str) -> None:
    assert mcp_writes(name)


@pytest.mark.parametrize(
    "name",
    [
        "shop_order_status",
        "github_release_notes",
        "ci_run_history",
        "stripe_charge_list",
        "calc_add",
        "add",
        "get_issue",
        "search_code",
        "list_files",
    ],
)
def test_mcp_actions_that_read_or_name_a_thing_do_not_act(name: str) -> None:
    assert not mcp_writes(name)


def test_a_file_system_tool_with_approval_on_its_writes_leaves_only_reads_unapproved() -> None:
    rows = [
        {"name": "write_file", "status": True, "approval_actions": ["approve", "reject"]},
        {"name": "edit_file", "status": True, "approval_actions": ["approve", "reject"]},
        {"name": "read_file", "status": True},
        {"name": "glob_search", "status": True},
        {"name": "grep_search", "status": True},
    ]
    files, owner = node("FileSystemTool", class_name="FileSystemToolComponent", tool_actions=rows), agent()

    assert actions(flow([files, owner], [tool_edge(files, owner)])) == []


def test_a_write_file_tool_acts() -> None:
    writer, owner = node("SaveToFile", class_name="SaveToFileComponent", name="Write File"), agent()

    [finding] = actions(flow([writer, owner], [tool_edge(writer, owner)]))

    assert "Write File" in finding["evidence"]
