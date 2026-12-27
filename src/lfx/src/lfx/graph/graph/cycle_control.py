"""Refuse a cycle through regular ports that neither a Loop nor an If-Else controls.

A Loop's own feedback edge is not a regular port, and an If-Else (ConditionalRouter) with a route
out of its cycle decides when to leave it. Any other cycle has nothing to end it: the engine either
reported success for nodes it never built or kept building until the server restarted.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import networkx as nx

if TYPE_CHECKING:
    from collections.abc import Sequence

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


def _route_targets(if_else: Vertex, regular_edges: Sequence[Edge | CycleEdge]) -> list[set[str]]:
    """The vertices each of the If-Else's routes leads to; a route left unconnected leads nowhere."""
    targets: dict[str | None, set[str]] = {output["name"]: set() for output in if_else.outputs}
    for edge in regular_edges:
        if edge.source_id == if_else.id:
            targets.setdefault(edge.source_handle.name, set()).add(edge.target_id)
    return list(targets.values())


def _if_elses_with_a_way_out(
    regular: nx.DiGraph, regular_edges: Sequence[Edge | CycleEdge], vertex_by_id: dict[str, Vertex]
) -> set[str]:
    """If-Else vertices with a route that leaves their cycle.

    A route leaves when none of its edges lead back into the cycle, unconnected routes included. One whose
    routes all re-enter only swaps which route it stops at Max Iterations, so it can never leave.

    Found from the outside in: with an outer loop's If-Else set aside, an inner If-Else is judged against
    its own smaller cycle, so a route that feeds the outer loop is its way out.
    """
    routes = {
        vertex_id: _route_targets(vertex, regular_edges)
        for vertex_id, vertex in vertex_by_id.items()
        if vertex.vertex_type == IF_ELSE_TYPE
    }
    controllers: set[str] = set()
    while True:
        remaining = regular.subgraph(set(vertex_by_id) - controllers)
        found = {
            vertex_id
            for component in nx.strongly_connected_components(remaining)
            for vertex_id in component
            if vertex_id in routes and any(targets.isdisjoint(component) for targets in routes[vertex_id])
        }
        if not found:
            return controllers
        controllers |= found


def check_cycles_are_controlled(graph: Graph) -> None:
    """Raise when the graph has a cycle that passes through no If-Else with a way out and no Loop feedback edge.

    Dropping every such If-Else and every Loop feedback edge leaves exactly the cycles nothing controls,
    including one that only shares a node with an If-Else loop.
    """
    vertex_by_id = {vertex.id: vertex for vertex in graph.vertices}
    regular_edges = [edge for edge in graph.edges if not _is_loop_feedback(edge, vertex_by_id)]
    regular = nx.DiGraph()
    regular.add_nodes_from(vertex_by_id)
    regular.add_edges_from((edge.source_id, edge.target_id) for edge in regular_edges)
    controllers = _if_elses_with_a_way_out(regular, regular_edges, vertex_by_id)
    uncontrolled = regular.subgraph(set(vertex_by_id) - controllers)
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
