"""Edits to a saved project config that every surface makes the same way: a merge of top-level keys, and slot bindings.

The callers read the config and the candidate outputs, and save the result. Nothing here does any IO.
"""

from typing import Any

from pydantic import ConfigDict, TypeAdapter, ValidationError, with_config
from typing_extensions import NotRequired, TypedDict

from lfx.projects.flow_slots import OUTPUT_KEYS, bind_flow_output, binding_problems

SAVE_SUMMARY = ("flows_updated", "fields_skipped", "flows_locked", "restore_version_ids")


def merge_config(config: dict, changes: dict) -> dict:
    """``config`` with each key in ``changes`` set to its value, or removed when that value is None."""
    merged = {**config, **changes}
    return {key: value for key, value in merged.items() if not (key in changes and value is None)}


@with_config(ConfigDict(extra="forbid"))  # A setting outside options is refused, not dropped.
class SlotBinding(TypedDict):
    field_name: str
    flow_id: str
    output_name: NotRequired[str | None]
    node_id: NotRequired[str | None]
    options: NotRequired[dict[str, Any] | None]


_SLOT_BINDINGS = TypeAdapter(list[SlotBinding])


def parse_bindings(items: object) -> list[SlotBinding]:
    """``items`` checked against ``SlotBinding``. Raises ``ValueError`` naming each missing, unknown or mistyped key."""
    try:
        return _SLOT_BINDINGS.validate_python(items)
    except ValidationError as exc:
        msg = (
            "A binding takes field_name and flow_id, and optionally output_name, node_id and options "
            f"({binding_problems(exc, root='bindings')})."
        )
        raise ValueError(msg) from None


def _bound_output(candidates: list[dict[str, Any]], item: SlotBinding, unmatched_hint: str) -> dict[str, Any]:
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
        reason = "Pass output_name or node_id to choose one" if matches else unmatched_hint
        msg = f"{len(matches)} outputs of flow {flow_id} can fill {field_name}. {reason}. Candidates: {choices}"
        raise ValueError(msg)
    return matches[0]


def bind_items(
    config: dict, items: list[SlotBinding], candidates: dict[str, list[dict[str, Any]]], *, unmatched_hint: str
) -> dict:
    """``config`` with each item's output bound at its flow's current revision, through ``bind_flow_output``.

    ``candidates`` maps each item's field to its ``flow-outputs`` rows. Each item must match exactly one row,
    which is checked for every item before any is bound. ``unmatched_hint`` tells the caller what to do when an
    item matches none. Raises ``ValueError``.
    """
    chosen = [
        (item["field_name"], _bound_output(candidates[item["field_name"]], item, unmatched_hint), item)
        for item in items
    ]
    flow_bindings = config.get("flow_bindings") or {}
    for field_name, output, item in chosen:
        live = {tuple(row[key] for key in OUTPUT_KEYS) for row in candidates[field_name]}
        flow_bindings = bind_flow_output(flow_bindings, field_name, output, item.get("options"), live_outputs=live)
    return {**config, "flow_bindings": flow_bindings}
