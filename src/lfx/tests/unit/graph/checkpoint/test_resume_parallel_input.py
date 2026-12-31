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
