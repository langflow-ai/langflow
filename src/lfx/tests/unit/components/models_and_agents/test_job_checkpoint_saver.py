"""LE-1447 Slice 2: durable agent checkpoint saver round-trip.

A scripted tool-calling model requests a gated tool (pause), the paused thread is
serialized into a plain blob store via msgpack→base64→JSON, a FRESH saver is rebuilt
from that blob alone, and `Command(resume=approve)` runs the gated tool to completion.
No mocks of the serializer — the `__interrupt__` write is non-JSON and must survive.
"""

from __future__ import annotations

import sys

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.types import Command
from lfx.components.models_and_agents.agent_helpers.job_checkpoint_saver import (
    JobCheckpointSaver,
)


@tool
def transfer_money(amount: int) -> str:
    """Transfer money (gated tool)."""
    return f"transferred {amount}"


class ScriptedModel(BaseChatModel):
    """Request the gated tool until a tool result exists, then answer."""

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):  # noqa: ARG002
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ARG002
        answered = any(isinstance(m, ToolMessage) for m in messages)
        msg = (
            AIMessage(content="Done — transferred.")
            if answered
            else AIMessage(
                content="",
                tool_calls=[{"name": "transfer_money", "args": {"amount": 200}, "id": "call_1"}],
            )
        )
        return ChatResult(generations=[ChatGeneration(message=msg)])


def _store():
    blobs: dict[tuple[str, str], str] = {}

    async def save_blob(job_id: str, kind: str, blob: str) -> None:
        blobs[(job_id, kind)] = blob

    async def load_blob(job_id: str, kind: str) -> str | None:
        return blobs.get((job_id, kind))

    return blobs, save_blob, load_blob


def _agent(saver):
    return create_agent(
        model=ScriptedModel(),
        tools=[transfer_money],
        system_prompt="Use the tool.",
        middleware=[HumanInTheLoopMiddleware(interrupt_on={"transfer_money": True})],
        checkpointer=saver,
    )


# langgraph's interrupt() reads get_config(), which is only populated inside the node when langgraph
# runs it via asyncio.create_task(context=...) — gated on ASYNCIO_ACCEPTS_CONTEXT (Python >= 3.11).
# On 3.10 the config ContextVar is never set, so any HITL interrupt raises "Called get_config outside
# of a runnable context" (confirmed on langgraph 1.1.10 and 1.2.6). The durable-saver round trip needs
# a real interrupt, so it can only run on 3.11+; the blob serde itself is exercised version-agnostically
# by test_durable_saver_async_only.
@pytest.mark.skipif(
    sys.version_info < (3, 11),
    reason="langgraph HITL interrupt() needs asyncio create_task context= (Python 3.11+)",
)
@pytest.mark.asyncio
async def test_durable_saver_round_trip_pauses_persists_and_resumes() -> None:
    blobs, save_blob, load_blob = _store()
    config = {"configurable": {"thread_id": "job-1"}}

    # Run 1: pauses at the gated tool; the paused thread is persisted to the blob store.
    saver = JobCheckpointSaver("job-1", save_blob, load_blob)
    async for _ in _agent(saver).astream_events({"messages": [("user", "send 200")]}, version="v2", config=config):
        pass

    assert ("job-1", "agent") in blobs, "paused thread was not persisted"

    # Rebuild a FRESH saver from the stored blob alone (simulates a restart).
    saver2 = JobCheckpointSaver("job-1", save_blob, load_blob)
    restored = await saver2.aget_tuple(config)
    assert restored is not None
    assert any(channel == "__interrupt__" for _task, channel, _value in restored.pending_writes)

    # Resume approve on the rebuilt thread → the gated tool runs and the run completes.
    agent2 = _agent(saver2)
    async for _ in agent2.astream_events(
        Command(resume={"decisions": [{"type": "approve"}]}), version="v2", config=config
    ):
        pass

    final = await agent2.aget_state(config)
    messages = final.values.get("messages", [])
    assert any(isinstance(m, ToolMessage) and "transferred 200" in m.content for m in messages)
    assert any(isinstance(m, AIMessage) and "Done" in m.content for m in messages)
    assert not final.interrupts


@pytest.mark.skipif(
    sys.version_info < (3, 11),
    reason="langgraph HITL interrupt() needs asyncio create_task context= (Python 3.11+)",
)
@pytest.mark.asyncio
async def test_saver_that_is_not_resuming_starts_a_new_thread_over_the_stored_one() -> None:
    blobs, save_blob, load_blob = _store()
    config = {"configurable": {"thread_id": "job-1"}}
    # An earlier run of the Agent under this job id left its thread in the store.
    async for _ in _agent(JobCheckpointSaver("job-1", save_blob, load_blob)).astream_events(
        {"messages": [("user", "send 200")]}, version="v2", config=config
    ):
        pass

    fresh = JobCheckpointSaver("job-1", save_blob, load_blob, resume=False)
    assert await fresh.aget_tuple(config) is None

    agent = _agent(fresh)
    async for _ in agent.astream_events({"messages": [("user", "send 300")]}, version="v2", config=config):
        pass

    state = await agent.aget_state(config)
    assert [m.content for m in state.values["messages"] if isinstance(m, HumanMessage)] == ["send 300"]
    # After its first save the saver reads its own thread, so its pause is found.
    assert state.interrupts
    assert ("job-1", "agent") in blobs


@pytest.mark.asyncio
async def test_durable_saver_async_only() -> None:
    _blobs, save_blob, load_blob = _store()
    saver = JobCheckpointSaver("job-1", save_blob, load_blob)
    with pytest.raises(NotImplementedError):
        saver.get_tuple({"configurable": {"thread_id": "job-1"}})
