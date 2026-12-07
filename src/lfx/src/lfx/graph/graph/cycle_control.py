"""Refuse a cycle through regular ports that neither a Loop nor an If-Else controls.

A Loop's own feedback edge is not a regular port, and an If-Else (ConditionalRouter) with a route
out of its cycle decides when to leave it. Any other cycle has nothing to end it: the engine either
reported success for nodes it never built or kept building until the server restarted.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import networkx as nx

if TYPE_CHECKING:
    from lfx.graph.edge.base import CycleEdge, Edge
    from lfx.graph.graph.base import Graph
    from lfx.graph.vertex.base import Vertex

IF_ELSE_TYPE = "ConditionalRouter"


def _is_loop_feedback(edge: Edge | CycleEdge, vertex_by_id: dict[str, Vertex]) -> bool:
    target = vertex_by_id.get(edge.target_id)
    if target is None or not target.is_loop:
        return False
    feedback_inputs = {output["name"] for output in target.outputs if output.get("allows_loop")}
    return getattr(edge.target_handle, "field_name", None) in feedback_inputs


def vertex_label(vertex: Vertex) -> str:
    """How an error names a component: its display name and id, or the id alone."""
    return f"{vertex.display_name} ({vertex.id})" if vertex.display_name else vertex.id


def _if_elses_with_a_way_out(regular: nx.DiGraph, vertex_by_id: dict[str, Vertex]) -> set[str]:
    """If-Else vertices with a route leaving their cycle; one whose routes all re-enter can never leave."""
    controllers: set[str] = set()
    for component in nx.strongly_connected_components(regular):
        for vertex_id in component:
            if vertex_by_id[vertex_id].vertex_type == IF_ELSE_TYPE and any(
                successor not in component for successor in regular.successors(vertex_id)
            ):
                controllers.add(vertex_id)
    return controllers


def check_cycles_are_controlled(graph: Graph) -> None:
    """Raise when the graph has a cycle that passes through no If-Else with a way out and no Loop feedback edge.

    Dropping every such If-Else and every Loop feedback edge leaves exactly the cycles nothing controls,
    including one that only shares a node with an If-Else loop.
    """
    vertex_by_id = {vertex.id: vertex for vertex in graph.vertices}
    regular = nx.DiGraph()
    regular.add_nodes_from(vertex_by_id)
    regular.add_edges_from(
        (edge.source_id, edge.target_id) for edge in graph.edges if not _is_loop_feedback(edge, vertex_by_id)
    )
    uncontrolled = regular.subgraph(set(vertex_by_id) - _if_elses_with_a_way_out(regular, vertex_by_id))
    try:
        cycle = nx.find_cycle(uncontrolled)
    except nx.NetworkXNoCycle:
        return
    path = [cycle[0][0], *(target for _, target in cycle)]
    msg = (
        "This flow has a cycle that no Loop or If-Else controls: "
        f"{' → '.join(vertex_label(vertex_by_id[vertex_id]) for vertex_id in path)}. "
        "Remove one of these connections, or route the cycle through a Loop or If-Else component."
    )
    raise ValueError(msg)
