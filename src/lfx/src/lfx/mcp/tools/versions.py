"""Flow version tools: save a checkpoint, list checkpoints, restore one.

An ordinary flow save creates no version, so an agent saves one before a large
edit to have something to go back to. Restore sends the flow token it read as
``If-Match``: if someone saved the flow in between, Langflow answers 409 and
nothing is overwritten.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import Field

from lfx.mcp.server import _get_client, _tracked, mcp
from lfx.mcp.tool_meta import tool_kwargs
from lfx.mcp.tools._common import ToolInputError, call_api, clip, require_uuid

_MAX_DESCRIPTION = 500
_DEFAULT_LIMIT = 20
_MAX_LIMIT = 100

_RESTORE_HINTS = {
    409: "The flow changed after you read its versions. Call list_flow_versions again for a fresh flow_token",
    404: "Flow or version not found, or not visible to this user",
}


def _version_summary(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "version_id": entry.get("id"),
        "version_number": entry.get("version_number"),
        "description": entry.get("description"),
        "created_at": entry.get("created_at"),
        **({"author": entry["username"]} if entry.get("username") else {}),
    }


@mcp.tool(**tool_kwargs("save_flow_version"))
@_tracked
async def save_flow_version(flow_id: str, description: str = "") -> dict[str, Any]:
    """Save a restorable version (checkpoint) of a flow's saved state.

    Use before a large or risky edit: an ordinary save does not create a version.

    Args:
        flow_id: The flow UUID.
        description: Optional note on what this version holds (max 500 characters).
    """
    flow_id = require_uuid(flow_id, "flow_id")
    body: dict[str, Any] = {}
    text = description.strip()
    if len(text) > _MAX_DESCRIPTION:
        msg = f"description must be at most {_MAX_DESCRIPTION} characters"
        raise ToolInputError(msg)
    if text:
        body["description"] = text
    entry = await call_api(_get_client().post(f"/flows/{flow_id}/versions/", json_data=body or None))
    return _version_summary(entry)


@mcp.tool(**tool_kwargs("list_flow_versions"))
@_tracked
async def list_flow_versions(
    flow_id: str, limit: Annotated[int, Field(ge=1, le=_MAX_LIMIT)] = _DEFAULT_LIMIT
) -> dict[str, Any]:
    """List a flow's saved versions (checkpoints) to undo to, newest first, with the current flow_token.

    Args:
        flow_id: The flow UUID.
        limit: How many versions to return (1-100, default 20).
    """
    flow_id = require_uuid(flow_id, "flow_id")
    client = _get_client()
    flow = await call_api(client.get(f"/flows/{flow_id}"))
    listing = await call_api(client.get(f"/flows/{flow_id}/versions/", params={"limit": limit}))
    entries = listing.get("entries", []) if isinstance(listing, dict) else []
    return {
        "flow_id": flow_id,
        "flow_name": clip(flow.get("name") or "", 200),
        "flow_token": flow.get("version_token"),
        "versions": [_version_summary(entry) for entry in entries],
        "max_versions_kept": listing.get("max_entries") if isinstance(listing, dict) else None,
    }


async def _precondition(flow_id: str, flow_token: str) -> dict[str, str] | None:
    if flow_token:
        return {"If-Match": f'"{require_uuid(flow_token, "flow_token")}"'}
    # Flows saved before version tokens existed have none, so there is nothing to compare.
    current = await call_api(_get_client().get(f"/flows/{flow_id}"))
    if current.get("version_token"):
        msg = "flow_token is required for this flow: pass the flow_token from list_flow_versions"
        raise ToolInputError(msg)
    return None


@mcp.tool(**tool_kwargs("restore_flow_version"))
@_tracked
async def restore_flow_version(flow_id: str, version_id: str, flow_token: str = "") -> dict[str, Any]:
    """Restore (undo to) a saved flow version. Langflow first saves the current state as a new version.

    Ask the person to confirm before you call this, even when they asked for the change,
    and call it only after they answer yes.

    If the flow was saved after you read flow_token, nothing changes and the call fails
    with a conflict: list the versions again and decide with the fresh state.

    Args:
        flow_id: The flow UUID.
        version_id: The version to restore, from list_flow_versions.
        flow_token: The flow_token returned by list_flow_versions. Leave empty only when it returned none.
    """
    flow_id = require_uuid(flow_id, "flow_id")
    version_id = require_uuid(version_id, "version_id")
    client = _get_client()
    headers = await _precondition(flow_id, flow_token)
    flow = await call_api(
        client.post(f"/flows/{flow_id}/versions/{version_id}/activate", headers=headers),
        _RESTORE_HINTS,
    )
    await client.post_event(flow_id, "flow_settled", "Restored a saved version")
    return {
        "flow_id": flow_id,
        "restored_version_id": version_id,
        "flow_token": flow.get("version_token"),
        "previous_state_saved": True,
    }
