"""The tools the voice assistant may call.

Screen tools run in the person's browser. Flow tools are the Langflow MCP toolkit, run on the server
with the person's own credentials. The set is small on purpose: a model picks worse from a long list.
"""

from __future__ import annotations

import copy
from typing import Any, get_args

from lfx.mcp.server import mcp as lfx_mcp
from lfx.mcp.tool_meta import TOOL_META
from lfx.mcp.tools.navigation import OPENABLE_PAGES

FLOW_TOOLS = frozenset(
    {
        "list_flows",
        "get_flow_info",
        "create_flow",
        "create_flow_from_spec",
        "list_starter_projects",
        "use_starter_project",
        "rename_flow",
        "duplicate_flow",
        "delete_flow",
        "add_component",
        "remove_component",
        "configure_component",
        "get_component_info",
        "connect_components",
        "disconnect_components",
        "layout_flow",
        "search_component_types",
        "describe_component_type",
        "validate_flow",
        "get_flow_trace",
        "list_models",
        "scan_flow_security",
    }
)

# The flow tools whose target is one existing flow; a call that names none acts on the open flow.
ACTS_ON_FLOW = FLOW_TOOLS - {
    "list_flows",
    "create_flow",
    "create_flow_from_spec",
    "list_starter_projects",
    "use_starter_project",
    "search_component_types",
    "describe_component_type",
    "list_models",
}

# Their result names the flow they made, which is the one to open next.
CREATES_FLOW = frozenset({"create_flow", "create_flow_from_spec", "use_starter_project", "duplicate_flow"})

# Destructive to the MCP toolkit, which has no undo; on the canvas the person can undo them.
_UNDOABLE = frozenset({"remove_component", "disconnect_components"})

_DESCRIPTION_MAX_CHARS = 900


def needs_review(name: str, *, on_canvas: bool) -> bool:
    """Whether the person must approve this call. ``on_canvas``: its flow is open, so they can undo there."""
    return TOOL_META[name].destructive and not (on_canvas and name in _UNDOABLE)


def _screen_tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
    }


_REF = {"type": "string", "description": "Element ref from look_at_screen, such as e12."}

SCREEN_TOOLS: list[dict[str, Any]] = [
    _screen_tool(
        "go_to_page",
        'Open a Langflow page. Destination "flow" opens one flow on the canvas and needs flow_id.',
        {
            "page": {"type": "string", "enum": list(get_args(OPENABLE_PAGES))},
            "flow_id": {"type": "string", "description": 'Only for page "flow".'},
        },
        ["page"],
    ),
    _screen_tool(
        "canvas",
        "Act on the open flow. run builds it and returns the result, or says it is still running. run with message "
        "opens the playground and sends that chat message. focus centers one component.",
        {
            "action": {
                "type": "string",
                "enum": [
                    "run",
                    "stop",
                    "undo",
                    "redo",
                    "fit_view",
                    "focus",
                    "open_playground",
                    "close_playground",
                ],
            },
            "message": {"type": "string", "description": "Chat message, only for run."},
            "component_id": {"type": "string", "description": "Only for focus."},
        },
        ["action"],
    ),
    _screen_tool(
        "look_at_screen",
        "List what is visible: page, headings, open flow and the controls that can be used, each with a ref.",
        {},
        [],
    ),
    _screen_tool("click", "Click a visible control.", {"ref": _REF}, ["ref"]),
    _screen_tool(
        "type_text",
        "Replace the text of a visible field. submit presses Enter afterwards.",
        {"ref": _REF, "text": {"type": "string"}, "submit": {"type": "boolean"}},
        ["ref", "text"],
    ),
    _screen_tool(
        "scroll",
        "Scroll the main area, or the area that holds a ref.",
        {"direction": {"type": "string", "enum": ["up", "down", "top", "bottom"]}, "ref": _REF},
        ["direction"],
    ),
    _screen_tool(
        "answer_review",
        "Pass on the person's spoken answer to the review shown on screen.",
        {"approve": {"type": "boolean"}},
        ["approve"],
    ),
    _screen_tool("stop_work", "Stop everything that is running, when the person says so.", {}, []),
]


def _flow_parameters(schema: dict[str, Any]) -> dict[str, Any]:
    """The tool's own schema, with flow_id optional: the browser fills in the open flow."""
    parameters = copy.deepcopy(schema)
    flow_id = parameters.get("properties", {}).get("flow_id")
    if flow_id is not None:
        flow_id["description"] = "Leave out for the open flow."
        parameters["required"] = [name for name in parameters.get("required", []) if name != "flow_id"]
    return parameters


async def voice_tools(excluded: frozenset[str]) -> list[dict[str, Any]]:
    """Every tool as a Responses function definition; ``excluded`` follows the MCP server's own limits."""
    flow_tools = [
        {
            "type": "function",
            "name": tool.name,
            "description": (tool.description or "")[:_DESCRIPTION_MAX_CHARS],
            "parameters": _flow_parameters(tool.inputSchema),
        }
        for tool in await lfx_mcp.list_tools()
        if tool.name in FLOW_TOOLS and tool.name not in excluded
    ]
    return [*SCREEN_TOOLS, *flow_tools]
