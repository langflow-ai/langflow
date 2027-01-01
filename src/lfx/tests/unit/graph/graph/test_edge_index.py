"""``Graph.get_vertex_edges`` uses an index that must always agree with a scan of ``graph.edges``."""

from __future__ import annotations

import copy
import pickle
from itertools import product
from types import SimpleNamespace

import pytest
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.graph.edge.base import Edge
from lfx.graph.graph.base import Graph

IDS = ("a", "b", "c", "d", "unknown")


def make_edge(source_id: str, target_id: str) -> Edge:
    edge = Edge.__new__(Edge)
    edge.source_id = source_id
    edge.target_id = target_id
    return edge


def make_graph(*endpoints: tuple[str, str]) -> Graph:
    graph = Graph()
    graph.edges = [make_edge(source, target) for source, target in endpoints]
    return graph


def make_chat_graph() -> Graph:
    chat_input = ChatInput(_id="input")
    chat_input.set(should_store_message=False)
    middle = ChatOutput(_id="middle")
    middle.set(input_value=chat_input.message_response, should_store_message=False)
    chat_output = ChatOutput(_id="output")
    chat_output.set(input_value=middle.message_response, should_store_message=False)
    return Graph(chat_input, chat_output)


def assert_matches_scan(graph: Graph, vertex_ids=None) -> None:
    """Compare every lookup with a full scan: same edge objects, same order."""
    vertex_ids = [*(vertex_ids or [vertex.id for vertex in graph.vertices]), "unknown"]
    for vertex_id, is_source, is_target in product(vertex_ids, (None, True, False), (None, True, False)):
        expected = [
            edge
            for edge in graph.edges
            if (edge.source_id == vertex_id and is_source is not False)
            or (edge.target_id == vertex_id and is_target is not False)
        ]
        actual = graph.get_vertex_edges(vertex_id, is_source=is_source, is_target=is_target)
        assert [id(edge) for edge in actual] == [id(edge) for edge in expected]


def test_lookup_matches_scan():
    # Includes parallel edges and a self-loop, which must appear once.
    graph = make_graph(("a", "b"), ("b", "c"), ("a", "c"), ("b", "b"), ("a", "b"))

    assert_matches_scan(graph, IDS)
    assert len(graph.get_vertex_edges("b")) == 4


def test_returned_list_is_independent():
    graph = make_graph(("a", "b"), ("b", "c"))
    first = graph.get_vertex_edges("b")

    first.clear()

    assert len(graph.get_vertex_edges("b")) == 2
    assert_matches_scan(graph, IDS)


def _set_slice(edges):
    edges[1:] = [make_edge("d", "a"), make_edge("d", "b")]


def _delete_item(edges):
    del edges[0]


def _replace_item(edges):
    edges[1] = make_edge("d", "a")


def _add_in_place(edges):
    edges += [make_edge("d", "a")]


def _repeat_in_place(edges):
    edges *= 2


@pytest.mark.parametrize(
    "mutate",
    [
        lambda edges: edges.append(make_edge("d", "a")),
        lambda edges: edges.extend([make_edge("d", "a")]),
        lambda edges: edges.insert(0, make_edge("d", "a")),
        lambda edges: edges.pop(),
        lambda edges: edges.remove(edges[0]),
        lambda edges: edges.clear(),
        lambda edges: edges.reverse(),
        lambda edges: edges.sort(key=lambda edge: edge.source_id, reverse=True),
        _replace_item,
        _set_slice,
        _delete_item,
        _add_in_place,
        _repeat_in_place,
    ],
)
def test_in_place_change_is_seen(mutate):
    graph = make_graph(("a", "b"), ("b", "c"), ("a", "c"))
    assert_matches_scan(graph, IDS)
    before = [id(edge) for edge in graph.edges]

    mutate(graph.edges)

    assert [id(edge) for edge in graph.edges] != before
    assert_matches_scan(graph, IDS)


def test_partial_extend_is_seen():
    graph = make_graph(("a", "b"))
    assert_matches_scan(graph, IDS)

    def failing_edges():
        yield make_edge("b", "c")
        msg = "no more edges"
        raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="no more edges"):
        graph.edges.extend(failing_edges())

    assert len(graph.edges) == 2
    assert_matches_scan(graph, IDS)


def test_partial_reinitialization_is_seen():
    graph = make_graph(("a", "b"), ("b", "c"))
    assert_matches_scan(graph, IDS)

    def failing_edges():
        yield make_edge("c", "d")
        msg = "no more edges"
        raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="no more edges"):
        graph.edges.__init__(failing_edges())

    assert [(edge.source_id, edge.target_id) for edge in graph.edges] == [("c", "d")]
    assert_matches_scan(graph, IDS)


@pytest.mark.parametrize("endpoint", ["source_id", "target_id"])
def test_changed_endpoint_is_seen(endpoint):
    graph = make_graph(("a", "b"), ("b", "c"))
    other = make_graph(("a", "b"))
    # The same edge can be in two graphs.
    other.edges.append(graph.edges[0])
    assert_matches_scan(graph, IDS)
    assert_matches_scan(other, IDS)

    setattr(graph.edges[0], endpoint, "d")

    assert graph.get_vertex_edges("d") == [graph.edges[0]]
    assert_matches_scan(graph, IDS)
    assert_matches_scan(other, IDS)


def test_assigned_list_is_seen_and_copied():
    graph = make_graph(("a", "b"))
    assert_matches_scan(graph, IDS)
    assigned = [make_edge("c", "d")]

    graph.edges = assigned
    assert_matches_scan(graph, IDS)
    assigned.append(make_edge("a", "d"))

    assert len(graph.edges) == 1


def test_stand_in_edges_are_never_stale():
    graph = Graph()
    stand_in = SimpleNamespace(source_id="a", target_id="b")
    graph.edges = [make_edge("a", "c"), stand_in]
    assert_matches_scan(graph, IDS)

    stand_in.target_id = "d"

    assert graph.get_vertex_edges("d") == [stand_in]
    assert_matches_scan(graph, IDS)


def test_lookups_visit_only_connected_edges(monkeypatch):
    """Repeated lookups on an unchanged graph cost the degree of the vertex, not the size of the graph."""
    size = 200
    graph = make_graph(*((f"v{i}", f"v{i + 1}") for i in range(size)))
    graph.get_vertex_edges("v0")
    reads = 0

    def count_reads(self, name):
        nonlocal reads
        reads += name == "source_id"
        return object.__getattribute__(self, name)

    monkeypatch.setattr(Edge, "__getattribute__", count_reads, raising=False)
    for i in range(size + 1):
        graph.get_vertex_edges(f"v{i}")

    # Each edge is connected to two vertices.
    assert reads == 2 * size


def test_graph_rebuild_and_vertex_changes():
    graph = make_chat_graph()
    assert_matches_scan(graph)
    old_edges = list(graph.edges)

    graph.initialize()
    assert not set(map(id, old_edges)) & set(map(id, graph.edges))
    assert_matches_scan(graph)
    graph.prepare()
    assert_matches_scan(graph)

    vertex_ids = [vertex.id for vertex in graph.vertices]
    removed = graph.get_vertex("output")
    removed_edges = graph.get_vertex_edges("output")
    graph.remove_vertex("output")
    assert graph.get_vertex_edges("output") == []
    assert_matches_scan(graph, vertex_ids)

    # Put the vertex back from another graph that still has its edges.
    source = make_chat_graph()
    graph.add_vertex(source.get_vertex(removed.id))
    assert len(graph.get_vertex_edges("output")) == len(removed_edges) == 1
    assert_matches_scan(graph, vertex_ids)

    graph.update_edges_from_vertex(source.get_vertex("middle"))
    assert graph.get_vertex_edges("middle") == source.get_vertex_edges("middle")
    assert_matches_scan(graph, vertex_ids)


def test_update_from_other_graph():
    graph = make_chat_graph()
    assert_matches_scan(graph)
    smaller = make_chat_graph()
    smaller.remove_vertex("output")

    graph.update(smaller)

    assert graph.get_vertex_edges("output") == []
    assert_matches_scan(graph, ["input", "middle", "output"])


def test_saved_state_keeps_a_plain_edge_list():
    graph = make_chat_graph()
    assert_matches_scan(graph)

    state = graph.__getstate__()
    assert type(state["edges"]) is list
    assert "_edge_index" not in state

    restored = pickle.loads(pickle.dumps(graph))  # noqa: S301
    assert len(restored.edges) == len(graph.edges) == 2
    assert_matches_scan(restored)
    restored.edges.reverse()
    assert_matches_scan(restored)


@pytest.mark.parametrize(
    "duplicate",
    [copy.copy, copy.deepcopy, lambda edges: pickle.loads(pickle.dumps(edges))],  # noqa: S301
)
def test_copied_edges_are_a_plain_list(duplicate):
    edges = make_chat_graph().edges

    duplicated = duplicate(edges)

    assert type(duplicated) is list
    assert [(edge.source_id, edge.target_id) for edge in duplicated] == [
        (edge.source_id, edge.target_id) for edge in edges
    ]


async def test_copies_and_subgraphs_have_their_own_index():
    graph = make_chat_graph()
    assert_matches_scan(graph)

    run_copy = graph.copy_for_run(user_id=None)
    assert_matches_scan(run_copy)
    run_copy.remove_vertex("output")
    assert_matches_scan(run_copy, ["input", "middle", "output"])

    async with graph.create_subgraph({"input", "middle"}) as subgraph:
        assert len(subgraph.get_vertex_edges("middle")) == 1
        assert_matches_scan(subgraph)

    assert len(graph.get_vertex_edges("middle")) == 2
    assert_matches_scan(graph)


async def test_run_with_warm_index():
    graph = make_chat_graph()
    assert_matches_scan(graph)

    built = [result.vertex.id async for result in graph.async_start() if hasattr(result, "vertex")]

    assert built == ["input", "middle", "output"]
    assert_matches_scan(graph)
