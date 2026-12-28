"""Message History reads from an external chat memory, such as Redis Chat Memory."""

from collections.abc import Sequence

import pytest
from langchain_core.chat_history import BaseChatMessageHistory
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from lfx.components.models_and_agents.memory import MemoryComponent


class _ExternalMemory(BaseChatMessageHistory):
    def __init__(self, messages: Sequence[BaseMessage]) -> None:
        self.messages = list(messages)

    def add_messages(self, messages: Sequence[BaseMessage]) -> None:
        self.messages.extend(messages)

    def clear(self) -> None:
        self.messages = []


@pytest.mark.parametrize(
    ("sender_type", "expected"),
    [
        ("Machine and User", "User: hi\nAI: hello\nUser: how are you?"),
        ("User", "User: hi\nUser: how are you?"),
        ("Machine", "AI: hello"),
    ],
)
async def test_retrieve_filters_external_memory_by_sender_type(sender_type, expected):
    external_memory = _ExternalMemory(
        [HumanMessage(content="hi"), AIMessage(content="hello"), HumanMessage(content="how are you?")]
    )
    component = MemoryComponent().set(memory=external_memory, session_id="session", sender_type=sender_type)

    result = await component.retrieve_messages_as_text()

    assert result.text == expected
