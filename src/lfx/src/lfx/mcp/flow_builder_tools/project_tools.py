"""Project tools for the flow-builder assistant: the open flow's harness slots, bindings and config.

Each tool acts on the open flow's project only, resolved on the server for the calling user. The rules are
the MCP ``bind_slots`` and ``update_project_config`` rules (``lfx.projects.config_edits``). Every edit is a proposal
that has passed the checks of the project save. On the canvas it becomes an ``edit_project_config`` card, and the
user applies it. A headless run saves it right away.

Decoupled from ``langflow`` via late imports (``lfx`` ships without the backend), the same pattern as
``RunFlow`` / ``UseTemplate``.
"""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING, Any, TypeVar

from lfx.custom import Component
from lfx.io import MessageTextInput, Output
from lfx.projects.bindings import flow_revision
from lfx.schema import Data
from lfx.services.model_provider_policy import ModelProviderPolicyError

from ._state import (
    _current_flow_id_var,
    _emit,
    _readable_preview,
    emit_tool_start,
    get_working_flow,
    replace_working_graph,
    should_apply_edits_live,
)
from .mutate_tools import _current_policy_user_id

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from types import ModuleType

T = TypeVar("T")

_UNAVAILABLE = "Project tools are not available in this environment."
_NO_FLOW = "Project tools need a saved flow open on the canvas."


def _error(msg: str) -> Data:
    return Data(data={"error": msg, "text": msg})


async def _call(action: Callable[[ModuleType, str, str], Awaitable[T]], finish: Callable[[T], Data]) -> Data:
    """Run ``action(open_project, user_id, open_flow_id)`` and return ``finish`` of its result.

    ``open_project`` is ``langflow.agentic.services.open_project``, which does the reads and saves. When the action
    cannot run or is refused, the result is the error Data that says why.
    """
    try:
        from langflow.agentic.services import open_project
    except ImportError:
        return _error(_UNAVAILABLE)
    user_id, flow_id = _current_policy_user_id(), _current_flow_id_var.get()
    if not user_id or not flow_id:
        return _error(_NO_FLOW)
    try:
        result = await action(open_project, user_id, flow_id)
    except (ModelProviderPolicyError, ValueError) as exc:
        return _error(str(exc))
    return finish(result)


def _working_revision() -> str | None:
    """The ``flow_revision`` of the working flow, which the backend compares with the saved open flow."""
    working = get_working_flow()
    return flow_revision(working.get("data") or {}) if working is not None else None


def _json(raw: Any) -> Any:
    """``raw`` parsed as JSON, unless the tool framework already parsed it. None when it is not JSON."""
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _list_slots_result(result: dict[str, Any]) -> Data:
    project, open_flow = result["project"], _current_flow_id_var.get()
    lines = [f'Project "{project["name"]}" ({project["project_type"]}) slots:']
    for slot in result["slots"]:
        contract = slot["flow_contract"]
        flows = "several flows" if contract["cardinality"] == "multi" else "one flow"
        bound = ["the open flow" if b["flow_id"] == open_flow else b["flow_id"] for b in slot["bindings"]]
        lines.append(
            f"- {slot['field_name']} ({slot['display_name']}): {flows} ending in "
            f"{contract['terminal_output_type']}. Bound: {', '.join(bound) or 'nothing'}."
        )
    if not result["slots"]:
        lines.append("None. This project type binds no flows.")
    return Data(data={**result, "text": "\n".join(lines)})


def _finish_save(saved: tuple[dict[str, Any], dict | None]) -> Data:
    """The tool's result for a save. When the save rewrote the open flow, the working flow takes the saved graph.

    The canvas is left alone: a ``set_flow`` there would autosave with the version token from before this save, and
    the server would refuse it as a conflict. The rewritten flow also carries the new version token, which a headless
    run claims when it saves the working flow at the end. The internal ``project_saved`` event tells the Assistant
    service that the turn acted, though the canvas did not change.
    """
    summary, open_flow = saved
    _emit("project_saved")
    text = f"Saved the project config. Flows updated: {summary['flows_updated']}."
    if summary["flows_locked"]:
        text += f" Locked flows left as they were: {summary['flows_locked']}."
    if open_flow is not None:
        replace_working_graph(open_flow)
        text += (
            " This save rewrote the open flow, and later tool calls in this turn build on the saved version. The "
            "canvas still shows the version before the save, so tell the user to reload the flow to see it."
        )
    return Data(data={**summary, "text": text})


async def _edit(propose: Callable[[ModuleType, str, str, str | None], Awaitable[dict[str, Any]]]) -> Data:
    """Run ``propose(open_project, user_id, open_flow_id, working_revision)``, then show or save its proposal.

    On the canvas the user applies the proposal from a card. A headless run has no card, so it saves the proposal
    with ``save_proposal`` right away.
    """

    async def act(project: ModuleType, user_id: str, flow_id: str) -> tuple[dict[str, Any], Any]:
        revision = _working_revision()
        proposal = await propose(project, user_id, flow_id, revision)
        if proposal["changes"] and should_apply_edits_live():
            return proposal, await project.save_proposal(user_id, flow_id, revision, proposal)
        return proposal, None

    return await _call(act, _finish_edit)


def _finish_edit(result: tuple[dict[str, Any], tuple[dict[str, Any], dict | None] | None]) -> Data:
    """The tool's result for a proposal: the save a headless run made, or the card the user applies.

    The ``edit_project_config`` event shows the card. A proposal with no change has no card; its ``project_saved``
    event counts as the turn's action, since the project already is as asked.
    """
    proposal, saved = result
    if saved is not None:
        return _finish_save(saved)
    name = proposal["project_name"]
    if not proposal["changes"]:
        _emit("project_saved")
        return Data(data={"text": f'Project "{name}" already has these settings. Nothing changed.'})
    _emit("edit_project_config", id=str(uuid.uuid4())[:8], **proposal)
    lines = [
        f"Remove {change['label']}"
        if change["removed"]
        else f'Set {change["label"]} to "{_readable_preview(change["after_text"])}"'
        for change in proposal["changes"]
    ]
    text = (
        f'Proposed for project "{name}" (pending user approval): {"; ".join(lines)}. Nothing is saved until the '
        "user applies it on the card."
    )
    return Data(data={"proposed": lines, "text": text})


class ListSlots(Component):
    display_name = "List Slots"
    description = (
        "List the open flow's project fields that bind flows (harness slots), each with its contract and the "
        "flows bound to it now. Use it before bind_slots."
    )
    icon = "Blocks"
    name = "ListSlots"

    inputs = [
        MessageTextInput(
            name="reason",
            display_name="Reason",
            info="Optional short note on why you are listing slots (does not change anything).",
            required=False,
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(name="result", display_name="Slots", method="list_slots"),
    ]

    async def list_slots(self) -> Data:
        emit_tool_start("list_slots", label="Reading the harness slots")
        return await _call(lambda project, user_id, flow_id: project.list_slots(user_id, flow_id), _list_slots_result)


class BindSlots(Component):
    display_name = "Bind Slots"
    description = (
        "Bind flows to the open flow's project slots at each flow's current revision, in one change to the "
        "config. Binding the current revision counts as reviewing it. It binds each flow as last saved, so "
        "canvas edits not yet saved are not part of it, and no project change runs in a turn that changed the "
        "open flow. Every save checks every binding, so rebind every bound flow you changed in one call. "
        "Without options, a binding moves to the current revision and keeps its settings. The project save's "
        "checks run before the change is offered: on the canvas the user then applies it from a card, and a "
        "headless run saves it. A refusal names what to fix."
    )
    icon = "Link"
    name = "BindSlots"

    inputs = [
        MessageTextInput(
            name="bindings",
            display_name="Bindings",
            info=(
                'JSON list, one object per output: field_name (such as "hooks" or "tool_policy") and '
                "flow_id (default: the open flow). Add output_name or node_id when more than one output fits, "
                'and options for the binding\'s settings, e.g. \'[{"field_name": "hooks", "options": '
                '{"on_event": "before_tool_call", "mode": "control", "on_failure": "stop"}}]\''
            ),
            required=True,
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(name="result", display_name="Result", method="bind_slots"),
    ]

    async def bind_slots(self) -> Data:
        emit_tool_start("bind_slots", label="Binding slot flows")
        items = _json(self.bindings)
        if not isinstance(items, list):
            return _error('Pass bindings as a JSON list, for example [{"field_name": "compaction"}].')
        open_flow = _current_flow_id_var.get()
        items = [
            {**item, "flow_id": item.get("flow_id") or open_flow} if isinstance(item, dict) else item for item in items
        ]
        return await _edit(
            lambda project, user_id, flow_id, revision: project.bind_slots(user_id, flow_id, items, revision)
        )


class UpdateProjectConfig(Component):
    display_name = "Update Project Config"
    description = (
        "Change settings of the open flow's project, keeping every setting you leave out. Each key is a field "
        "of the project type, such as system_prompt, model or n_messages on an Agent Harness, and replaces the "
        "saved value; a null removes it. Saving writes the settings into the project's flows, with a restore "
        "point for each flow it rewrites. Bind flows with bind_slots; this tool refuses flow_bindings. No "
        "project change runs in a turn that changed the open flow, so change the project before the canvas. "
        "The project save's checks run before the change is offered: on the canvas the user then applies it "
        "from a card, and a headless run saves it. A refusal names what to fix."
    )
    icon = "Settings2"
    name = "UpdateProjectConfig"

    inputs = [
        MessageTextInput(
            name="changes",
            display_name="Changes",
            info='JSON object of config keys to set, e.g. \'{"system_prompt": "Answer briefly.", "n_messages": 20}\'',
            required=True,
            tool_mode=True,
        ),
    ]

    outputs = [
        Output(name="result", display_name="Result", method="update_project_config"),
    ]

    async def update_project_config(self) -> Data:
        emit_tool_start("update_project_config", label="Changing the harness settings")
        changes = _json(self.changes)
        if not isinstance(changes, dict):
            return _error('Pass changes as a JSON object, for example {"system_prompt": "Answer briefly."}.')
        return await _edit(
            lambda project, user_id, flow_id, revision: project.update_project_config(
                user_id, flow_id, changes, revision
            )
        )
