from typing import TYPE_CHECKING

from langflow.services.database.models.user.crud import resolve_author_name
from langflow.utils.version import get_version_info

from .model import Flow, FlowGraphChange, FlowValueSet, FlowValueUnset, FlowVersionState

if TYPE_CHECKING:
    from sqlmodel.ext.asyncio.session import AsyncSession

_ABSENT = object()


def get_webhook_component_in_flow(flow_data: dict):
    """Get webhook component in flow data."""
    return next(iter(get_all_webhook_components_in_flow(flow_data)), None)


def get_all_webhook_components_in_flow(flow_data: dict | None):
    """Get all webhook components in flow data.

    Matches the node type, not the id: trigger node ids, such as InboundWebhookTrigger-..., contain "Webhook" too.
    """
    if not flow_data:
        return []
    return [node for node in flow_data.get("nodes", []) if (node.get("data") or {}).get("type") == "Webhook"]


def get_components_versions(flow: Flow):
    versions: dict[str, str] = {}
    if flow.data is None:
        return versions
    nodes = flow.data.get("nodes", [])
    for node in nodes:
        data = node.get("data", {})
        data_node = data.get("node", {})
        if "lf_version" in data_node:
            versions[node["id"]] = data_node["lf_version"]
    return versions


def get_outdated_components(flow: Flow):
    component_versions = get_components_versions(flow)
    lf_version = get_version_info()["version"]
    outdated_components = []
    for key, value in component_versions.items():
        if value != lf_version:
            outdated_components.append(key)
    return outdated_components


async def build_version_state(session: "AsyncSession", db_flow: Flow) -> FlowVersionState:
    return FlowVersionState(
        version_token=db_flow.version_token,
        last_modified_by=db_flow.last_modified_by,
        last_modified_by_username=await resolve_author_name(session, db_flow.last_modified_by),
        updated_at=db_flow.updated_at,
    )


def _value_changes(before, after, path=()):
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(before.keys() | after.keys()):
            yield from _value_changes(before.get(key, _ABSENT), after.get(key, _ABSENT), (*path, key))
    elif after is _ABSENT:
        yield FlowValueUnset(op="unset", path=list(path))
    elif before is _ABSENT or before != after:
        yield FlowValueSet(op="set", path=list(path), value=after)


def _edges_with_ids(graph: dict) -> dict[str, dict]:
    return {edge["id"]: edge for edge in graph.get("edges", []) if edge.get("id")}


def graph_change(before: dict, after: dict) -> FlowGraphChange:
    old_nodes = {node["id"]: node for node in before.get("nodes", [])}
    new_nodes = {node["id"]: node for node in after.get("nodes", [])}
    old_edges = _edges_with_ids(before)
    new_edges = _edges_with_ids(after)
    return FlowGraphChange(
        nodes_added=[node for node_id, node in new_nodes.items() if node_id not in old_nodes],
        nodes_removed=[node_id for node_id in old_nodes if node_id not in new_nodes],
        node_values={
            node_id: ops
            for node_id, node in new_nodes.items()
            if node_id in old_nodes and (ops := list(_value_changes(old_nodes[node_id], node)))
        },
        edges_added=[edge for edge_id, edge in new_edges.items() if old_edges.get(edge_id) != edge],
        edges_removed=[edge_id for edge_id, edge in old_edges.items() if new_edges.get(edge_id) != edge],
    )
