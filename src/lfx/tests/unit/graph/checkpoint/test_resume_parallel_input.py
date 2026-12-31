"""A parallel input must not release either branch before Human Input replays its decision."""

from types import SimpleNamespace

import pytest
from lfx.graph.checkpoint.resume import compute_resume_layer
from lfx.graph.graph.runnable_vertices_manager import RunnableVerticesManager


@pytest.mark.parametrize("chosen", ["publish", "revise"])
@pytest.mark.parametrize("first", ["figures", "review"])
def test_resume_waits_for_both_inputs(chosen, first):
    branches = ("publish", "revise")
    predecessors = {branch: ["review", "figures"] for branch in branches}
    manager = RunnableVerticesManager()
    manager.build_run_map({key: list(value) for key, value in predecessors.items()}, set(branches))
    # The first build of Human Input requested a pause and released its edges.
    manager.remove_vertex_from_runnables("review")
    manager.ran_at_least_once.add("review")
    graph = SimpleNamespace(
        vertices=[SimpleNamespace(id=name, built=False) for name in ("review", "figures", *branches)],
        run_manager=manager,
        predecessor_map=predecessors,
        checkpoint_restored_built_ids={"review"},
        conditionally_excluded_vertices=set(),
        inactivated_vertices=set(),
        _orphaned_tool_vertex_ids=set,
    )

    # Both the resume driver and the graph can recompute the layer.
    for _ in range(2):
        assert compute_resume_layer(graph) == ["figures", "review"]

    def runnable():
        return [b for b in branches if manager.is_vertex_runnable(b, is_active=b not in graph.inactivated_vertices)]

    for step in (first, "figures" if first == "review" else "review"):
        if step == "review":
            graph.inactivated_vertices.update(set(branches) - {chosen})
        manager.remove_vertex_from_runnables(step)
        if step == first:
            assert runnable() == []
    assert runnable() == [chosen]


async def test_resumed_step_does_not_requeue_a_pending_sibling(monkeypatch):
    from lfx.graph.graph.base import Graph

    graph = Graph(snapshot_history_limit=0)
    graph.resumed_from_checkpoint = True
    graph._prepared = True
    graph.run_manager.build_run_map({"sink": ["figures", "review"]}, {"figures", "review", "sink"})
    graph.extend_run_queue(["figures", "review"])
    vertices = {
        name: SimpleNamespace(
            id=name,
            successors_ids=[] if name == "sink" else ["sink"],
            is_active=lambda: True,
            is_loop=False,
            is_state=False,
            built=False,
        )
        for name in ("figures", "review", "sink")
    }
    built = []

    async def build(*, vertex_id, **_kwargs):
        built.append(vertex_id)
        vertices[vertex_id].built = True
        return SimpleNamespace(vertex=vertices[vertex_id])

    monkeypatch.setattr("lfx.graph.graph.base.get_chat_service", lambda: None)
    monkeypatch.setattr(graph, "get_vertex", vertices.__getitem__)
    monkeypatch.setattr(graph, "build_vertex", build)

    for _ in range(3):
        await graph.astep()

    assert built == ["figures", "review", "sink"]
    assert graph.get_next_in_queue() is None
