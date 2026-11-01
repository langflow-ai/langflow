"""Bringing a graph that breaks the engine's rules back within them.

Flows stored before the engine enforced its rules, imported flows, and flows
edited directly in the database can break them, and such a flow cannot take
any edit until it is repaired. ``repair_flow_data`` fixes every direct
violation ``find_graph_violations`` reports, the ones with exactly one fix, and
lists what it changed. It never touches an intent-dependent violation (an edge
that names an output that does not exist, or a second edge into a single
input): fixing one means choosing what the person meant, so the client does.

Repair is never implicit: callers invoke it only when a request asks for it,
and they keep the original first, so even a fix that discards a value (an edge
to a node that does not exist) loses nothing permanently. Replay and ordinary
saves never repair.

Given the stored graph a write replaces (``base``), repair also fixes what
the write adds or changes:

- the rows of every table: it assigns missing row ids, regenerates duplicate
  ids, and gives rows without a position one that keeps them where they are
  stored;
- every edge it adds or rewires: it derives a handle's missing form from the
  one present, and drops an edge that touches a note.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from lfx.services.flow_operations.canonical import canonical_json, is_finite_number, is_row_position, values_trusted
from lfx.services.flow_operations.codes import MANUAL_CODES, GraphViolationCode
from lfx.services.flow_operations.edge_rules import derive_missing_handle_forms
from lfx.services.flow_operations.ids import new_edge_id
from lfx.services.flow_operations.json_io import copy_json
from lfx.services.flow_operations.limits import check_graph_limits
from lfx.services.flow_operations.schema import NODE_OBJECT_PATHS, load_node_schema
from lfx.services.flow_operations.table_rows import fill_missing_positions, match_row_ids
from lfx.services.flow_operations.validation import (
    GraphPath,
    GraphViolation,
    changed_keyed_lists,
    changed_tables,
    find_edge_violations,
    find_graph_violations,
    validate_flow_data,
)

# The fix for every direct violation. A direct rule without an entry here would
# leave a flow that can neither be saved nor repaired, so tests require one per
# code that the client does not fix.
REPAIRS: dict[GraphViolationCode, str] = {
    GraphViolationCode.FLOW_DATA_NOT_OBJECT: "replaced with an empty flow",
    GraphViolationCode.COLLECTION_NOT_LIST: "replaced with an empty list",
    GraphViolationCode.NODE_NOT_OBJECT: "dropped the entry",
    GraphViolationCode.EDGE_NOT_OBJECT: "dropped the entry",
    GraphViolationCode.NODE_ID_MISSING: "assigned a generated id",
    GraphViolationCode.NODE_ID_DUPLICATE: "assigned a generated id; the first node keeps the id and its edges",
    GraphViolationCode.EDGE_ID_MISSING: "assigned a generated id",
    GraphViolationCode.EDGE_ID_DUPLICATE: "assigned a generated id",
    GraphViolationCode.EDGE_ENDPOINT_INVALID: "dropped the edge",
    GraphViolationCode.NODE_DATA_NOT_OBJECT: "replaced with an empty object",
    GraphViolationCode.NON_FINITE_NUMBER: "replaced with null",
    GraphViolationCode.TABLE_ROW_NOT_OBJECT: "dropped the row",
    GraphViolationCode.TABLE_ROW_ID_MISSING: "assigned a generated row id",
    GraphViolationCode.TABLE_ROW_ID_DUPLICATE: "assigned a generated row id; the first row keeps the id",
    GraphViolationCode.TABLE_ROW_POS_INVALID: "assigned a position that keeps the row where it is stored",
    GraphViolationCode.LIST_ITEM_MISSING_POS: "assigned the midpoint of its array neighbours' positions",
    GraphViolationCode.EDGE_HANDLE_FORM_MISSING: "derived the missing form of the handle from the one present",
    GraphViolationCode.EDGE_TOUCHES_NOTE: "dropped the edge",
}

_GENERATED_ID_LENGTH = 5
_ID_ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


@dataclass(frozen=True)
class GraphFix:
    """One change repair made, at the path the violation was found."""

    code: GraphViolationCode
    path: GraphPath
    action: str

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code.value, "path": list(self.path), "action": self.action}


@dataclass(frozen=True)
class RepairResult:
    flow_data: dict[str, Any]
    fixes: list[GraphFix]


def repair_flow_data(flow_data: Any, *, base: Any = None) -> RepairResult:
    """Return a copy of ``flow_data`` with every direct violation fixed, and the fixes applied.

    Raises ``FlowDataValidationError`` listing what is left when the graph also
    breaks a rule only the client can fix, so a repaired save writes nothing.
    A graph that breaks the JSON limits (``limits.py``) has nothing to repair:
    it raises ``FlowDataValidationError`` without violations.

    Generated node IDs are derived from the node's content and position, so
    repairing the same graph twice gives the same nodes. Generated edge IDs are
    opaque and random, like the editor's. With ``base``, the table rows the
    write adds or changes are repaired too: a row without an ID takes the ID of
    an identical stored row, so a table written back without IDs keeps the
    rows it already held, and only new rows get new random IDs.
    """
    check_graph_limits(flow_data)
    return repair_checked(flow_data, base=base)


def repair_checked(flow_data: Any, *, base: Any = None, violations: list[GraphViolation] | None = None) -> RepairResult:
    """``repair_flow_data`` for a graph that is known to meet the JSON limits. It never changes ``flow_data``.

    ``violations`` are the graph's violations against ``base``, with every
    check, when the caller has them already (``GraphPlain``); they are found
    here otherwise. Within ``trusted_values``, a graph that breaks no rule
    comes back as it is, shared rather than copied: repair would change
    nothing in it. The values are walked for numbers that are not finite only
    when there are some, and the repaired graph is checked without that walk:
    it has none left.
    """
    if violations is None:
        violations = find_graph_violations(flow_data, base=base)
    if not violations and values_trusted():
        return RepairResult(flow_data, [])
    fixes: list[GraphFix] = []

    def fix(code: GraphViolationCode, path: GraphPath) -> None:
        fixes.append(GraphFix(code, path, REPAIRS[code]))

    if not isinstance(flow_data, dict):
        fix(GraphViolationCode.FLOW_DATA_NOT_OBJECT, ())
        repaired: dict[str, Any] = {"nodes": [], "edges": []}
        return RepairResult(repaired, fixes)

    repaired = copy_json(flow_data)
    if any(violation.code is GraphViolationCode.NON_FINITE_NUMBER for violation in violations):
        _replace_non_finite(repaired, (), fix)
    for key in ("nodes", "edges"):
        if not isinstance(repaired.get(key), list):
            fix(GraphViolationCode.COLLECTION_NOT_LIST, (key,))
            repaired[key] = []

    repaired["nodes"] = _repair_nodes(repaired["nodes"], fix)
    node_ids = {node["id"] for node in repaired["nodes"]}
    repaired["edges"] = _repair_edges(repaired["edges"], node_ids, fix)
    if base is not None:
        stored = _stored_tables(base)
        for table in changed_tables(base, repaired):
            node_id = repaired["nodes"][table.path[1]]["id"]
            _repair_table(table.rows, table.path, fix, stored.get((node_id, table.path[-2])))
        position_key = load_node_schema().table.position
        for path, items in changed_keyed_lists(base, repaired):
            if any(not isinstance(item, dict) for item in items):
                continue
            for index in fill_missing_positions(items):
                fix(GraphViolationCode.LIST_ITEM_MISSING_POS, (*path, index, position_key))
        _repair_changed_edges(repaired, base, fix)

    # Repair must never return a graph the strict path would refuse. Every number is finite now.
    validate_flow_data(repaired, check_values=False, context="repaired flow.data", base=base)
    return RepairResult(repaired, fixes)


def _repair_nodes(nodes: list[Any], fix) -> list[dict[str, Any]]:
    kept: list[tuple[int, dict[str, Any]]] = []
    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            fix(GraphViolationCode.NODE_NOT_OBJECT, ("nodes", index))
            continue
        _repair_node_objects(node, ("nodes", index), fix)
        kept.append((index, node))

    used_ids = {node["id"] for _, node in kept if _is_id(node.get("id"))}
    seen_ids: set[str] = set()
    for index, node in kept:
        node_id = node.get("id")
        if _is_id(node_id) and node_id not in seen_ids:
            seen_ids.add(node_id)
            continue
        code = GraphViolationCode.NODE_ID_DUPLICATE if _is_id(node_id) else GraphViolationCode.NODE_ID_MISSING
        fix(code, ("nodes", index, "id"))
        new_id = _generate_node_id(node, index, used_ids)
        used_ids.add(new_id)
        seen_ids.add(new_id)
        node["id"] = new_id
        # The editor keeps a node's own id in data.id; follow a rename there.
        if node["data"].get("id") in (node_id, None):
            node["data"]["id"] = new_id
    return [node for _, node in kept]


def _repair_node_objects(node: dict[str, Any], path: GraphPath, fix) -> None:
    parent: dict[str, Any] = node
    for object_path in NODE_OBJECT_PATHS:
        key = object_path[-1]
        if not isinstance(parent.get(key), dict):
            fix(GraphViolationCode.NODE_DATA_NOT_OBJECT, (*path, *object_path))
            parent[key] = {}
        parent = parent[key]


def _repair_edges(edges: list[Any], node_ids: set[str], fix) -> list[dict[str, Any]]:
    kept: list[tuple[int, dict[str, Any]]] = []
    for index, edge in enumerate(edges):
        if not isinstance(edge, dict):
            fix(GraphViolationCode.EDGE_NOT_OBJECT, ("edges", index))
            continue
        # The editor drops these on every load (cleanEdges); nothing can draw them.
        invalid = [
            endpoint
            for endpoint in ("source", "target")
            if not isinstance(edge.get(endpoint), str) or edge[endpoint] not in node_ids
        ]
        if invalid:
            fix(GraphViolationCode.EDGE_ENDPOINT_INVALID, ("edges", index, invalid[0]))
            continue
        kept.append((index, edge))

    used_ids = {edge["id"] for _, edge in kept if _is_id(edge.get("id"))}
    seen_ids: set[str] = set()
    for index, edge in kept:
        edge_id = edge.get("id")
        if _is_id(edge_id) and edge_id not in seen_ids:
            seen_ids.add(edge_id)
            continue
        code = GraphViolationCode.EDGE_ID_DUPLICATE if _is_id(edge_id) else GraphViolationCode.EDGE_ID_MISSING
        fix(code, ("edges", index, "id"))
        new_id = _generate_edge_id(used_ids)
        used_ids.add(new_id)
        seen_ids.add(new_id)
        edge["id"] = new_id
    return [edge for _, edge in kept]


def _repair_changed_edges(graph: dict[str, Any], base: Any, fix) -> None:
    """Fix the direct edge rules broken by the edges ``graph`` adds or rewires relative to ``base``."""
    dropped: set[int] = set()
    for violation in find_edge_violations(base, graph):
        if violation.code in MANUAL_CODES:
            continue
        index = violation.path[1]
        fix(violation.code, violation.path)
        if violation.code == GraphViolationCode.EDGE_TOUCHES_NOTE:
            dropped.add(index)
        else:
            derive_missing_handle_forms(graph["edges"][index])
    if dropped:
        graph["edges"] = [edge for index, edge in enumerate(graph["edges"]) if index not in dropped]


def _repair_list_positions(graph: dict[str, Any], base: Any, fix) -> None:
    """Give a position to every item without one in the outputs and tool action lists ``graph`` adds or changes.

    The position is the midpoint of the item's array neighbours' positions, as for an insert.
    """
    position_key = load_node_schema().table.position
    for changed in changed_keyed_lists(base, graph):
        for index in fill_missing_positions(changed.items):
            fix(GraphViolationCode.LIST_ITEM_MISSING_POS, (*changed.path, index, position_key))


def _stored_tables(base: Any) -> dict[tuple[str, str], Any]:
    """Map (node id, field name) to each table value ``base`` stores."""
    stored: dict[tuple[str, str], Any] = {}
    nodes = base.get("nodes") if isinstance(base, dict) else None
    for node in nodes if isinstance(nodes, list) else []:
        template = node.get("data", {}).get("node", {}).get("template") if isinstance(node, dict) else None
        if not isinstance(template, dict) or not isinstance(node.get("id"), str):
            continue
        for field_name, field in template.items():
            if isinstance(field, dict) and isinstance(field.get("value"), list):
                stored.setdefault((node["id"], field_name), field["value"])
    return stored


def _repair_table(rows: list[Any], path: GraphPath, fix, previous: Any = None) -> None:
    """Fix one table value in place: rows are objects with unique ids and numeric positions."""
    id_key, position_key = load_node_schema().table.key[0], load_node_schema().table.position

    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            fix(GraphViolationCode.TABLE_ROW_NOT_OBJECT, (*path, index))
    rows[:] = [row for row in rows if isinstance(row, dict)]

    missing = [index for index, row in enumerate(rows) if not is_row_position(row.get(position_key))]
    seen_ids: set[str] = set()
    for index, row in enumerate(rows):
        row_id = row.get(id_key)
        if _is_id(row_id) and row_id not in seen_ids:
            seen_ids.add(row_id)
            continue
        code = GraphViolationCode.TABLE_ROW_ID_DUPLICATE if _is_id(row_id) else GraphViolationCode.TABLE_ROW_ID_MISSING
        fix(code, (*path, index, id_key))
        # A duplicate gives up its id; match_row_ids gives every row without one
        # the id (and position) of an identical stored row, or a new random id.
        row.pop(id_key, None)
    match_row_ids(rows, previous)

    for index in missing:
        fix(GraphViolationCode.TABLE_ROW_POS_INVALID, (*path, index, position_key))
    fill_missing_positions(rows)


def _replace_non_finite(value: Any, path: GraphPath, fix) -> Any:
    stack: list[tuple[Any, GraphPath]] = [(value, path)]
    while stack:
        container, container_path = stack.pop()
        items = container.items() if isinstance(container, dict) else enumerate(container)
        for key, item in list(items):
            if isinstance(item, (int, float)) and not is_finite_number(item):
                fix(GraphViolationCode.NON_FINITE_NUMBER, (*container_path, key))
                container[key] = None
            elif isinstance(item, (dict, list)):
                stack.append((item, (*container_path, key)))
    return value


def _is_id(value: Any) -> bool:
    return isinstance(value, str) and bool(value)


def _generate_node_id(node: dict[str, Any], index: int, used_ids: set[str]) -> str:
    # Same shape as the editor's getNodeId: "<component type>-<5 characters>".
    node_type = node["data"].get("type")
    prefix = node_type if _is_id(node_type) else "node"
    seed = f"{index}:{canonical_json(_json_safe(node))}"
    attempt = 0
    while True:
        candidate = f"{prefix}-{_short_digest(f'{seed}:{attempt}')}"
        if candidate not in used_ids:
            return candidate
        attempt += 1


def _generate_edge_id(used_ids: set[str]) -> str:
    # An opaque id like the editor's newEdgeId(), never derived from the handles.
    candidate = new_edge_id()
    while candidate in used_ids:
        candidate = new_edge_id()
    return candidate


def _short_digest(seed: str) -> str:
    number = int.from_bytes(hashlib.sha256(seed.encode("utf-8")).digest()[:8], "big")
    characters = []
    for _ in range(_GENERATED_ID_LENGTH):
        number, remainder = divmod(number, len(_ID_ALPHABET))
        characters.append(_ID_ALPHABET[remainder])
    return "".join(characters)


def _json_safe(value: Any) -> Any:
    """Make a value serializable for seeding an id, whatever odd types it holds."""
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return repr(value)
