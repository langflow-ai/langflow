"""The open flow's project for the Assistant: whether the caller may read it, and what the model is told about it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import HTTPException
from lfx.log.logger import logger
from lfx.projects.bindings import flow_revision
from lfx.projects.flow_slots import binding_entries, harness_contract
from lfx.projects.registry import get_project_type

from langflow.api.v1.projects import _owned_project

if TYPE_CHECKING:
    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.services.database.models.flow.model import Flow
    from langflow.services.database.models.folder.model import Folder
    from langflow.services.database.models.user.model import User


async def resolve_open_project(session: AsyncSession, caller: User | None, flow: Flow) -> Folder | None:
    """The open flow's project, or None unless the caller may read it.

    The caller must own the flow, or the flow is unowned. Then the project read route's own rule decides, so the
    Assistant never sees a project the caller cannot read.
    """
    if caller is None or flow.folder_id is None or (flow.user_id is not None and flow.user_id != caller.id):
        return None
    try:
        return await _owned_project(session, caller, flow.folder_id)
    except HTTPException:
        return None


async def open_project_context(session: AsyncSession, caller: User | None, flow: Flow) -> str | None:
    """``project_context`` for the open flow, or None when the caller may not read its project."""
    try:
        project = await resolve_open_project(session, caller, flow)
        if project is None:
            return None
        return project_context(
            name=project.name,
            project_type=project.project_type,
            config=project.project_config,
            flow_id=str(flow.id),
            data=flow.data or {},
        )
    except Exception as exc:  # noqa: BLE001
        # Why: the project block only adds context to the canvas summary. Saved config or a stamp the block
        # cannot read must not cost the summary.
        logger.warning(
            "agentic.flow_summary.project_context_failed",
            extra={"flow_id": str(flow.id), "error_type": type(exc).__name__},
        )
        return None


def project_context(*, name: str, project_type: str, config: dict | None, flow_id: str, data: dict) -> str:
    """Describe the project that holds the flow ``flow_id``, whose saved definition is ``data``."""
    config = config or {}
    try:
        definition = get_project_type(project_type)
    except ValueError:
        definition = None
    lines = [f'Project: "{name}" ({definition.display_name if definition else project_type})']
    if config.get("agent_flow_id") == flow_id:
        lines.append(
            "Agent flow: this is the project's Agent flow. Its Instructions, model, tools and runtime controls "
            "come from the harness settings, so canvas edits to them drift from the project."
        )
    contract = harness_contract(data)
    if contract is not None:
        slot = contract.slot
        lines.append(
            f"Slot: this flow fills {slot.label} (project field {contract.field_name}). "
            f"It must end in a {slot.terminal_output_type} output. {slot.hint}"
        )
        revisions = {
            binding.get("revision")
            for binding in binding_entries(config.get("flow_bindings") or {}, contract.field_name)
            if binding.get("flow_id") == flow_id
        }
        if flow_revision(data) in revisions:
            lines.append("Binding: the project binds this flow at its current revision.")
        elif revisions:
            lines.append(
                "Binding: the project binds an older revision of this flow. "
                "The harness page asks the user to review the new one."
            )
        else:
            lines.append("Binding: the project does not bind this flow.")
    return "\n".join(lines)
