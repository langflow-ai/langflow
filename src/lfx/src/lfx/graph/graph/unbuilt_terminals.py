"""Terminal components a finished run was meant to build and never did.

A branch an If-Else excluded or a ``stop()`` skipped is on record for the whole run, even after the
stop is released, and a partial run keeps what it never meant to build out of ``vertices_to_run``;
neither is listed. What remains is a component the scheduler never reached, which a run must not
report as completed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lfx.graph.graph.cycle_control import vertex_label
from lfx.graph.vertex.base import VertexStates

if TYPE_CHECKING:
    from lfx.graph.graph.base import Graph
    from lfx.graph.vertex.base import Vertex


def was_never_built(graph: Graph, vertex: Vertex) -> bool:
    """Whether this run was meant to build *vertex* and left it active, unbuilt and never skipped."""
    # A resumed run re-activated every vertex at prepare(), so stops made before the pause are gone.
    if graph.resumed_from_checkpoint:
        return False
    return (
        vertex.state == VertexStates.ACTIVE
        and vertex.built is False
        and vertex.id in graph.vertices_to_run
        and vertex.id not in graph.conditionally_excluded_vertices
        and vertex.id not in graph.branch_skipped_vertices
    )


def never_built_terminal_ids(graph: Graph) -> list[str]:
    """Terminal components this run was meant to build that are still active and unbuilt."""
    return sorted(v for v in graph.get_terminal_nodes() if was_never_built(graph, graph.get_vertex(v)))


def never_built_message(graph: Graph, vertex_ids: list[str]) -> str:
    """The error a run reports for components it never built."""
    labels = ", ".join(vertex_label(graph.get_vertex(v)) for v in vertex_ids)
    return f"The run finished without building these components: {labels}."
