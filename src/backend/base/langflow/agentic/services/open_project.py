"""The open flow's project for the Assistant: what the model is told about it, and the project tools' reads and saves.

Every call resolves the project from the open flow for the calling user, by ``resolve_open_project``. The tools read
and save it through the project route functions in-process, one session per call, so every guard, restore point and
refusal is the route's. A refusal, the route's or the tools' own, comes back as a ``ValueError`` with its detail.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, TypedDict
from uuid import UUID

from fastapi import BackgroundTasks, HTTPException
from lfx.log.logger import logger
from lfx.mcp.flow_builder_tools.mutate_tools import require_allowed_model_values
from lfx.projects.bindings import flow_revision
from lfx.projects.config_edits import SAVE_SUMMARY, bind_items, merge_config, parse_bindings
from lfx.projects.flow_slots import binding_entries, harness_contract
from lfx.projects.registry import get_project_type
from lfx.services.model_provider_policy import ModelProviderPolicyError

from langflow.api.v1.projects import _owned_project, read_project_flow_outputs, update_project
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.folder.model import Folder, FolderUpdate
from langflow.services.database.models.user.model import User
from langflow.services.deps import session_scope

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sqlmodel.ext.asyncio.session import AsyncSession

NOT_FOUND = "The open flow is not in a project you can open."
UNSAVED = (
    "This turn changed the open flow (a canvas edit, or a run that set its model), so the project cannot be "
    "saved in this turn. The user can save the flow and ask again."
)
UNMATCHED = "The flow must be saved in this project and end in the slot's output, which list_slots shows"


class OpenFlowRewrite(TypedDict):
    """The open flow as a project save rewrote it, in the shape ``replace_working_graph`` takes."""

    data: dict
    version_token: str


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


@contextmanager
def _refusals():
    """Turn a refusal into a ``ValueError`` that carries its detail.

    Inside ``session_scope`` a refusal travels as an ``HTTPException``, the one error the scope rolls back without
    logging it as unexpected.
    """
    try:
        yield
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else json.dumps(exc.detail)
        raise ValueError(detail) from exc


async def _open_project(session: AsyncSession, user_id: str, flow_id: str) -> tuple[User, Folder, Flow]:
    """The caller, the open flow's project and the open flow, by ``resolve_open_project``'s rule."""
    caller = await session.get(User, UUID(user_id))
    flow = await session.get(Flow, UUID(flow_id))
    project = await resolve_open_project(session, caller, flow) if flow is not None else None
    if caller is None or flow is None or project is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return caller, project, flow


async def _write_config(
    user_id: str,
    flow_id: str,
    working_revision: str | None,
    edit: Callable[[AsyncSession, User, Folder], Awaitable[dict]],
) -> tuple[dict[str, Any], OpenFlowRewrite | None]:
    """Save ``edit``'s config for the open flow's project with the PATCH route, in one session.

    ``working_revision`` is the ``flow_revision`` of the Assistant's working flow. When it differs from the saved
    open flow, this turn changed the open flow, and the save is refused before anything is written: it would bind
    the saved version, or rewrite the open flow and drop the change. Returns the save summary, and the open flow as
    saved when the save rewrote it.
    """
    tasks = BackgroundTasks()
    with _refusals():
        async with session_scope() as session:
            caller, project, flow = await _open_project(session, user_id, flow_id)
            if working_revision is not None and working_revision != flow_revision(flow.data or {}):
                raise HTTPException(status_code=409, detail=UNSAVED)
            try:
                config = await edit(session, caller, project)
            except (ValueError, ModelProviderPolicyError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None
            token = flow.version_token
            saved = await update_project(
                session=session,
                project_id=project.id,  # ty: ignore[invalid-argument-type]  # a saved Folder always has an id
                project=FolderUpdate(project_config=config),
                current_user=caller,
                background_tasks=tasks,
            )
            await session.refresh(flow)
            rewritten = (
                OpenFlowRewrite(data=flow.data or {}, version_token=str(flow.version_token))
                if flow.version_token != token
                else None
            )
    await tasks()
    return {key: getattr(saved, key) for key in SAVE_SUMMARY}, rewritten


async def list_slots(user_id: str, flow_id: str) -> dict[str, Any]:
    """The project's fields that bind flows, each with its ``flow_contract`` and its saved bindings."""
    with _refusals():
        async with session_scope() as session:
            _, project, _ = await _open_project(session, user_id, flow_id)
            bindings = (project.project_config or {}).get("flow_bindings") or {}
            slots = [
                {
                    "field_name": field_name,
                    "display_name": field["display_name"],
                    "flow_contract": field["flow_contract"],
                    "bindings": binding_entries(bindings, field_name),
                }
                for field_name, field in get_project_type(project.project_type).to_template().items()
                if field.get("supports_flow_binding")
            ]
            summary = {"id": str(project.id), "name": project.name, "project_type": project.project_type}
    return {"project": summary, "slots": slots}


async def bind_slots(
    user_id: str, flow_id: str, bindings: object, working_revision: str | None
) -> tuple[dict[str, Any], OpenFlowRewrite | None]:
    """Bind each item's output at its flow's current saved revision, the MCP ``bind_slots`` way, and save once."""
    items = parse_bindings(bindings)

    async def bind(session: AsyncSession, caller: User, project: Folder) -> dict:
        candidates = {
            field_name: await read_project_flow_outputs(
                session=session,
                project_id=project.id,  # ty: ignore[invalid-argument-type]  # a saved Folder always has an id
                current_user=caller,
                field_name=field_name,
            )
            for field_name in {item["field_name"] for item in items}
        }
        return bind_items(project.project_config or {}, items, candidates, unmatched_hint=UNMATCHED)

    return await _write_config(user_id, flow_id, working_revision, bind)


async def update_project_config(
    user_id: str, flow_id: str, changes: dict, working_revision: str | None
) -> tuple[dict[str, Any], OpenFlowRewrite | None]:
    """Change top-level settings of the project, the MCP ``update_project_config`` way, and save.

    Only the project type's fields change here, so never ``flow_bindings``. A model value must pass the same
    provider CONFIGURE check as ``configure_component``.
    """

    async def merge(_session: AsyncSession, _caller: User, project: Folder) -> dict:
        definition = get_project_type(project.project_type)
        fields = definition.to_template()
        unknown = sorted(set(changes) - set(fields))
        if unknown:
            if "flow_bindings" in unknown:
                hint = " Bind flows with bind_slots."
            else:
                hint = f" Its settings are {', '.join(fields)}." if fields else ""
            msg = f"Not settings of this {definition.display_name} project: {', '.join(unknown)}.{hint}"
            raise ValueError(msg)
        require_allowed_model_values({key: fields[key] for key in changes}, changes, user_id=user_id)
        return merge_config(project.project_config or {}, changes)

    return await _write_config(user_id, flow_id, working_revision, merge)
