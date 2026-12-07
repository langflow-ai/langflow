"""MCP tools for typed projects (Agent Harness, Tool Pack, Skill Pack, and plugin types).

The tools call the project routes with the caller's credentials. The server owns ``project_config``:
every write reads it, changes it, and saves it whole through ``_write_project_config``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.mcp.server import _get_client, _tracked, mcp

if TYPE_CHECKING:
    from collections.abc import Callable

SAVE_SUMMARY = ("flows_updated", "fields_skipped", "flows_locked", "restore_version_ids")


def _summary(project: dict) -> dict[str, Any]:
    return {key: project.get(key) for key in ("id", "name", "description", "project_type")}


async def _write_project_config(project_id: str, transform: Callable[[dict], dict]) -> dict[str, Any]:
    """Save ``transform`` of the saved config, whole.

    A save replaces ``project_config``, so a partial config would unbind every field it left out.
    A write between this read and the save is lost; the last write wins.
    """
    client = _get_client()
    project = await client.get(f"/projects/{project_id}")
    config = transform(project.get("project_config") or {})
    saved = await client.patch(f"/projects/{project_id}", json_data={"project_config": config})
    return {key: saved[key] for key in SAVE_SUMMARY}


@mcp.tool()
@_tracked
async def list_project_types() -> list[dict[str, Any]]:
    """List the project types, including plugin types, with each type's form and starters.

    Each field in a type's ``template`` is keyed by its config key. A field that runs a flow has a
    ``flow_contract``: the slot it fills, its terminal output type, and a ``validation_hint``.
    """
    return await _get_client().get("/projects/types")


@mcp.tool()
@_tracked
async def create_project(name: str, project_type: str = "flows", description: str = "") -> dict[str, Any]:
    """Create a project of one type, such as "agent-harness", "tool-pack" or "skill-pack".

    Args:
        name: Project name, unique among your projects.
        project_type: A type name from list_project_types.
        description: Project description.
    """
    payload = {"name": name, "project_type": project_type, "description": description}
    return _summary(await _get_client().post("/projects/", json_data=payload))


@mcp.tool()
@_tracked
async def create_project_from_starter(starter: str) -> dict[str, Any]:
    """Create an editable project, with its flows, from a project starter such as "research".

    Args:
        starter: A starter name from a type's ``starters`` in list_project_types.
    """
    return _summary(await _get_client().post(f"/projects/starters/{starter}"))


@mcp.tool()
@_tracked
async def get_project(project_id: str) -> dict[str, Any]:
    """Get a project's type, saved ``project_config``, and flows (id, name, description).

    Args:
        project_id: The project UUID.
    """
    project = await _get_client().get(f"/projects/{project_id}")
    return {
        **_summary(project),
        "project_config": project.get("project_config"),
        "flows": [{key: flow.get(key) for key in ("id", "name", "description")} for flow in project.get("flows", [])],
    }


@mcp.tool()
@_tracked
async def update_project_config(project_id: str, changes: dict[str, Any]) -> dict[str, Any]:
    """Change top-level keys of a project's config and save it, keeping every key you leave out.

    Each key in ``changes`` replaces the saved value; a null value removes the key. The save writes the
    form into the project's flows and returns ``flows_updated``, ``fields_skipped``, ``flows_locked``,
    and ``restore_version_ids`` (a restore point per rewritten flow). A refusal names what to fix.

    Args:
        project_id: The project UUID.
        changes: Config keys to set, for example {"agent_flow_id": "...", "system_prompt": "..."}.
    """

    def merge(config: dict) -> dict:
        merged = {**config, **changes}
        return {key: value for key, value in merged.items() if not (key in changes and value is None)}

    return await _write_project_config(project_id, merge)


TOOLS = {
    "list_project_types": list_project_types,
    "create_project": create_project,
    "create_project_from_starter": create_project_from_starter,
    "get_project": get_project,
    "update_project_config": update_project_config,
}
