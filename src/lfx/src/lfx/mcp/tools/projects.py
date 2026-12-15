"""Project tool: create the folder that holds flows. Listing and moving flows already exist."""

from __future__ import annotations

from typing import Any

from lfx.mcp.server import _get_client, _tracked, mcp
from lfx.mcp.tool_meta import tool_kwargs
from lfx.mcp.tools._common import call_api, require_text

_MAX_NAME = 255
_MAX_DESCRIPTION = 1000


@mcp.tool(**tool_kwargs("create_project"))
@_tracked
async def create_project(name: str, description: str = "") -> dict[str, Any]:
    """Create a project (a folder of flows). Returns its id for project_id arguments.

    Use when the user wants a new place to keep flows.

    Args:
        name: Project name (max 255 characters). Langflow may add a suffix if the name is taken.
        description: Optional description (max 1000 characters).
    """
    body: dict[str, Any] = {"name": require_text(name, "name", max_length=_MAX_NAME)}
    if description.strip():
        body["description"] = require_text(description, "description", max_length=_MAX_DESCRIPTION)
    project = await call_api(_get_client().post("/projects/", json_data=body))
    return {"id": project.get("id"), "name": project.get("name"), "description": project.get("description")}
