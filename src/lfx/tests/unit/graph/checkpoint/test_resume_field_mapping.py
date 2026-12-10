"""Field mappings survive a pause and resume from a durable checkpoint.

The resumed graph is rebuilt from the checkpoint's stored edges, so the mapping
must ride along in the edge data and resolve again against the restored source.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from lfx.graph import Graph
from lfx.graph.checkpoint.store import InMemoryCheckpointStore
from lfx.graph.exceptions import GraphPausedException

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parents[1] / "edge"))
from _field_mapping_components import connect, mapped_graph, mapping
from _static_pauser import StaticPauser

EVENT = {"payload": {"text": "hello", "count": "3"}}


def _graph(store, *, job_id="job-1"):
    graph = mapped_graph(EVENT, [("event_data", "count", mapping("payload", "count"))], prepare=False)
    graph.add_component(StaticPauser(_id="pauser"), "pauser")
    connect(graph, "source", "event_data", "pauser", "input_value", mapping("payload", "text"))
    connect(graph, "pauser", "out", "recorder", "message_text", None)
    graph.prepare()
    graph.session_id = "sess-1"
    graph.set_run_id(job_id)
    graph.job_id = job_id
    graph.checkpointing_enabled = True
    graph.checkpoint_store = store
    return graph


async def test_resumed_run_still_reads_the_mapped_fields():
    store = InMemoryCheckpointStore()
    first = _graph(store)
    with pytest.raises(GraphPausedException):
        await first.process(fallback_to_env_vars=False)
    assert first.get_vertex("pauser").custom_component.input_value == "hello"

    checkpoint = await store.load_by_run_id("job-1")
    stored_edges = json.dumps(checkpoint.flow_payload["edges"], default=str)
    assert '"fieldMapping"' in stored_edges

    resumed = Graph.resume_from_checkpoint(checkpoint, checkpoint_store=store)
    resumed.human_input_decisions = {"pauser:job-1": {"action_id": "approve", "values": {}}}
    resumed.get_vertex("pauser").built = False

    assert sorted(repr(edge) for edge in resumed.edges if edge.field_mapping) == [
        "source -[event_data:payload.count->count]-> recorder",
        "source -[event_data:payload.text->input_value]-> pauser",
    ]
    assert resumed.get_vertex("source").built is True  # not re-run

    await resumed.process(fallback_to_env_vars=False)

    received = resumed.get_vertex("recorder").results["received"].data
    assert received["count"] == 3
    assert received["message_text"] == "approve"
