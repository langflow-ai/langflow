"""Graph pause/checkpoint mechanics (LE-1440).

Real ChatInput→ChatOutput graphs (no mocks): the probe is an injected seam by
design, so supplying a scripted probe is legitimate test input.
"""

from __future__ import annotations

import asyncio
import re

import pytest
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.graph import Graph
from lfx.graph.checkpoint.store import InMemoryCheckpointStore
from lfx.graph.exceptions import (
    PAUSING_VERTEX_HITL_UNSUPPORTED,
    GraphPausedException,
    NestedHITLUnsupportedError,
    PauseConflictError,
)


def _graph(store=None, probe=None, job_id="job-1") -> Graph:
    chat_input = ChatInput(_id="chat_input")
    chat_input.set(should_store_message=False)
    chat_output = ChatOutput(input_value="test", _id="chat_output")
    chat_output.set(sender_name=chat_input.message_response)
    graph = Graph(chat_input, chat_output)
    graph.session_id = "sess-1"
    graph.set_run_id()
    if store is not None:
        graph.checkpointing_enabled = True
        graph.checkpoint_store = store
    if probe is not None:
        graph.pause_probe = probe
    graph.job_id = job_id
    return graph


async def test_process_raises_graph_paused_when_probe_says_pause():
    store = InMemoryCheckpointStore()

    async def probe(_job_id: str) -> str:
        return "pause"

    graph = _graph(store=store, probe=probe)
    with pytest.raises(GraphPausedException) as excinfo:
        await graph.process(fallback_to_env_vars=False)

    checkpoint = await store.load(excinfo.value.checkpoint_id)
    assert checkpoint is not None
    assert checkpoint.run_id == str(graph.run_id)
    assert checkpoint.job_id == "job-1"
    by_run = await store.load_by_run_id(str(graph.run_id))
    assert by_run is not None
    assert by_run.checkpoint_id == checkpoint.checkpoint_id


async def test_standalone_default_probe_never_pauses():
    store = InMemoryCheckpointStore()
    graph = _graph(store=store, probe=None)
    result = await graph.process(fallback_to_env_vars=False)
    assert result is graph
    assert graph.pause_requested is False


async def test_probe_cancel_raises_cancelled_error():
    async def probe(_job_id: str) -> str:
        return "cancel"

    graph = _graph(store=InMemoryCheckpointStore(), probe=probe)
    with pytest.raises(asyncio.CancelledError):
        await graph.process(fallback_to_env_vars=False)


async def test_checkpointing_disabled_ignores_pause_request():
    graph = _graph(store=None, probe=None)
    graph.request_pause(reason="human_input_required")
    result = await graph.process(fallback_to_env_vars=False)
    assert result is graph


async def test_request_pause_sets_flag_and_info():
    graph = _graph(store=InMemoryCheckpointStore())
    graph.request_pause(reason="human_input_required", data={"options": ["a"]})
    assert graph.pause_requested is True
    assert graph.pause_info == {"reason": "human_input_required", "data": {"options": ["a"]}}


def test_a_second_decision_while_one_is_pending_is_refused():
    graph = _graph(store=InMemoryCheckpointStore())
    graph.request_pause(reason="human_input_required", data={"request_id": "first:run"})

    with pytest.raises(PauseConflictError, match="asked for a decision at the same time"):
        graph.request_pause(reason="human_input_required", data={"request_id": "second:run"})
    assert graph.pause_info["data"]["request_id"] == "first:run"


def test_a_graph_that_carries_one_vertexs_decision_refuses_any_other():
    graph = _graph(store=InMemoryCheckpointStore())
    graph.pausing_vertex_id = "loop"

    with pytest.raises(NestedHITLUnsupportedError, match=re.escape(PAUSING_VERTEX_HITL_UNSUPPORTED)):
        graph.request_pause(reason="human_input_required", data={"request_id": f"other:{graph.run_id}"})
    assert not graph.pause_requested

    graph.request_pause(reason="human_input_required", data={"request_id": f"loop:{graph.run_id}:nested:0:asks"})
    assert graph.pause_requested


async def test_a_refused_second_decision_fails_the_next_pause_boundary_without_a_checkpoint():
    store = InMemoryCheckpointStore()
    graph = _graph(store=store)
    graph.request_pause(reason="human_input_required", data={"request_id": "first:run"})
    with pytest.raises(PauseConflictError):
        graph.request_pause(reason="human_input_required", data={"request_id": "second:run"})

    # A driver that turned the refusal into an error output must not pause on the first decision.
    with pytest.raises(PauseConflictError, match="asked for a decision at the same time"):
        await graph.check_and_handle_pause()
    assert await store.load_by_run_id(graph.run_id) is None


async def test_an_operator_pause_keeps_the_pending_decision():
    async def probe(_job_id):
        return "pause"

    graph = _graph(store=InMemoryCheckpointStore(), probe=probe)
    graph.request_pause(reason="human_input_required", data={"request_id": "hitl:run"})

    with pytest.raises(GraphPausedException) as caught:
        await graph.check_and_handle_pause()
    assert caught.value.reason == "human_input_required"
    assert caught.value.data == {"request_id": "hitl:run"}


async def test_checkpoint_builder_degrades_opaque_built_object_to_none():
    store = InMemoryCheckpointStore()
    graph = _graph(store=store)
    await graph.process(fallback_to_env_vars=False)

    class OpaqueHandle:
        pass

    vertex = graph.get_vertex("chat_input")
    vertex.built = True
    vertex.built_object = OpaqueHandle()
    # An opaque built_object must NOT hard-raise — that escapes as TypeError, bypasses the pause path
    # and finalizes the run FAILED. It degrades to None so the checkpoint still saves (resume
    # re-derives it from the rebuilt node).
    checkpoint = graph.build_checkpoint()
    assert checkpoint.vertex_results["chat_input"].built_object is None


async def test_checkpoint_builder_degrades_dict_with_opaque_member_to_none():
    store = InMemoryCheckpointStore()
    graph = _graph(store=store)
    await graph.process(fallback_to_env_vars=False)

    class OpaqueHandle:
        pass

    # built_object is usually a dict of outputs; an opaque member must not corrupt it to {'x': None} —
    # the whole built_object degrades to None instead.
    vertex = graph.get_vertex("chat_input")
    vertex.built = True
    vertex.built_object = {"dataframe": OpaqueHandle(), "count": 3}
    checkpoint = graph.build_checkpoint()
    assert checkpoint.vertex_results["chat_input"].built_object is None


async def test_checkpoint_captures_execution_state_after_partial_run():
    store = InMemoryCheckpointStore()
    graph = _graph(store=store)
    await graph.astep()
    checkpoint = graph.build_checkpoint()
    assert "chat_input" in checkpoint.call_order
    assert checkpoint.vertex_results["chat_input"].built is True
    assert checkpoint.flow_payload
    assert checkpoint.session_id == "sess-1"
