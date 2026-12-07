"""MCP tools for typed projects (Agent Harness, Tool Pack, Skill Pack, and plugin types).

The tools call the project routes with the caller's credentials. The server owns ``project_config``:
every write reads it, changes it, and saves it whole through ``_write_project_config``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ConfigDict, with_config
from typing_extensions import NotRequired, TypedDict

from lfx.mcp.server import _get_client, _request_scope_var, _tracked, mcp
from lfx.projects.flow_slots import OUTPUT_KEYS, bind_flow_output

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
            Bind flows with bind_slots rather than writing ``flow_bindings`` here.
    """

    def merge(config: dict) -> dict:
        merged = {**config, **changes}
        return {key: value for key, value in merged.items() if not (key in changes and value is None)}

    return await _write_project_config(project_id, merge)


@mcp.tool()
@_tracked
async def create_slot_flow(
    project_id: str,
    field_name: str,
    initial_value: str | None = None,
    initial_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a flow for a project field that runs a flow, from the field's working baseline.

    The flow is created in the project with the start and end components the field's contract needs.
    Next, customize it with update_flow_from_spec, check it with check_slot_flow, and bind it with bind_slots.

    Args:
        project_id: The project UUID.
        field_name: A field with a ``flow_contract`` in list_project_types, such as "system_prompt", "hooks",
            "context_strategy", "compaction", "tool_policy" or "agentic_loop".
        initial_value: Starting text, such as the instructions for "system_prompt".
        initial_config: Starting settings named by the contract's ``initial_config_fields``.
    """
    client = _get_client()
    baseline = await client.post(
        f"/projects/{project_id}/flow-baseline",
        json_data={"initial_value": initial_value, "initial_config": initial_config},
        params={"field_name": field_name},
    )
    created = await client.post("/flows/", json_data=baseline)
    return {
        "id": created["id"],
        "name": created["name"],
        "description": created.get("description", ""),
        "project_id": created.get("folder_id"),
    }


@mcp.tool()
@_tracked
async def check_slot_flow(project_id: str, field_name: str, flow_id: str) -> dict[str, Any]:
    """Check a saved flow against a project field's contract, without running it.

    Returns ``valid``, the ``outputs`` that can be bound, and a ``reason`` when none can.

    Args:
        project_id: The project UUID.
        field_name: The field the flow should fill.
        flow_id: The flow UUID.
    """
    client = _get_client()
    flow = await client.get(f"/flows/{flow_id}")
    return await client.post(
        f"/projects/{project_id}/flow-outputs/validate",
        json_data={"data": flow["data"]},
        params={"field_name": field_name},
    )


async def _binding_candidates(project_id: str, field_name: str) -> list[dict[str, Any]]:
    return await _get_client().get(f"/projects/{project_id}/flow-outputs", params={"field_name": field_name})


@with_config(ConfigDict(extra="forbid"))  # A setting outside options is refused, not dropped.
class SlotBinding(TypedDict):
    field_name: str
    flow_id: str
    output_name: NotRequired[str | None]
    node_id: NotRequired[str | None]
    options: NotRequired[dict[str, Any] | None]


def _bound_output(candidates: list[dict[str, Any]], item: SlotBinding) -> dict[str, Any]:
    """The one candidate output that matches ``item``, or an error that lists the choices."""
    field_name, flow_id = item["field_name"], item["flow_id"]
    output_name, node_id = item.get("output_name"), item.get("node_id")
    matches = [
        row
        for row in candidates
        if row["flow_id"] == flow_id
        and (output_name is None or row["output_name"] == output_name)
        and (node_id is None or row["node_id"] == node_id)
    ]
    if len(matches) != 1:
        choices = [
            {key: row[key] for key in ("flow_id", "flow_name", "node_id", "output_name")}
            for row in matches or candidates
        ]
        reason = "Pass output_name or node_id to choose one" if matches else "Run check_slot_flow to see why"
        msg = f"{len(matches)} outputs of flow {flow_id} can fill {field_name}. {reason}. Candidates: {choices}"
        raise ValueError(msg)
    return matches[0]


async def _bind(project_id: str, items: list[SlotBinding]) -> dict[str, Any]:
    """Bind each item's output and save once, since every save checks every binding."""
    candidates: dict[str, list[dict[str, Any]]] = {}
    chosen = []
    for item in items:
        # batch passes items as plain dicts, without the tool's schema check.
        problems = [f"missing {key}" for key in ("field_name", "flow_id") if key not in item]
        problems += [f"unknown {key}" for key in sorted(set(item) - set(SlotBinding.__annotations__))]
        if problems:
            msg = (
                "A binding takes field_name and flow_id, and optionally output_name, node_id and options "
                f"({', '.join(problems)})."
            )
            raise ValueError(msg)
        field_name = item["field_name"]
        if field_name not in candidates:
            candidates[field_name] = await _binding_candidates(project_id, field_name)
        chosen.append((field_name, _bound_output(candidates[field_name], item), item.get("options")))

    def bind(config: dict) -> dict:
        flow_bindings = config.get("flow_bindings") or {}
        for field_name, output, options in chosen:
            live = {tuple(row[key] for key in OUTPUT_KEYS) for row in candidates[field_name]}
            flow_bindings = bind_flow_output(flow_bindings, field_name, output, options, live_outputs=live)
        return {**config, "flow_bindings": flow_bindings}

    return await _write_project_config(project_id, bind)


@mcp.tool()
@_tracked
async def list_binding_candidates(project_id: str, field_name: str) -> list[dict[str, Any]]:
    """List the outputs of the project's flows that can fill a field, each at its flow's current revision.

    Args:
        project_id: The project UUID.
        field_name: The field to fill.
    """
    return await _binding_candidates(project_id, field_name)


@mcp.tool()
@_tracked
async def bind_slots(project_id: str, bindings: list[SlotBinding]) -> dict[str, Any]:
    """Bind flow outputs to project fields at their flows' current revisions, and save the config once.

    Binding the current revision counts as reviewing it. Every save checks every binding, so bind a new
    output, or rebind every bound flow you changed, in one bind_slots call. Returns the same save summary as
    update_project_config.

    With ``options``, a binding takes those settings, and binding it again with the same options leaves one
    binding. On "hooks", a hook is one output on one event: binding the output on another ``on_event`` adds a
    hook that runs after the others, and binding it on an event it has replaces that hook. Without
    ``options``, every binding of the output moves to the flow's current revision and keeps its settings,
    which accepts an edited flow. A rebind also follows a bound component that update_flow_from_spec
    replaced, by its flow and output name.

    Args:
        project_id: The project UUID. Each flow must be in this project.
        bindings: One object per output: ``field_name``, such as "hooks" or "tool_policy", and ``flow_id``.
            Add ``output_name`` or ``node_id`` when the flow has more than one output that fits, or two
            components share the output name. Add ``options`` for the binding's settings, such as
            {"on_event": "before_tool_call", "mode": "control", "on_failure": "stop"} for a hook.
    """
    return await _bind(project_id, bindings)


@mcp.tool()
@_tracked
async def get_tool_pack(project_id: str) -> dict[str, Any]:
    """Get a Tool Pack's manifest: its tools and its current ``reference``.

    To attach the pack to a harness, put the ``reference`` in the harness's ``tool_packs`` with
    update_project_config. A skill uses the same reference in its ``tool_packs``.

    Args:
        project_id: The Tool Pack project UUID.
    """
    return await _get_client().get(f"/projects/{project_id}/tool-pack")


@mcp.tool()
@_tracked
async def get_skill_pack(project_id: str) -> dict[str, Any]:
    """Get a Skill Pack's manifest: its skills and its current ``reference``.

    To attach the pack to a harness, put the ``reference`` in the harness's ``skill_packs`` with
    update_project_config.

    Args:
        project_id: The Skill Pack project UUID.
    """
    return await _get_client().get(f"/projects/{project_id}/skill-pack")


@mcp.tool()
@_tracked
async def list_reports(project_id: str, cursor: str | None = None) -> dict[str, Any]:
    """List the saved reports of a project's flows, newest first, a page at a time.

    Args:
        project_id: The project UUID.
        cursor: The ``next_cursor`` of the previous page, to read the next one.
    """
    params = {"cursor": cursor} if cursor else {}
    return await _get_client().get(f"/projects/{project_id}/reports", params=params)


@mcp.tool()
@_tracked
async def get_report(project_id: str, flow_id: str, report_id: str) -> dict[str, Any]:
    """Get one saved report with its sources and evidence.

    Args:
        project_id: The project UUID.
        flow_id: The flow that produced the report, from list_reports.
        report_id: The report id, from list_reports.
    """
    return await _get_client().get(f"/projects/{project_id}/reports/{flow_id}/{report_id}")


@mcp.tool()
@_tracked
async def export_harness_candidate(project_id: str, path: str) -> dict[str, Any]:
    """Freeze a saved Agent Harness into a runtime candidate (``.lfpkg``) and write it to a new local file.

    Serve the file with ``lfx serve <path>``. The file must not exist yet; an existing file is never replaced.
    Only the local stdio server writes it: inside a Langflow host mount, the path would be on the server.

    Args:
        project_id: The Agent Harness project UUID.
        path: Where to write the candidate on this machine, for example "harness.lfpkg".
    """
    if _request_scope_var.get():
        msg = (
            "export_harness_candidate writes a file on the machine that runs lfx-mcp, so it is not available "
            "inside Langflow. Run it from the local lfx-mcp server."
        )
        raise ValueError(msg)
    response = await _get_client().get_file(f"/projects/{project_id}/harness-artifact")
    target = Path(path).expanduser().resolve()

    def write() -> None:
        with target.open("xb") as file:
            file.write(response.content)

    try:
        await asyncio.to_thread(write)
    except FileExistsError:
        msg = f"{target} already exists. Choose a new path."
        raise ValueError(msg) from None
    return {"path": str(target), "bytes": len(response.content), "digest": response.headers.get("ETag", "").strip('"')}


TOOLS = {
    "list_project_types": list_project_types,
    "create_project": create_project,
    "create_project_from_starter": create_project_from_starter,
    "get_project": get_project,
    "update_project_config": update_project_config,
    "create_slot_flow": create_slot_flow,
    "check_slot_flow": check_slot_flow,
    "list_binding_candidates": list_binding_candidates,
    "bind_slots": bind_slots,
    "get_tool_pack": get_tool_pack,
    "get_skill_pack": get_skill_pack,
    "list_reports": list_reports,
    "get_report": get_report,
    "export_harness_candidate": export_harness_candidate,
}
