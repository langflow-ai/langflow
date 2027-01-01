"""Which flows the person has open in the Langflow UI, so "this flow" needs no guessing."""

from __future__ import annotations

from typing import Any

from lfx.mcp.server import _get_client, _tracked, mcp
from lfx.mcp.tool_meta import tool_kwargs
from lfx.mcp.tools._common import call_api

_OPEN_FLOWS_HINTS = {
    404: "This Langflow version does not report which flows are open. Ask the person which flow to use",
}


@mcp.tool(**tool_kwargs("get_open_flows"))
@_tracked
async def get_open_flows() -> dict[str, Any]:
    """List the flows the person has open in the Langflow UI right now, the one on screen first.

    Call it when the person says "this flow", "the flow I have open", or "the flow on my
    screen". Each flow has its id, name, on_screen (the tab is in view), and how many
    seconds ago the tab last checked in. The name is null for a flow this user does not
    own: refer to that flow by its id.
    """
    data = await call_api(_get_client().get("/flows/events/open"), _OPEN_FLOWS_HINTS)
    flows = list((data or {}).get("flows") or [])
    result: dict[str, Any] = {"flows": flows}
    if not flows:
        result["note"] = "No flow is open in the Langflow UI. Ask the person which flow they mean, or call list_flows."
    return result
