"""Each asking Agent in a run keeps its own approval state, and a run paused before that still resumes.

Real Agents with a scripted model, driven by the CLI HITL driver over a SQLite store.
"""

from __future__ import annotations

import sqlite3
from itertools import pairwise

from lfx.components.input_output import ChatInput, ChatOutput
from lfx.run.hitl import request_id_targets_vertex

from tests.unit.run._pause_flows import QuietAgent, ScriptedAgent, drive, edge, graph_from, node, payload


def _agents_payload(*agent_ids: str) -> dict:
    """Chat Input -> each asking Agent in turn -> Chat Output."""
    chain = ["c_in", *agent_ids, "c_out"]
    nodes = [
        node(ChatInput(_id="c_in", should_store_message=False)),
        *(node(ScriptedAgent(_id=agent_id, tool_policy="ask")) for agent_id in agent_ids),
        node(ChatOutput(_id="c_out", should_store_message=False)),
    ]
    edges = [edge(source, target, "message" if source == "c_in" else "response") for source, target in pairwise(chain)]
    return payload(nodes, edges)


def _side_by_side_payload() -> dict:
    """Chat Input -> an asking Agent and an Agent that answers without a tool, each into its own Chat Output."""
    return payload(
        [
            node(ChatInput(_id="c_in", should_store_message=False)),
            node(ScriptedAgent(_id="agent_a", tool_policy="ask")),
            node(QuietAgent(_id="agent_b", tool_policy="ask")),
            node(ChatOutput(_id="out_a", should_store_message=False)),
            node(ChatOutput(_id="out_b", should_store_message=False)),
        ],
        [
            edge("c_in", "agent_a", "message"),
            edge("c_in", "agent_b", "message"),
            edge("agent_a", "out_a", "response"),
            edge("agent_b", "out_b", "response"),
        ],
    )


async def test_two_asking_agents_each_ask_for_their_own_tool_call(store):
    requests, outputs = await drive(graph_from(_agents_payload("agent_a", "agent_b")), store)

    # Each Agent asks for its own call in turn, and the second one answers from its own tool result.
    assert [
        [agent for agent in ("agent_a", "agent_b") if request_id_targets_vertex(r["request_id"], agent, "job-1")]
        for r in requests
    ] == [["agent_a"], ["agent_b"]]
    assert outputs["c_out"]["message"].get_text() == "done:effect"


async def test_an_agent_that_answers_beside_a_paused_one_keeps_the_pause(store):
    requests, outputs = await drive(graph_from(_side_by_side_payload()), store)

    # The answering Agent finishes after the asking one pauses. Under one key for the run, its finished
    # state replaced the paused Agent's, and the resume found no pending approval to answer.
    assert len(requests) == 1
    assert request_id_targets_vertex(requests[0]["request_id"], "agent_a", "job-1")
    assert outputs["out_a"]["message"].get_text() == "done:effect"
    assert outputs["out_b"]["message"].get_text() == "answered"


async def test_an_agent_paused_under_the_shared_key_resumes(tmp_path, store):
    async def move_to_the_shared_key(_request) -> None:
        # How a run paused before this change stored it: one blob for the whole run, kind "agent".
        with sqlite3.connect(tmp_path / "checkpoints.sqlite") as conn:
            conn.execute("UPDATE checkpoint_blobs SET kind = 'agent' WHERE job_id = 'job-1'")

    requests, outputs = await drive(graph_from(_agents_payload("agent_a")), store, on_pause=move_to_the_shared_key)

    # The resumed Agent found its pending approval: it ran the tool and did not ask again.
    assert len(requests) == 1
    assert outputs["c_out"]["message"].get_text() == "done:effect"
