"""The open flow's project for the Assistant: what the model is told about it, and the project tools' reads and saves.

Every call resolves the project from the open flow for the calling user, by ``resolve_open_project``. The tools read
and save it through the project route functions in-process, one session per call, so every guard, restore point and
refusal is the route's. A refusal, the route's or the tools' own, comes back as a ``ValueError`` with its detail.
An edit is a ``ConfigProposal``: the user applies it on the canvas, and a headless run saves it with ``save_proposal``.
"""

from __future__ import annotations

import json
import unicodedata
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastapi import BackgroundTasks, HTTPException
from lfx.log.logger import logger
from lfx.mcp.flow_builder_tools.mutate_tools import require_allowed_model_values
from lfx.projects.bindings import FlowBinding, flow_revision
from lfx.projects.config_edits import SAVE_SUMMARY, bind_items, merge_config, parse_bindings
from lfx.projects.flow_slots import binding_entries, harness_contract
from lfx.projects.registry import get_project_type
from lfx.services.model_provider_policy import ModelProviderPolicyError
from sqlmodel import select
from typing_extensions import NotRequired, TypedDict

from langflow.api.v1.projects import _owned_project, read_project_flow_outputs, update_project
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.folder.config_writer import check_project_config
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
PROJECT_CHANGED = "The project changed since the Assistant proposed this. Ask it again."


class OpenFlowRewrite(TypedDict):
    """The open flow as a project save rewrote it, in the shape ``replace_working_graph`` takes."""

    data: dict
    version_token: str


class ConfigChange(TypedDict):
    """One top-level ``project_config`` key that a proposal changes.

    ``before`` is the saved value the change was computed from, None when the key was not set. ``after`` is the new
    value, absent when the change removes the key. The texts show each value whole, with names next to flow and
    project ids, and are None for a value that is not set.
    """

    key: str
    label: str
    before: Any
    after: NotRequired[Any]
    removed: bool
    before_text: str | None
    after_text: str | None


class ConfigProposal(TypedDict):
    """A config edit for the open flow's project. The user applies it on the canvas; a headless run saves it."""

    project_id: str
    project_name: str
    changes: list[ConfigChange]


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


async def _open_project(
    session: AsyncSession, user_id: str, flow_id: str, working_revision: str | None = None
) -> tuple[User, Folder, Flow]:
    """The caller, the open flow's project and the open flow, by ``resolve_open_project``'s rule.

    ``working_revision`` is the ``flow_revision`` of the Assistant's working flow. When it differs from the saved
    open flow, this turn changed the open flow, and the edit is refused before anything is written: its save would
    bind the saved version, or rewrite the open flow and drop the change.
    """
    caller = await session.get(User, UUID(user_id))
    flow = await session.get(Flow, UUID(flow_id))
    project = await resolve_open_project(session, caller, flow) if flow is not None else None
    if caller is None or flow is None or project is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    if working_revision is not None and working_revision != flow_revision(flow.data or {}):
        raise HTTPException(status_code=409, detail=UNSAVED)
    return caller, project, flow


def _text(field: dict | None, value: Any, labels: dict[str, str], names: dict[str, str]) -> str | None:
    """``value`` as the card shows it, whole: a string as is, a name next to each flow or project id, else JSON.

    ``field`` is the value's template, None for ``flow_bindings``. Invisible characters show as escapes.
    """
    if value is None:
        return None
    if isinstance(value, str):
        text = value
    elif field is None:
        text = "\n".join(
            _binding_text(labels.get(field_name, field_name), binding, names)
            for field_name in value
            for binding in binding_entries(value, field_name)
        )
    elif field.get("renders") == "project_flows":
        text = "\n".join(f'"{names.get(flow_id, flow_id)}"' for flow_id in value)
    elif field.get("references"):
        text = "\n".join(
            f'"{names.get(ref["project_id"], ref["project_id"])}" at revision {ref["revision"]}' for ref in value
        )
    else:
        text = json.dumps(value, indent=2)
    return _visible(text)


def _visible(text: str) -> str:
    r"""``text`` with each control and format character other than a newline or tab as its escape, such as ``\u200b``.

    Unicode tags, zero-width characters and bidi overrides draw nothing on the card, but the harness model reads them.
    """
    return "".join(
        char.encode("unicode_escape").decode()
        if char not in "\n\t" and unicodedata.category(char) in {"Cc", "Cf"}
        else char
        for char in text
    )


def _binding_text(label: str, binding: dict, names: dict[str, str]) -> str:
    flow_id = binding["flow_id"]
    options = {key: value for key, value in binding.items() if key not in FlowBinding.model_fields}
    text = (
        f'{label}: "{names.get(flow_id, flow_id)}", output {binding["output_name"]} of node {binding["node_id"]}, '
        f"revision {binding['revision']}"
    )
    return f"{text}, options {json.dumps(options)}" if options else text


def _unpinned(key: str, value: Any) -> Any:
    """``value`` as a proposal compares it with the saved one.

    Every save pins each binding and its dependencies to versions again, and a rebind does not carry the old ones,
    so ``flow_bindings`` compares without ``version_id``.
    """
    if key != "flow_bindings" or not value:
        return value

    def without_version(entry: dict) -> dict:
        return {name: item for name, item in entry.items() if name != "version_id"}

    return {
        field_name: [
            {
                **without_version(binding),
                "dependencies": [without_version(dependency) for dependency in binding.get("dependencies", [])],
            }
            for binding in binding_entries(value, field_name)
        ]
        for field_name in value
    }


async def _propose(
    user_id: str,
    flow_id: str,
    working_revision: str | None,
    edit: Callable[[AsyncSession, User, Folder], Awaitable[dict[str, Any]]],
) -> ConfigProposal:
    """Propose ``edit``'s values for the open flow's project once the project save's checks pass. Writes nothing.

    ``edit`` returns the new value of each key it sets, and None for each key it removes. A key that would keep
    its saved value is left out.
    """
    with _refusals():
        async with session_scope() as session:
            caller, project, _ = await _open_project(session, user_id, flow_id, working_revision)
            try:
                values = await edit(session, caller, project)
            except (ValueError, ModelProviderPolicyError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None
            saved = project.project_config or {}
            updates = {
                key: value for key, value in values.items() if _unpinned(key, value) != _unpinned(key, saved.get(key))
            }
            if updates:
                await check_project_config(session, project, merge_config(saved, updates), current_user=caller)
            fields = get_project_type(project.project_type).to_template()
            labels = {key: field["display_name"] for key, field in fields.items()} | {"flow_bindings": "Flow bindings"}
            flows = await session.exec(select(Flow.id, Flow.name).where(Flow.folder_id == project.id))
            projects = await session.exec(select(Folder.id, Folder.name).where(Folder.user_id == caller.id))
            names = {str(row_id): name for row_id, name in [*flows.all(), *projects.all()]}
            changes = []
            for key, value in updates.items():
                change = ConfigChange(
                    key=key,
                    label=labels[key],
                    before=saved.get(key),
                    removed=value is None,
                    before_text=_text(fields.get(key), saved.get(key), labels, names),
                    after_text=_text(fields.get(key), value, labels, names),
                )
                if value is not None:
                    change["after"] = value
                changes.append(change)
            return ConfigProposal(project_id=str(project.id), project_name=project.name, changes=changes)


async def save_proposal(
    user_id: str, flow_id: str, working_revision: str | None, proposal: ConfigProposal
) -> tuple[dict[str, Any], OpenFlowRewrite | None]:
    """Save ``proposal`` on the open flow's project with the PATCH route, in one session, as the card's Apply does.

    The save is refused when a changed key's saved value is no longer the ``before`` the proposal was computed
    from. Otherwise only the proposal's keys change on the saved config. Returns the save summary, and the open flow
    as saved when the save rewrote it.
    """
    tasks = BackgroundTasks()
    with _refusals():
        async with session_scope() as session:
            caller, project, flow = await _open_project(session, user_id, flow_id, working_revision)
            # FOR UPDATE locks the row on Postgres until this save commits. SQLite ignores it and serializes saves
            # at the route's write.
            await session.refresh(project, with_for_update=True)
            if str(project.id) != proposal["project_id"]:
                raise HTTPException(status_code=409, detail=PROJECT_CHANGED)
            saved = project.project_config or {}
            if any(saved.get(change["key"]) != change["before"] for change in proposal["changes"]):
                raise HTTPException(status_code=409, detail=PROJECT_CHANGED)
            config = merge_config(saved, {change["key"]: change.get("after") for change in proposal["changes"]})
            token = flow.version_token
            result = await update_project(
                session=session,
                project_id=project.id,  # ty: ignore[invalid-argument-type]  # a saved Folder always has an id
                project=FolderUpdate(project_config=config, expected_project_config=project.project_config),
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
    return {key: getattr(result, key) for key in SAVE_SUMMARY}, rewritten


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


async def bind_slots(user_id: str, flow_id: str, bindings: object, working_revision: str | None) -> ConfigProposal:
    """Propose binding each item's output at its flow's current saved revision, the MCP ``bind_slots`` way."""
    items = parse_bindings(bindings)

    async def bind(session: AsyncSession, caller: User, project: Folder) -> dict[str, Any]:
        candidates = {
            field_name: await read_project_flow_outputs(
                session=session,
                project_id=project.id,  # ty: ignore[invalid-argument-type]  # a saved Folder always has an id
                current_user=caller,
                field_name=field_name,
            )
            for field_name in {item["field_name"] for item in items}
        }
        config = bind_items(project.project_config or {}, items, candidates, unmatched_hint=UNMATCHED)
        return {"flow_bindings": config["flow_bindings"]}

    return await _propose(user_id, flow_id, working_revision, bind)


async def update_project_config(
    user_id: str, flow_id: str, changes: dict, working_revision: str | None
) -> ConfigProposal:
    """Propose changing top-level settings of the project, the MCP ``update_project_config`` way.

    Only the project type's fields change here, so never ``flow_bindings``. A model value must pass the same
    provider CONFIGURE check as ``configure_component``.
    """

    async def merge(_session: AsyncSession, _caller: User, project: Folder) -> dict[str, Any]:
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
        return changes

    return await _propose(user_id, flow_id, working_revision, merge)
