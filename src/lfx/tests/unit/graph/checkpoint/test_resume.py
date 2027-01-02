"""resume_from_checkpoint mechanics (LE-1440).

The resumed graph must continue from the exact pause point: identity restored,
built vertices NOT re-executed, and the next runnable layer recomputed from
already-built predecessors instead of a full re-sort.
"""

from __future__ import annotations

import pytest
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.graph import Graph
from lfx.graph.checkpoint.resume import resume_graph_with_decision
from lfx.graph.checkpoint.schema import _WIRE_KIND
from lfx.graph.checkpoint.store import InMemoryCheckpointStore


async def _paused_checkpoint(snapshot_history_limit=None):
    chat_input = ChatInput(_id="chat_input", input_value="hello")
    chat_input.set(should_store_message=False)
    chat_output = ChatOutput(_id="chat_output")
    chat_output.set(input_value=chat_input.message_response, should_store_message=False)
    graph = Graph(chat_input, chat_output, snapshot_history_limit=snapshot_history_limit)
    graph.session_id = "sess-1"
    graph.set_run_id()
    graph.checkpointing_enabled = True
    graph.job_id = "job-1"
    await graph.astep()
    return graph, graph.build_checkpoint()


async def test_resume_restores_identity_and_state():
    original, checkpoint = await _paused_checkpoint()
    resumed = Graph.resume_from_checkpoint(checkpoint)
    assert str(resumed.run_id) == str(original.run_id)
    assert resumed.session_id == "sess-1"
    assert resumed.job_id == "job-1"
    assert resumed.resumed_from_checkpoint is True
    assert resumed._call_order == original._call_order
    assert resumed.get_vertex("chat_input").built is True


async def test_resume_restores_source_flow_provenance():
    original, _ = await _paused_checkpoint()
    original.source_flow_id = "source-flow"

    checkpoint = original.build_checkpoint()
    resumed = Graph.resume_from_checkpoint(checkpoint)

    assert checkpoint.source_flow_id == "source-flow"
    assert resumed.source_flow_id == "source-flow"


async def test_resume_recomputes_next_runnable_layer_from_built_predecessors():
    _, checkpoint = await _paused_checkpoint()
    resumed = Graph.resume_from_checkpoint(checkpoint)
    assert resumed.resume_first_layer() == ["chat_output"]


async def test_resume_graph_with_decision_rejects_missing_request_id():
    """A resume with no request_id can't be routed to a paused vertex, so it fails loud.

    The decision map would key on None/"" and match no vertex (silently dropping the human's
    answer), and the vertex-matching startswith() would crash on None. Guard before either.
    """
    _, checkpoint = await _paused_checkpoint()
    store = InMemoryCheckpointStore()
    for bad in (None, ""):
        with pytest.raises(RuntimeError, match="missing request_id"):
            resume_graph_with_decision(checkpoint, store, bad, {"action_id": "approve"})


async def test_resumed_process_completes_without_rerunning_built_vertices():
    _, checkpoint = await _paused_checkpoint()
    store = InMemoryCheckpointStore()
    resumed = Graph.resume_from_checkpoint(checkpoint, checkpoint_store=store)
    # Mutate the restored result: if process() re-ran chat_input the marker
    # would be recomputed back to "hello", proving a re-execution.
    restored_input = resumed.get_vertex("chat_input")
    restored_input.results["message"].text = "hello-restored"
    restored_input.built_object["message"].text = "hello-restored"
    await resumed.process(fallback_to_env_vars=False)
    output_vertex = resumed.get_vertex("chat_output")
    assert output_vertex.built is True
    assert output_vertex.results["message"].text == "hello-restored"
    assert resumed._call_order.count("chat_input") == 1


async def test_resume_restores_vertex_results():
    original, checkpoint = await _paused_checkpoint()
    original_results = original.get_vertex("chat_input").results
    resumed = Graph.resume_from_checkpoint(checkpoint)
    restored_results = resumed.get_vertex("chat_input").results
    assert set(restored_results) == set(original_results)


async def test_resume_keeps_inactivated_branch_stopped():
    from lfx.graph.vertex.base import VertexStates

    graph, _ = await _paused_checkpoint()
    # Simulate a ConditionalRouter having stopped the chat_output branch before the pause.
    graph.inactivated_vertices = {"chat_output"}
    graph.branch_inactivation_sources = {"chat_input": {"chat_output"}}
    graph.get_vertex("chat_output").state = VertexStates.INACTIVE
    checkpoint = graph.build_checkpoint()

    resumed = Graph.resume_from_checkpoint(checkpoint)
    # The inactivated state survives resume and the dead branch is NOT queued to run again.
    assert resumed.inactivated_vertices == {"chat_output"}
    assert resumed.branch_inactivation_sources == {"chat_input": {"chat_output"}}
    assert resumed.get_vertex("chat_output").state == VertexStates.INACTIVE
    assert "chat_output" not in resumed.resume_first_layer()


async def test_resume_does_not_reconsume_restored_built_output_vertex():
    chat_input = ChatInput(_id="chat_input", input_value="hello")
    chat_input.set(should_store_message=False)
    chat_output = ChatOutput(_id="chat_output")
    chat_output.set(input_value=chat_input.message_response, should_store_message=False)
    graph = Graph(chat_input, chat_output)
    graph.set_run_id()
    # Build BOTH vertices so chat_output (which has consume_async_generator) is checkpointed as built.
    await graph.process(fallback_to_env_vars=False)
    checkpoint = graph.build_checkpoint()

    resumed = Graph.resume_from_checkpoint(checkpoint)
    assert "chat_output" in resumed.checkpoint_restored_built_ids
    # Without the guard the output-collection loop re-consumes chat_output's exhausted generator and
    # raises TypeError from stream(); arun must complete cleanly instead of re-consuming it.
    await resumed.arun([{}], fallback_to_env_vars=False)


async def test_resume_flags_only_opaque_dropped_producers():
    _, checkpoint = await _paused_checkpoint()
    # A built producer whose live output (Tool/model) was opaque-dropped is stored with built_object
    # None; one whose output round-tripped keeps a value. Only the former must be flagged for re-run.
    checkpoint.vertex_results["chat_input"].built = True
    checkpoint.vertex_results["chat_input"].built_object = None

    resumed = Graph.resume_from_checkpoint(checkpoint)

    assert "chat_input" in resumed.checkpoint_opaque_dropped_ids
    assert "chat_output" not in resumed.checkpoint_opaque_dropped_ids


async def test_resume_survives_a_checkpoint_whose_built_object_no_longer_validates():
    """A checkpoint written before this fix must still resume.

    An affected install persisted an agent's tool with ``func``/``coroutine`` degraded to their
    repr. Re-validating that payload raises, and raising here strands the run forever -- the only
    escape is a brand-new run. Drop it instead and re-run the vertex, as for an opaque value.
    """
    _, checkpoint = await _paused_checkpoint()
    checkpoint.vertex_results["chat_input"].built = True
    checkpoint.vertex_results["chat_input"].built_object = {
        _WIRE_KIND: "model",
        "module": "lfx.base.tools.component_tool",
        "name": "ComponentStructuredTool",
        "value": {
            "name": "fetch_content",
            "description": "fetch",
            "func": "<function build_output at 0x104f1e5c0>",
            "coroutine": "<function build_output at 0x104f1e660>",
        },
    }

    resumed = Graph.resume_from_checkpoint(checkpoint)

    assert "chat_input" in resumed.checkpoint_opaque_dropped_ids
    assert not isinstance(resumed.get_vertex("chat_input").built_object, str)


async def _three_node_checkpoint():
    """chat_input -> mid -> sink, all three built before the pause."""
    chat_input = ChatInput(_id="chat_input", input_value="hello")
    chat_input.set(should_store_message=False)
    mid = ChatOutput(_id="mid")
    mid.set(input_value=chat_input.message_response, should_store_message=False)
    sink = ChatOutput(_id="sink")
    sink.set(input_value=mid.message_response, should_store_message=False)
    graph = Graph(chat_input, sink)
    graph.set_run_id()
    graph.checkpointing_enabled = True
    await graph.process(fallback_to_env_vars=False)
    return graph, graph.build_checkpoint()


async def test_resume_reruns_dropped_producer_an_unbuilt_consumer_needs():
    """A dropped opaque producer feeding an *unbuilt* downstream consumer must re-run on resume.

    Reproduces the HITL crash: a Tool producer feeding a downstream Agent was built before the pause.
    The Tool can't be checkpointed (opaque → None); left built, _get_result serves that None and the
    re-running Agent binds None as a tool ("Unsupported function / None"). When a consumer will re-run,
    the producer must be un-built so it regenerates a valid output.
    """
    _, checkpoint = await _three_node_checkpoint()
    # mid is the dropped Tool producer; sink is the downstream consumer that still has to run.
    checkpoint.vertex_results["mid"].built = True
    checkpoint.vertex_results["mid"].built_object = None
    checkpoint.vertex_results["sink"].built = False

    resumed = Graph.resume_from_checkpoint(checkpoint)

    assert resumed.get_vertex("mid").built is False


async def test_resume_keeps_dropped_producer_no_live_consumer_reads():
    """A dropped producer whose consumers are all still built is NOT re-run.

    Re-running it would be wasted work and, for a side-effecting producer (an Agent re-bills its LLM
    and re-emits its message), would surface as duplicate outputs on every later resume.
    """
    _, checkpoint = await _three_node_checkpoint()
    # mid dropped, but its only consumer (sink) kept a valid round-tripped output → nothing reads mid.
    checkpoint.vertex_results["mid"].built = True
    checkpoint.vertex_results["mid"].built_object = None
    checkpoint.vertex_results["sink"].built = True

    resumed = Graph.resume_from_checkpoint(checkpoint)

    assert resumed.get_vertex("mid").built is True


async def test_resume_keeps_dropped_input_vertex_built():
    """An input vertex is never re-run, even if its output was opaque-dropped."""
    _, checkpoint = await _paused_checkpoint()
    checkpoint.vertex_results["chat_input"].built = True
    checkpoint.vertex_results["chat_input"].built_object = None

    resumed = Graph.resume_from_checkpoint(checkpoint)

    assert resumed.get_vertex("chat_input").built is True


async def test_resume_restores_cycle_vertices_from_graph():
    _, checkpoint = await _paused_checkpoint()
    resumed = Graph.resume_from_checkpoint(checkpoint)
    # cycle_vertices is dropped by to_dict/from_dict; resume must repopulate it from the rebuilt
    # graph so a looped flow still schedules its loop vertex (here both are empty, but the
    # restored manager must mirror the graph rather than an independently-empty set).
    assert resumed.run_manager.cycle_vertices == set(resumed.cycle_vertices)


_UNRESTORABLE_TOOL_WIRE = {
    _WIRE_KIND: "model",
    "module": "lfx.base.tools.component_tool",
    "name": "ComponentStructuredTool",
    "value": {
        "name": "fetch_content",
        "description": "fetch",
        "func": "<function build_output at 0x104f1e5c0>",
        "coroutine": "<function build_output at 0x104f1e660>",
    },
}


async def test_resume_flags_a_vertex_whose_built_result_no_longer_validates():
    """A failed ``built_result`` restore must flag the vertex, not silently leave it built.

    ``built_result`` is what ``Vertex.get_result`` serves when ``use_result`` is set, so a vertex
    left marked built after a failed restore hands its consumer the None the failure produced --
    the same crash the dropped-``built_object`` path exists to prevent.
    """
    _, checkpoint = await _three_node_checkpoint()
    checkpoint.vertex_results["mid"].built = True
    checkpoint.vertex_results["mid"].built_result = _UNRESTORABLE_TOOL_WIRE
    checkpoint.vertex_results["sink"].built = False

    resumed = Graph.resume_from_checkpoint(checkpoint)

    assert "mid" in resumed.checkpoint_opaque_dropped_ids
    # sink still has to run, so mid must re-run to regenerate the value rather than serve None.
    assert resumed.get_vertex("mid").built is False


async def test_resume_flags_a_vertex_whose_result_no_longer_validates():
    """Same for a per-output ``results`` entry: the drop is a failure, not a restored None."""
    _, checkpoint = await _three_node_checkpoint()
    checkpoint.vertex_results["mid"].built = True
    checkpoint.vertex_results["mid"].results = {"message": _UNRESTORABLE_TOOL_WIRE}
    checkpoint.vertex_results["sink"].built = False

    resumed = Graph.resume_from_checkpoint(checkpoint)

    assert "mid" in resumed.checkpoint_opaque_dropped_ids
    assert resumed.get_vertex("mid").built is False


async def test_resume_keeps_a_legitimately_none_result_restored():
    """A checkpointed None is a value, not a failure: it must not flag the vertex for re-run."""
    _, checkpoint = await _three_node_checkpoint()
    checkpoint.vertex_results["mid"].built = True
    checkpoint.vertex_results["mid"].results = {"message": {_WIRE_KIND: "raw", "value": None}}
    checkpoint.vertex_results["sink"].built = False

    resumed = Graph.resume_from_checkpoint(checkpoint)

    assert "mid" not in resumed.checkpoint_opaque_dropped_ids
    assert resumed.get_vertex("mid").built is True
    assert resumed.get_vertex("mid").results == {"message": None}


@pytest.mark.parametrize("limit", [None, 0, 1, 3])
async def test_resume_snapshot_history_policy_preserves_complete_call_order(limit):
    from unittest.mock import patch

    original, checkpoint = await _paused_checkpoint()
    control = Graph.resume_from_checkpoint(checkpoint)
    await control.process(fallback_to_env_vars=False)
    if limit == 0:
        with patch.object(Graph, "get_snapshot", side_effect=AssertionError("automatic copy")):
            resumed = Graph.resume_from_checkpoint(checkpoint, snapshot_history_limit=limit)
            await resumed.process(fallback_to_env_vars=False)
    else:
        resumed = Graph.resume_from_checkpoint(checkpoint, snapshot_history_limit=limit)
        if limit is not None:
            assert len(resumed._snapshots) <= limit
        await resumed.process(fallback_to_env_vars=False)
    assert resumed.snapshot_history_limit == limit
    assert resumed._call_order == control._call_order
    assert resumed._call_order[: len(original._call_order)] == original._call_order
    assert resumed.get_vertex("chat_output").results == control.get_vertex("chat_output").results
    if limit is not None:
        assert len(resumed._snapshots) <= limit


async def test_disabled_source_checkpoint_and_decision_resume_no_automatic_snapshot():
    from unittest.mock import patch

    with patch.object(Graph, "get_snapshot", side_effect=AssertionError("automatic copy")):
        original, checkpoint = await _paused_checkpoint(snapshot_history_limit=0)
        resumed = resume_graph_with_decision(
            checkpoint,
            InMemoryCheckpointStore(),
            "chat_output:request",
            {"action_id": "approve"},
            snapshot_history_limit=0,
        )
    assert resumed.snapshot_history_limit == 0
    assert resumed._snapshots == original._snapshots == []
    assert resumed._call_order == original._call_order == checkpoint.call_order


@pytest.mark.parametrize("suffix", ["", ":interrupt-1"])
async def test_resume_replays_only_deferred_pause_producers(suffix):
    graph, _ = await _paused_checkpoint()
    await graph.astep()
    assert graph.get_vertex("chat_output").built
    first = {"request_id": f"review:{graph.run_id}"}
    other = {"request_id": f"chat_output:{graph.run_id}{suffix}"}
    graph.request_pause(reason="human_input_required", data=first)
    graph.request_pause(reason="human_input_required", data=other)
    checkpoint = graph.build_checkpoint()

    assert checkpoint.pause_context["data"] == first
    resumed = Graph.resume_from_checkpoint(checkpoint)
    assert resumed.get_vertex("chat_input").built
    assert not resumed.get_vertex("chat_output").built
    assert resumed.resume_first_layer() == ["chat_output"]
