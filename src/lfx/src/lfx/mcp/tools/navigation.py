"""Open a Langflow page in the person's browser, when they ask to go somewhere in the UI."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Literal

from lfx.mcp.client import LangflowAPIError
from lfx.mcp.server import _get_client, _tracked, mcp
from lfx.mcp.tool_meta import tool_kwargs
from lfx.mcp.tools._common import (
    FLOW_HINTS,
    ToolCallError,
    ToolInputError,
    call_api,
    describe_api_error,
    require_uuid,
)

OPENABLE_PAGES = Literal[
    "flows",
    "flow",
    "components",
    "project_mcp_server",
    "files",
    "knowledge_bases",
    "datasets",
    "evaluations",
    "settings",
    "global_variables",
    "model_providers",
    "database_providers",
    "mcp_servers",
    "connections",
    "triggers",
    "mcp_client",
    "api_keys",
    "shortcuts",
    "messages",
]

_NAVIGATION = "/flows/events/navigation"
_NO_PAGES = "This Langflow version cannot open pages in the browser. Tell the person which page to open"
# An older Langflow that serves its UI answers a POST to a route it did not mount with 405, not 404.
_HINTS = {404: _NO_PAGES, 405: _NO_PAGES}
_FLOW_NOT_FOUND = "Flow not found"
_POLL_SECONDS = 0.5
# Langflow drops a request that no tab takes within 10 seconds, so this wait always sees how it ended.
_WAIT_SECONDS = 12.0
_NOTES = {
    "unavailable": "This page is turned off in this Langflow, so the tab stayed where it was.",
    "expired": (
        "No Langflow tab was in view to open it. Ask the person to bring a Langflow tab to the front, then try again."
    ),
    "pending": "No Langflow tab took the request in time. Ask the person to bring a Langflow tab to the front.",
}


@mcp.tool(**tool_kwargs("open_page"))
@_tracked
async def open_page(destination: OPENABLE_PAGES, flow_id: str = "") -> dict[str, Any]:
    """Open a Langflow page in the person's browser, in the Langflow tab they have in view.

    Call it when the person asks to go to a page, such as "open settings" or "take me to model
    providers". Destination "settings" is the general settings page; "flow" opens one flow on the
    canvas and needs flow_id. Before leaving unsaved changes, the tab asks the person first. Waits up to
    about 12 seconds for a tab to take the request.

    Args:
        destination: The page to open.
        flow_id: The flow UUID, only for destination "flow".
    """
    body: dict[str, Any] = {"page": destination}
    if flow_id:
        if destination != "flow":
            msg = 'flow_id is only for destination "flow"'
            raise ToolInputError(msg)
        body["flow_id"] = require_uuid(flow_id, "flow_id")
    elif destination == "flow":
        msg = 'destination "flow" needs flow_id; call get_open_flows or list_flows to find it'
        raise ToolInputError(msg)

    client = _get_client()
    try:
        request = await client.post(_NAVIGATION, body)
    except LangflowAPIError as exc:
        # An older Langflow has no such route and also answers 404; only the detail tells them apart.
        hints = FLOW_HINTS if exc.detail == _FLOW_NOT_FOUND else _HINTS
        raise ToolCallError(describe_api_error(exc, hints)) from exc
    deadline = time.monotonic() + _WAIT_SECONDS
    while request.get("status") == "pending" and time.monotonic() < deadline:
        await asyncio.sleep(_POLL_SECONDS)
        request = await call_api(client.get(f"{_NAVIGATION}/{request['id']}"), _HINTS)

    status = request.get("status")
    result: dict[str, Any] = {
        "destination": destination,
        "status": status,
        **({"flow_id": body["flow_id"]} if flow_id else {}),
    }
    if status in _NOTES:
        result["note"] = _NOTES[status]
    return result
