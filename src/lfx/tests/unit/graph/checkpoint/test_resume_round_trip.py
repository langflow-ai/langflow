"""End-to-end graph resume round-trip (LE-1449 / LE-1446 mechanics).

A real ChatInput -> StaticPauser -> ChatOutput graph: first run suspends with a
node_input request and a durable checkpoint; resume hydrates the checkpoint,
injects the decision, un-builds the paused node, and runs to completion without
re-executing already-built vertices. This proves the exact resume-from-checkpoint
+ inject + un-build sequence that build.py's resume branch performs.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from lfx.components.flow_controls.conditional_router import ConditionalRouterComponent
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.custom import Component
from lfx.graph import Graph
from lfx.graph.checkpoint.schema import GraphCheckpoint
from lfx.graph.checkpoint.store import InMemoryCheckpointStore
from lfx.graph.exceptions import GraphPausedException
from lfx.io import HandleInput, Output
from lfx.schema.message import Message

sys.path.insert(0, str(Path(__file__).parent))
from _static_pauser import StaticPauser


def _graph(store, *, job_id="job-1"):
    chat_input = ChatInput(_id="chat_input", input_value="hello")
    chat_input.set(should_store_message=False)
    pauser = StaticPauser(_id="pauser")
    pauser.set(input_value=chat_input.message_response)
    chat_output = ChatOutput(_id="chat_output")
    chat_output.set(input_value=pauser.run_it, should_store_message=False)
    graph = Graph(chat_input, chat_output)
    graph.session_id = "sess-1"
    graph.set_run_id(job_id)
    graph.job_id = job_id
    graph.checkpointing_enabled = True
    graph.checkpoint_store = store
    return graph


async def test_first_run_suspends_with_durable_checkpoint():
    store = InMemoryCheckpointStore()
    graph = _graph(store)

    with pytest.raises(GraphPausedException) as excinfo:
        await graph.process(fallback_to_env_vars=False)

    assert excinfo.value.reason == "human_input_required"
    assert excinfo.value.data["request_id"] == "pauser:job-1"
    assert graph.get_vertex("chat_input").built is True
    assert graph.get_vertex("chat_output").built is False
    assert await store.load_by_run_id("job-1") is not None


async def test_resume_injects_decision_runs_to_completion_without_reexec():
    store = InMemoryCheckpointStore()
    first = _graph(store)
    with pytest.raises(GraphPausedException):
        await first.process(fallback_to_env_vars=False)

    # The build.py resume branch performs exactly these four steps:
    checkpoint = await store.load_by_run_id("job-1")
    resumed = Graph.resume_from_checkpoint(checkpoint, checkpoint_store=store)
    resumed.human_input_decisions = {"pauser:job-1": {"action_id": "approve", "values": {}}}
    resumed.get_vertex("pauser").built = False

    assert resumed.resume_first_layer() == ["pauser"]
    assert resumed.get_vertex("chat_input").built is True  # not re-run

    await resumed.process(fallback_to_env_vars=False)

    assert resumed.get_vertex("pauser").built is True
    assert resumed.get_vertex("chat_output").built is True
    pauser_result = resumed.get_vertex("pauser").results
    assert pauser_result["out"].text == "approve"  # the injected decision flowed downstream


async def test_resume_without_decision_suspends_again():
    store = InMemoryCheckpointStore()
    first = _graph(store)
    with pytest.raises(GraphPausedException):
        await first.process(fallback_to_env_vars=False)

    checkpoint = await store.load_by_run_id("job-1")
    resumed = Graph.resume_from_checkpoint(checkpoint, checkpoint_store=store)
    resumed.get_vertex("pauser").built = False  # re-run, but no decision injected

    with pytest.raises(GraphPausedException):
        await resumed.process(fallback_to_env_vars=False)


async def test_resume_restores_user_id_from_checkpoint():
    """A durable run must resume under the identity that started it.

    The checkpoint is written mid-run (user_id already stamped by the initial build), so
    resume must restore graph.user_id too. Without it, a component that reads self.user_id
    on resume — e.g. an A2A Agent tool listing in-project agents under HITL tool-approval —
    resolves it to None via the graph.user_id fallback, and str(None) == "None" is then
    parsed as a UUID: "badly formed hexadecimal UUID string".
    """
    store = InMemoryCheckpointStore()
    first = _graph(store)
    first.user_id = "f7bee55e-6daa-4d9d-916a-2f8783e02ed8"
    with pytest.raises(GraphPausedException):
        await first.process(fallback_to_env_vars=False)

    checkpoint = await store.load_by_run_id("job-1")
    resumed = Graph.resume_from_checkpoint(checkpoint, checkpoint_store=store)

    # Root cause: the resumed graph must carry the original identity.
    assert resumed.user_id == "f7bee55e-6daa-4d9d-916a-2f8783e02ed8"
    # Exact A2A failure mechanism: the component's user_id property falls back to
    # graph.user_id, so a restored component (its own _user_id lost) must still resolve it.
    pauser_component = resumed.get_vertex("pauser").custom_component
    assert pauser_component.user_id == "f7bee55e-6daa-4d9d-916a-2f8783e02ed8"


async def test_resume_reapplies_user_id_to_restored_component():
    """A checkpoint-restored component loses _user_id; the build re-applies it on resume.

    Without this, load_from_db fields (e.g. an Agent's API key global variable) raise
    'User id is not set' when the paused vertex re-runs.
    """
    store = InMemoryCheckpointStore()
    first = _graph(store)
    with pytest.raises(GraphPausedException):
        await first.process(fallback_to_env_vars=False)

    checkpoint = await store.load_by_run_id("job-1")
    resumed = Graph.resume_from_checkpoint(checkpoint, checkpoint_store=store)
    resumed.human_input_decisions = {"pauser:job-1": {"action_id": "approve", "values": {}}}
    paused = resumed.get_vertex("pauser")
    paused.built = False
    paused.custom_component._user_id = None  # restored component starts without a user
    resumed.user_id = "user-123"

    await resumed.process(fallback_to_env_vars=False)

    assert paused.custom_component._user_id == "user-123"
    assert resumed.get_vertex("chat_output").built is True


class _Collector(Component):
    name = "Collector"
    inputs = [HandleInput(name="items", display_name="Items", input_types=["Message"], is_list=True)]
    outputs = [Output(display_name="Out", name="out", method="collect")]

    def collect(self) -> Message:
        return Message(text="|".join(item.text for item in self.items))


def _graph_with_an_output_not_taken(store) -> Graph:
    """An If-Else that takes False, and a pauser, both connected straight to one list input."""
    router = ConditionalRouterComponent(_id="router")
    router.set(input_text="routed", operator="equals", match_text="other")
    pauser = StaticPauser(_id="pauser")
    pauser.set(input_value=router.false_response)
    collector = _Collector(_id="collector")
    collector.set(items=[router.true_response, pauser.run_it])
    graph = Graph(router, collector)
    graph.session_id = "sess-1"
    graph.set_run_id("job-1")
    graph.job_id = "job-1"
    graph.checkpointing_enabled = True
    graph.checkpoint_store = store
    return graph


async def test_resume_still_leaves_out_the_blank_message_of_an_output_the_router_did_not_take():
    store = InMemoryCheckpointStore()
    with pytest.raises(GraphPausedException):
        await _graph_with_an_output_not_taken(store).process(fallback_to_env_vars=False)
    saved = (await store.load_by_run_id("job-1")).model_dump_json()

    resumed = Graph.resume_from_checkpoint(GraphCheckpoint.model_validate_json(saved), checkpoint_store=store)
    resumed.human_input_decisions = {"pauser:job-1": {"action_id": "approve", "values": {}}}
    resumed.get_vertex("pauser").built = False
    await resumed.process(fallback_to_env_vars=False)

    assert resumed.get_vertex("collector").results["out"].text == "approve"


async def test_context_survives_checkpoint_roundtrip():
    from lfx.graph.checkpoint.resume import resume_graph_with_decision
    from lfx.schema.data import Data

    store = InMemoryCheckpointStore()
    graph = _graph(store)
    graph.context["order"] = Data(data={"total": 250})
    graph.context["request_variables"] = {"test": "transient-value"}
    graph.context["no_env_fallback"] = True
    graph.context["temporary"] = {"handle": object()}
    graph.context["cycle"] = cycle = []
    cycle.append(cycle)
    with pytest.raises(GraphPausedException):
        await graph.process(fallback_to_env_vars=False)
    saved = await store.load_by_run_id("job-1")
    assert "transient-value" not in saved.model_dump_json()
    checkpoint = GraphCheckpoint.model_validate_json(saved.model_dump_json())
    assert set(checkpoint.graph_context) == {"order"}
    checkpoint.graph_context["obsolete"] = {"__lfx_ser__": "unknown"}
    checkpoint.graph_context["request_variables"] = {"__lfx_ser__": "raw", "value": {"test": "ignored"}}
    resumed = resume_graph_with_decision(checkpoint, store, "pauser:job-1", {"action_id": "approve", "values": {}})
    assert resumed.context.get("order") == graph.context["order"]
    assert "obsolete" not in resumed.context
    assert "request_variables" not in resumed.context
    legacy = GraphCheckpoint.model_validate(saved.model_dump(exclude={"graph_context"}))
    assert not Graph.resume_from_checkpoint(legacy, checkpoint_store=store).context


async def test_loop_completion_requires_restorable_results():
    from lfx.components.flow_controls.loop import LoopComponent
    from lfx.graph.checkpoint.builder import build_checkpoint
    from lfx.schema.data import Data

    store = InMemoryCheckpointStore()
    graph = _graph(store)
    with pytest.raises(GraphPausedException):
        await graph.process(fallback_to_env_vars=False)
    graph.add_component(LoopComponent(_id="loop"))
    graph.context.update(loop_initialized=True, loop_data=[object()])
    graph.context.update(loop_iterated=True, loop_aggregated=[Data(data={"handle": object()})])
    graph.context["survey_iterated"] = True
    saved = build_checkpoint(graph)
    assert "loop_initialized" not in saved.graph_context
    assert "loop_aggregated" not in saved.graph_context
    assert "loop_iterated" not in saved.graph_context
    assert "survey_iterated" in saved.graph_context

    graph.context["loop_aggregated"] = []
    saved = GraphCheckpoint.model_validate_json(build_checkpoint(graph).model_dump_json())
    resumed = Graph.resume_from_checkpoint(saved, checkpoint_store=store)
    assert resumed.context["loop_iterated"] is True
    assert resumed.context["loop_aggregated"] == []

    saved.graph_context["loop_aggregated"] = {"__lfx_ser__": "unknown"}
    resumed = Graph.resume_from_checkpoint(saved, checkpoint_store=store)
    assert "loop_iterated" not in resumed.context
