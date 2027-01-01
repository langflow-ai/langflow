"""Vertex-to-edges lookup for a graph, and the change tracking that keeps it correct."""

from __future__ import annotations

from functools import wraps
from typing import TYPE_CHECKING, Any

from lfx.graph.edge.base import CycleEdge, Edge

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable


def _tracked(method: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap an in-place list method so that every call marks the list as changed."""

    @wraps(method)
    def wrapper(self: EdgeList, *args: Any, **kwargs: Any) -> Any:
        try:
            return method(self, *args, **kwargs)
        finally:
            # ``extend`` and ``sort`` can raise after they have already changed the list.
            self.version = object()

    return wrapper


class EdgeList(list[CycleEdge]):
    """The edges of a graph, as a list that records when it is changed in place.

    ``version`` is a new object after each change. A counter could lose an update when
    two threads change the list, and an index could then look current when it is not.
    """

    __slots__ = ("version",)

    def __init__(self, edges: Iterable[CycleEdge] = ()) -> None:
        try:
            super().__init__(edges)
        finally:
            self.version = object()

    append = _tracked(list.append)
    clear = _tracked(list.clear)
    extend = _tracked(list.extend)
    insert = _tracked(list.insert)
    pop = _tracked(list.pop)
    remove = _tracked(list.remove)
    reverse = _tracked(list.reverse)
    sort = _tracked(list.sort)
    __delitem__ = _tracked(list.__delitem__)
    __iadd__ = _tracked(list.__iadd__)
    __imul__ = _tracked(list.__imul__)
    __setitem__ = _tracked(list.__setitem__)

    def __reduce_ex__(self, _protocol: Any) -> tuple[Any, ...]:
        # Copy and pickle as a plain list. Saved graphs keep their format, and a version
        # never leaves the list it describes.
        return list, (), None, iter(self)


class EdgeIndex:
    """The edges connected to each vertex, in the order of the list they came from.

    The index does not follow changes. Check ``is_current`` before each use and build a
    new index when it returns False. It detects a different list, an in-place change to
    the list, and a new ``source_id`` or ``target_id`` on an edge. It does not detect a
    write that goes through ``edge.__dict__``.
    """

    __slots__ = ("_edges", "_edges_by_vertex", "_edges_version", "_endpoints_version")

    def __init__(self, edges: EdgeList) -> None:
        # Read the versions before the edges: a change made during the build then leaves
        # the index out of date instead of wrong.
        self._edges = edges
        self._edges_version = edges.version
        self._endpoints_version = Edge.endpoints_version
        self._edges_by_vertex = self._group_by_vertex(edges)

    @staticmethod
    def _group_by_vertex(edges: EdgeList) -> dict[str, list[CycleEdge]] | None:
        edges_by_vertex: dict[str, list[CycleEdge]] = {}
        for edge in edges:
            if type(edge).__setattr__ is not Edge.__setattr__:
                # A stand-in, such as a mock, does not report new endpoints.
                return None
            edges_by_vertex.setdefault(edge.source_id, []).append(edge)
            if edge.target_id != edge.source_id:
                edges_by_vertex.setdefault(edge.target_id, []).append(edge)
        return edges_by_vertex

    def is_current(self, edges: EdgeList) -> bool:
        return (
            self._edges is edges
            and self._edges_version is edges.version
            and self._endpoints_version is Edge.endpoints_version
        )

    def candidates(self, vertex_id: str) -> Iterable[CycleEdge]:
        """Return the edges that can be connected to a vertex. Do not change the result.

        These are the connected edges, or all edges when the list cannot be indexed.
        """
        if self._edges_by_vertex is None:
            return self._edges
        return self._edges_by_vertex.get(vertex_id, ())
