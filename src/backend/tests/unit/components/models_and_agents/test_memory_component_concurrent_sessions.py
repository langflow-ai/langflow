"""Regression tests for issue #17505.

Two ``MemoryComponent`` readers sharing one external memory instance must not
return each other's session messages when they run concurrently. External
memories carry ``session_id`` as mutable instance state, so the component
must scope a per-call copy instead of mutating the shared instance before
awaiting ``aget_messages``.
"""

import asyncio

from langchain_core.messages import AIMessage
from lfx.components.models_and_agents.memory import MemoryComponent


class _SharedExternalMemory:
    """Minimal external memory whose target session is mutable instance state.

    ``aget_messages`` reads ``self.session_id`` only after an await point,
    mirroring a Redis-backed history resolving its key inside the async call.
    """

    def __init__(self) -> None:
        self.session_id = ""
        self.context_id = ""
        self.store: dict[str, list[AIMessage]] = {
            "planner-session": [AIMessage(content="PLANNER-CODE: MAPLE-18")],
            "billing-session": [AIMessage(content="BILLING-CODE: INVOICE-77")],
        }

    async def aget_messages(self) -> list[AIMessage]:
        await asyncio.sleep(0.01)
        return list(self.store.get(self.session_id, []))

    async def aadd_messages(self, messages: list[AIMessage]) -> None:
        await asyncio.sleep(0.01)
        self.store.setdefault(self.session_id, []).extend(messages)


def _reader(memory: _SharedExternalMemory, session_id: str) -> MemoryComponent:
    component = MemoryComponent()
    component.set(
        mode="Retrieve",
        memory=memory,
        session_id=session_id,
        sender_type="Machine and User",
        n_messages=10,
        order="Ascending",
    )
    return component


async def test_concurrent_retrieve_keeps_sessions_isolated():
    memory = _SharedExternalMemory()
    planner = _reader(memory, "planner-session")
    billing = _reader(memory, "billing-session")

    planner_rows, billing_rows = await asyncio.gather(
        planner.retrieve_messages(),
        billing.retrieve_messages(),
    )

    assert [row.text for row in planner_rows] == ["PLANNER-CODE: MAPLE-18"]
    assert [row.text for row in billing_rows] == ["BILLING-CODE: INVOICE-77"]
    # The shared instance itself is never re-scoped by a reader.
    assert memory.session_id == ""


def _writer(memory: _SharedExternalMemory, session_id: str, text: str) -> MemoryComponent:
    component = MemoryComponent()
    component.set(mode="Store", memory=memory, session_id=session_id, message=text)
    return component


async def test_concurrent_store_keeps_sessions_isolated():
    memory = _SharedExternalMemory()
    memory.store = {}
    planner = _writer(memory, "planner-session", "PLANNER-CODE: MAPLE-18")
    billing = _writer(memory, "billing-session", "BILLING-CODE: INVOICE-77")

    await asyncio.gather(planner.store_message(), billing.store_message())

    assert [row.content for row in memory.store["planner-session"]] == ["PLANNER-CODE: MAPLE-18"]
    assert [row.content for row in memory.store["billing-session"]] == ["BILLING-CODE: INVOICE-77"]
    assert memory.session_id == ""
