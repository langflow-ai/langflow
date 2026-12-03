import pickle

from lfx.components.input_output import ChatInput, ChatOutput
from lfx.graph.edge.base import Edge
from lfx.graph.graph.base import Graph


def _full_scan(graph: Graph, vertex_id: str, *, is_target: bool | None = None, is_source: bool | None = None):
    return [
        edge
        for edge in graph.edges
        if (edge.source_id == vertex_id and is_source is not False)
        or (edge.target_id == vertex_id and is_target is not False)
    ]


def _make_fake_edge(source_id: str, target_id: str) -> Edge:
    edge = Edge.__new__(Edge)
    edge.source_id = source_id
    edge.target_id = target_id
    return edge


def _assert_matches_scan(graph: Graph, vertex_ids: list[str]) -> None:
    combos = [
        (None, None),
        (True, True),
        (False, None),
        (None, False),
        (False, False),
    ]
    for vid in [*vertex_ids, "nonexistent-vertex"]:
        for is_source, is_target in combos:
            actual = graph.get_vertex_edges(vid, is_source=is_source, is_target=is_target)
            expected = _full_scan(graph, vid, is_source=is_source, is_target=is_target)
            assert actual == expected
            for a, e in zip(actual, expected, strict=True):
                assert a is e
            # Must return a fresh list per call
            actual_again = graph.get_vertex_edges(vid, is_source=is_source, is_target=is_target)
            assert actual_again is not actual


def test_get_vertex_edges_matches_scan_and_returns_fresh_list():
    graph = Graph()
    e1 = _make_fake_edge("a", "b")
    e2 = _make_fake_edge("b", "c")
    e3 = _make_fake_edge("a", "c")
    e_self = _make_fake_edge("b", "b")
    graph.edges = [e1, e2, e3, e_self]

    _assert_matches_scan(graph, ["a", "b", "c"])

    # Mutating returned list must not corrupt the index
    returned = graph.get_vertex_edges("a")
    returned.append(_make_fake_edge("x", "y"))
    returned.clear()
    _assert_matches_scan(graph, ["a", "b", "c"])


def test_edge_index_invalidates_on_mutations_and_endpoint_rebind():
    graph = Graph()
    e1 = _make_fake_edge("a", "b")
    e2 = _make_fake_edge("b", "c")
    e3 = _make_fake_edge("c", "d")
    graph.edges = [e1, e2]
    _assert_matches_scan(graph, ["a", "b", "c", "d"])

    # In-place append
    graph.edges.append(e3)
    _assert_matches_scan(graph, ["a", "b", "c", "d"])

    # Same-length in-place replacement
    e_alt = _make_fake_edge("a", "d")
    graph.edges[2] = e_alt
    _assert_matches_scan(graph, ["a", "b", "c", "d"])

    # Same-length in-place reverse
    graph.edges.reverse()
    _assert_matches_scan(graph, ["a", "b", "c", "d"])

    # In-place remove
    graph.edges.remove(e_alt)
    _assert_matches_scan(graph, ["a", "b", "c", "d"])

    # Rebinding Edge.source_id / Edge.target_id after index build
    e1.source_id = "d"
    _assert_matches_scan(graph, ["a", "b", "c", "d"])
    e2.target_id = "a"
    _assert_matches_scan(graph, ["a", "b", "c", "d"])

    # Direct assignment of graph.edges
    graph.edges = [_make_fake_edge("x", "y")]
    _assert_matches_scan(graph, ["a", "b", "c", "d", "x", "y"])


def test_edge_index_invalidates_on_partial_extend_failure():
    import pytest

    graph = Graph()
    graph.edges = [_make_fake_edge("a", "b")]
    _assert_matches_scan(graph, ["a", "b", "c"])

    def failing_iter():
        yield _make_fake_edge("b", "c")
        msg = "boom"
        raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="boom"):
        graph.edges.extend(failing_iter())

    _assert_matches_scan(graph, ["a", "b", "c"])


def test_edge_index_builds_once_across_all_vertices(monkeypatch):
    graph = Graph()
    edges = [_make_fake_edge(f"v{i}", f"v{i + 1}") for i in range(50)]
    graph.edges = edges

    # Warm once, then verify subsequent lookups don't rebuild by counting _get_edge_index rebuilds
    build_calls = 0
    orig_get_index = Graph._get_edge_index

    def counting_get_index(self):
        nonlocal build_calls
        was_none = self._edge_index is None
        res = orig_get_index(self)
        if was_none:
            build_calls += 1
        return res

    monkeypatch.setattr(Graph, "_get_edge_index", counting_get_index)

    for i in range(51):
        res = graph.get_vertex_edges(f"v{i}")
        assert res == _full_scan(graph, f"v{i}")
    assert build_calls == 1


async def test_edge_index_lifecycle_with_real_graph_operations():
    chat_input = ChatInput(_id="chat_input")
    chat_output = ChatOutput(input_value="hello", _id="chat_output")
    chat_output.set(sender_name=chat_input.message_response)
    graph = Graph(chat_input, chat_output, flow_id="edge-index-flow")

    vids = [v.id for v in graph.vertices]
    _assert_matches_scan(graph, vids)
    for v in graph.vertices:
        assert v.edges == _full_scan(graph, v.id)

    # __getstate__ must not serialize _edge_index and pickle round-trip must work
    state = graph.__getstate__()
    assert "_edge_index" not in state
    assert type(state["edges"]) is list
    restored = pickle.loads(pickle.dumps(graph))  # noqa: S301
    _assert_matches_scan(restored, vids)

    # initialize() / prepare()
    graph.initialize()
    _assert_matches_scan(graph, vids)

    # copy_for_run()
    copied = graph.copy_for_run(user_id=None)
    _assert_matches_scan(copied, [v.id for v in copied.vertices])

    # create_subgraph()
    async with graph.create_subgraph(set(vids)) as subgraph:
        _assert_matches_scan(subgraph, [v.id for v in subgraph.vertices])

    # remove_vertex()
    graph.remove_vertex("chat_input")
    _assert_matches_scan(graph, vids)
