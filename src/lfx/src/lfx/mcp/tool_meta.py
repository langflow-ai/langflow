"""Titles and MCP behavior hints for every tool the Langflow MCP server registers.

Clients use the hints to decide when to ask the person before a call, so each
tool declares one risk level. ``open_world`` marks tools that build or run a
flow, now or on a schedule, or call a model provider: a run can reach whatever
external service the flow's components call.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from mcp.types import ToolAnnotations


@dataclass(frozen=True)
class ToolMeta:
    title: str
    toolset: str = "builder"
    read_only: bool = False
    destructive: bool = False
    idempotent: bool = False
    open_world: bool = False
    ask_every_time: bool = False


def _read_only_tool(title: str, toolset: str = "builder") -> ToolMeta:
    return ToolMeta(title, toolset, read_only=True, idempotent=True)


TOOL_META: dict[str, ToolMeta] = {
    "login": ToolMeta("Log in to Langflow", open_world=True),
    "create_flow": ToolMeta("Create flow"),
    "create_flow_from_spec": ToolMeta("Create flow from spec", open_world=True),
    "list_flows": _read_only_tool("List flows"),
    "get_flow_info": _read_only_tool("Get flow info"),
    "get_open_flows": _read_only_tool("Get flows open in the UI"),
    "open_page": ToolMeta("Open a page in the Langflow UI", idempotent=True),
    "delete_flow": ToolMeta("Delete flow", destructive=True, idempotent=True),
    "duplicate_flow": ToolMeta("Duplicate flow"),
    "list_starter_projects": _read_only_tool("List starter projects"),
    "use_starter_project": ToolMeta("Create flow from starter project"),
    "list_projects": _read_only_tool("List projects"),
    "add_component": ToolMeta("Add component"),
    "remove_component": ToolMeta("Remove component", destructive=True, idempotent=True),
    "configure_component": ToolMeta("Configure component", idempotent=True),
    "list_components": _read_only_tool("List components in flow"),
    "get_component_info": _read_only_tool("Get component info"),
    "search_component_types": _read_only_tool("Search component types"),
    "describe_component_type": _read_only_tool("Describe component type"),
    "components": _read_only_tool("Look up component types"),
    "connect_components": ToolMeta("Connect components", idempotent=True),
    "disconnect_components": ToolMeta("Disconnect components", destructive=True, idempotent=True),
    "run_flow": ToolMeta("Run flow", open_world=True),
    "build_flow": ToolMeta("Build flow", open_world=True),
    "get_build_results": _read_only_tool("Get build results"),
    "get_component_output": _read_only_tool("Get component output"),
    "validate_flow": ToolMeta("Validate flow", open_world=True),
    "rename_flow": ToolMeta("Rename flow", idempotent=True),
    "move_flow": ToolMeta("Move flow to project", idempotent=True),
    "export_flow": _read_only_tool("Export flow"),
    "update_flow_from_spec": ToolMeta("Replace flow from spec", destructive=True),
    "freeze_component": ToolMeta("Freeze component", idempotent=True),
    "unfreeze_component": ToolMeta("Unfreeze component", idempotent=True),
    "layout_flow": ToolMeta("Lay out flow", idempotent=True),
    "notify_done": ToolMeta("Signal agent edits done"),
    "run_assistant": ToolMeta("Ask the Langflow Assistant", destructive=True, open_world=True),
    "batch": ToolMeta("Run several tools in order", destructive=True, open_world=True),
    "create_project": ToolMeta("Create project", "core"),
    # Saving past the per-flow version limit deletes the oldest versions.
    "save_flow_version": ToolMeta("Save flow version", "core", destructive=True),
    "list_flow_versions": _read_only_tool("List flow versions", "core"),
    "restore_flow_version": ToolMeta("Restore flow version", "core", destructive=True),
    "get_flow_trace": _read_only_tool("Get flow run trace", "core"),
    "list_models": _read_only_tool("List models", "core"),
    "list_variable_names": _read_only_tool("List global variable names", "core"),
    "scan_flow_security": _read_only_tool("Scan flow for security risks", "core"),
    "upload_file": ToolMeta("Upload file", "data"),
    "list_files": _read_only_tool("List files", "data"),
    "read_file": _read_only_tool("Read file", "data"),
    "create_knowledge_base": ToolMeta("Create knowledge base", "data", open_world=True),
    "get_knowledge_base": _read_only_tool("Get knowledge base", "data"),
    "schedule_flow": ToolMeta("Schedule flow", "automation", open_world=True),
    "list_triggers": _read_only_tool("List triggers and schedules", "automation"),
    "pause_trigger": ToolMeta("Pause trigger", "automation", idempotent=True),
    "create_dataset": ToolMeta("Create eval dataset", "evals"),
    "run_evaluation": ToolMeta("Run evaluation", "evals", open_world=True),
    "get_evaluation_results": _read_only_tool("Get evaluation results", "evals"),
    "create_api_key": ToolMeta("Create Langflow API key", "access", ask_every_time=True),
}


def tool_kwargs(name: str) -> dict[str, Any]:
    """Return the ``title`` and ``annotations`` keyword arguments for ``FastMCP.tool``."""
    meta = TOOL_META[name]
    kwargs: dict[str, Any] = {
        "title": meta.title,
        "annotations": ToolAnnotations(
            title=meta.title,
            readOnlyHint=meta.read_only,
            destructiveHint=meta.destructive,
            idempotentHint=meta.idempotent,
            openWorldHint=meta.open_world,
        ),
    }
    if meta.ask_every_time:
        # Claude Code prompts on every call of such a tool, even when the user allows tools without asking.
        kwargs["meta"] = {"anthropic/requiresUserInteraction": True}
    return kwargs


def server_version() -> str | None:
    """Return the installed ``lfx`` version, so clients see Langflow's version and not the MCP SDK's."""
    try:
        return version("lfx")
    except PackageNotFoundError:
        return None
