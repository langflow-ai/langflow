"""Roam's hosted MCP server as an Agent toolset."""

from __future__ import annotations

from typing import Any

from lfx.base.mcp.preset import MCPPresetComponent, preset_control_inputs
from lfx.io import SecretStrInput

ROAM_MCP_URL = "https://api.ro.am/mcp"

# Meeting, chat and calendar tools from Roam's MCP tool reference
# (https://developer.ro.am/docs/integrations/mcp). The server lists more; the
# dropdown's refresh button reads the full list.
ROAM_TOOLS = [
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


class RoamComponent(MCPPresetComponent):
    """Give an Agent your Roam meetings, Magic Minutes, chats and calendar through Roam's MCP server.

    Roam (ro.am) is a virtual office for teams. Its MCP server finds meetings and
    chat conversations, reads Magic Minutes summaries and transcripts, and can post
    a chat message, create a calendar event, or create and update a meeting link.
    The endpoint is fixed; the component authenticates with a Roam personal access
    token and hands the tools to an Agent.
    """

    display_name = "Roam"
    description = (
        "Give an Agent your Roam meetings, Magic Minutes summaries and transcripts, chats, and calendar "
        "through Roam's MCP server."
    )
    documentation: str = "https://docs.langflow.org/bundles-roam"
    icon = "Roam"
    name = "Roam"
    metadata = {
        "keywords": ["roam", "ro.am", "virtual office", "meetings", "magic minutes", "transcripts", "chat", "mcp"]
    }

    inputs = [
        SecretStrInput(
            name="access_token",
            display_name="Roam Personal Access Token",
            info=(
                "Personal access token (rmp-...) from Roam's User Settings > Developer. "
                "Its scopes decide which tools succeed. Sent as Authorization: Bearer <token>."
            ),
            required=True,
        ),
        # The endpoint is fixed and public, so there is no reason to turn off TLS
        # verification for a request that carries the token.
        *(
            control
            for control in preset_control_inputs(
                ROAM_TOOLS,
                tool_info=(
                    "Tool to run for the Response output. In Tool Mode every tool the server lists is exposed "
                    "to the Agent. Use the refresh button to re-read the tool list from the server."
                ),
            )
            if control.name != "verify_ssl"
        ),
    ]

    def _mcp_server_config(self) -> tuple[str, dict[str, Any]]:
        token = (getattr(self, "access_token", "") or "").strip()
        if not token:
            msg = "Roam Personal Access Token is required."
            raise ValueError(msg)
        return "roam", {
            "url": ROAM_MCP_URL,
            "headers": {"Authorization": f"Bearer {token}"},
            "mode": "Streamable_HTTP",
            "verify_ssl": True,
        }
