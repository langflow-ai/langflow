"""Deriving operations from two whole flow graphs.

A whole-flow save hands the server the graph it wants stored. ``diff_flow_data``
expresses the change from the stored graph as the operations a client would
have sent for it, and ``derive_flow_operations`` proves they are right by
replaying them and requiring the canonical result to equal the target exactly.
There is no whole-graph replacement fallback: every valid transition is
expressible in the vocabulary, so a mismatch is a bug and the save must fail.

Shape of the result, so whole-flow saves and future operation submissions
record the same history:

- at most one operation of each type, in the order ``delete_edges``,
  ``delete_nodes``, ``add_nodes``, ``update_nodes``, ``add_edges``, each
  listing every item it applies to: deletions in the order the stored graph
  lists them, everything else in the order the target lists it. Nothing is
  sorted, so the same two graphs always give the same operations;
- nodes, edges and table rows are matched by ID, and array order is never a
  change;
- inside a node, objects are diffed key by key. A new key is one write
  and a removed key is one delete;
- keyed lists (outputs, tool actions, table rows) are written per item by
  selector, and per key inside an item. A list without unique keys and
  numeric positions on both sides is written whole;
- an edge that changed in any way is deleted and added again;
- view state is never recorded, and two spellings of one handle are not a
  change. Every top-level key other than ``nodes`` and ``edges`` is view
  state.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from lfx.services.flow_operations.apply import apply_flow_operations
from lfx.services.flow_operations.canonical import (
    EDGE_VIEW_STATE_KEYS,
    NODE_VIEW_STATE_KEYS,
    graphs_equal,
    is_row_position,
    values_equal,
)
from lfx.services.flow_operations.edge_rules import edge_changed
from lfx.services.flow_operations.exceptions import FlowOperationReplayError
from lfx.services.flow_operations.ops import (
    AddEdgesOp,
    AddNodesOp,
    DeleteEdgesOp,
    DeleteNodeFieldUpdate,
    DeleteNodesOp,
    FlowOperation,
    KeySelector,
    NodeFieldPath,
    SetNodeFieldUpdate,
    UpdateNodeEntry,
    UpdateNodesOp,
)
from lfx.services.flow_operations.schema import KeyedList, load_node_schema
from lfx.services.flow_operations.validation import validate_flow_data

_SCHEMA = load_node_schema()
_TEMPLATE_PATH: NodeFieldPath = ("data", "node", "template")
_NODE_DATA_VIEW_STATE = frozenset(path[-1] for path in _SCHEMA.node_view_state_paths if path[:-1] == ("data", "node"))


@dataclass(frozen=True)
class DerivedFlowOperations:
    """Operations that turn one graph into another, verified by replay."""

    operations: list[FlowOperation]
    flow_data: dict[str, Any]


def diff_flow_data(base: dict[str, Any], target: dict[str, Any]) -> list[FlowOperation]:
    """Return the ordered operations that turn ``base`` into ``target``.

    Both graphs must follow the engine's rules. ``base`` is stored data and is
    checked structurally; ``target`` comes from outside and is checked fully,
    so a broken target fails with the engine's own error rather than surfacing
    later as a replay mismatch.
    """
    validate_flow_data(base, check_values=False)
    validate_flow_data(target, context="target flow.data")

    base_nodes = {node["id"]: node for node in base["nodes"]}
    target_nodes = {node["id"]: node for node in target["nodes"]}
    base_edges = {edge["id"]: _without(edge, EDGE_VIEW_STATE_KEYS) for edge in base["edges"]}
    target_edges = {edge["id"]: _without(edge, EDGE_VIEW_STATE_KEYS) for edge in target["edges"]}

    changed_edge_ids = {
        edge_id
        for edge_id, edge in target_edges.items()
        if edge_id in base_edges and edge_changed(base_edges[edge_id], edge)
    }
    deleted_edge_ids = [edge_id for edge_id in base_edges if edge_id not in target_edges or edge_id in changed_edge_ids]
    added_edge_ids = [edge_id for edge_id in target_edges if edge_id not in base_edges or edge_id in changed_edge_ids]
    deleted_node_ids = [node_id for node_id in base_nodes if node_id not in target_nodes]
    added_node_ids = [node_id for node_id in target_nodes if node_id not in base_nodes]

    node_updates: list[UpdateNodeEntry] = []
    for node_id, node in target_nodes.items():
        if node_id in base_nodes:
            node_updates.extend(_diff_node(node_id, base_nodes[node_id], node))

    operations: list[FlowOperation] = []
    if deleted_edge_ids:
        operations.append(DeleteEdgesOp(type="delete_edges", ids=deleted_edge_ids))
    if deleted_node_ids:
        operations.append(DeleteNodesOp(type="delete_nodes", ids=deleted_node_ids))
    if added_node_ids:
        operations.append(
            AddNodesOp(
                type="add_nodes",
                nodes=[_without(target_nodes[node_id], NODE_VIEW_STATE_KEYS) for node_id in added_node_ids],
            )
        )
    if node_updates:
        operations.append(UpdateNodesOp(type="update_nodes", updates=node_updates))
    if added_edge_ids:
        operations.append(AddEdgesOp(type="add_edges", edges=[target_edges[edge_id] for edge_id in added_edge_ids]))
    return operations


def derive_flow_operations(base: dict[str, Any], target: dict[str, Any]) -> DerivedFlowOperations:
    """Diff two graphs and prove the result replays exactly.

    Returns the operations as the engine normalized them, which is what gets
    recorded, together with the replayed graph.
    """
    result = apply_flow_operations(base, diff_flow_data(base, target))
    if not graphs_equal(result.flow_data, target):
        msg = "derived operations do not replay to the target graph"
        raise FlowOperationReplayError(msg)
    return DerivedFlowOperations(operations=result.forward_ops, flow_data=result.flow_data)


def _without(mapping: dict[str, Any], keys: frozenset[str]) -> dict[str, Any]:
    return {key: value for key, value in mapping.items() if key not in keys}


# --- Nodes ---------------------------------------------------------------------------

Updates = list[UpdateNodeEntry]

# Keys never written at a path the diff splits, besides a node's identity.
_SKIPPED_AT: dict[NodeFieldPath, frozenset[str]] = {
    (): NODE_VIEW_STATE_KEYS | {"id"},
    ("data", "node"): _NODE_DATA_VIEW_STATE,
    _TEMPLATE_PATH: _SCHEMA.template_view_state,
}


def _diff_node(node_id: str, base: dict[str, Any], target: dict[str, Any]) -> Updates:
    updates: Updates = []
    _diff_object(node_id, base, target, (), updates, target)
    return updates


def _diff_object(
    node_id: str,
    base: dict[str, Any],
    target: dict[str, Any],
    path: NodeFieldPath,
    updates: Updates,
    target_node: dict[str, Any],
) -> None:
    """Diff an object key by key, skipping view state."""
    skip = _SKIPPED_AT.get(path, frozenset())
    if len(path) == len(_TEMPLATE_PATH) + 1 and path[:-1] == _TEMPLATE_PATH:
        skip = _SCHEMA.field_view_state
    for key, value in target.items():
        if key in skip:
            continue
        key_path = (*path, key)
        if key not in base:
            updates.append(_set(node_id, key_path, value))
            continue
        previous = base[key]
        keyed = _SCHEMA.keyed_list_at(target_node, key_path)
        if keyed is not None:
            if _diff_keyed_list(node_id, keyed, previous, value, key_path, updates):
                continue
        elif isinstance(previous, dict) and isinstance(value, dict):
            _diff_object(node_id, previous, value, key_path, updates, target_node)
            continue
        if not values_equal(previous, value):
            updates.append(_set(node_id, key_path, value))
    updates.extend(_delete(node_id, (*path, key)) for key in base if key not in target and key not in skip)


# --- Keyed lists -----------------------------------------------------------------------


def _diff_keyed_list(
    node_id: str,
    keyed: KeyedList,
    base: Any,
    target: Any,
    path: NodeFieldPath,
    updates: Updates,
) -> bool:
    """Diff a keyed list item by item. Returns False when it has to be written whole."""
    base_items = _items_by_key(keyed, base)
    target_items = _items_by_key(keyed, target)
    if base_items is None or target_items is None:
        return False
    for key, item in target_items.items():
        item_path = (*path, KeySelector(key=key))
        if key not in base_items:
            updates.append(_set(node_id, item_path, item))
            continue
        previous = base_items[key]
        for item_key, value in item.items():
            if item_key not in previous or not values_equal(previous[item_key], value):
                updates.append(_set(node_id, (*item_path, item_key), value))
        removed = [item_key for item_key in previous if item_key not in item]
        updates.extend(_delete(node_id, (*item_path, item_key)) for item_key in removed)
    updates.extend(_delete(node_id, (*path, KeySelector(key=key))) for key in base_items if key not in target_items)
    return True


def _items_by_key(keyed: KeyedList, items: Any) -> dict[str, dict[str, Any]] | None:
    """Index a list by item key, or return None when it cannot be written item by item.

    A legacy list that lacks unique keys or numeric positions is written whole.
    """
    if not isinstance(items, list):
        return None
    by_key: dict[str, dict[str, Any]] = {}
    for item in items:
        key = keyed.key_of(item)
        if not key or key in by_key:
            return None
        if not is_row_position(item.get(keyed.position)):
            return None
        by_key[key] = item
    return by_key


# --- Entries ---------------------------------------------------------------------------


def _set(entry_id: str, path: NodeFieldPath, value: Any) -> SetNodeFieldUpdate:
    return SetNodeFieldUpdate(id=entry_id, op="set_field", path=path, value=value)


def _delete(entry_id: str, path: NodeFieldPath) -> DeleteNodeFieldUpdate:
    return DeleteNodeFieldUpdate(id=entry_id, op="delete_field", path=path)
