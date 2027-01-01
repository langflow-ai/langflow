"""get_memory_data must keep `n_messages` of history when the current input is stored.

Regression tests for issue #17390: the chat input stores the message before the
agent runs, so the fetched window used to be filled by the current question and
`n_messages=1` returned no previous message at all.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from lfx.components.models_and_agents import AgentComponent
from lfx.schema.message import Message


def _message(text: str, *, sender: str = "User", id: str | None = None) -> Message:  # noqa: A002
    message = Message(text=text, sender=sender, sender_name=sender)
    message.id = id
    return message


class _FakeChatHistory:
    """Mimics aget_agent_chat_history: returns the last n_messages in ASC order."""

    def __init__(self, history: list[Message]):
        self.history = history
        self.calls: list[int | None] = []

    async def __call__(self, *, n_messages=None, **_kwargs):
        self.calls.append(n_messages)
        if n_messages == 0:
            return []
        if n_messages is None:
            return list(self.history)
        return self.history[-n_messages:]


def _component(input_value, n_messages=None) -> AgentComponent:
    component = AgentComponent()
    component.input_value = input_value
    component.n_messages = n_messages
    component.context_id = None
    component._vertex = SimpleNamespace(
        graph=SimpleNamespace(session_id="session-1", flow_id=None, user_id=None)
    )
    return component


@pytest.mark.asyncio
async def test_n_messages_one_returns_the_previous_message_when_input_is_stored():
    previous = _message("the launch code is BLUE-ORCHID-731", sender="Machine")
    question = _message("What is the launch code?", id="input-1")
    helper = _FakeChatHistory([previous, question])
    component = _component(question, 1)

    with patch("lfx.components.models_and_agents.agent.aget_agent_chat_history", helper):
        history = await component.get_memory_data()

    assert history == [previous]
    assert helper.calls == [2]


@pytest.mark.asyncio
async def test_limit_is_applied_after_excluding_the_stored_input():
    first = _message("first")
    second = _message("second")
    question = _message("third", id="input-1")
    helper = _FakeChatHistory([first, second, question])
    component = _component(question, 2)

    with patch("lfx.components.models_and_agents.agent.aget_agent_chat_history", helper):
        history = await component.get_memory_data()

    assert history == [first, second]
    assert helper.calls == [3]


@pytest.mark.asyncio
async def test_input_not_stored_returns_the_last_n_messages():
    first = _message("first")
    second = _message("second")
    question = _message("new question", id="input-1")
    helper = _FakeChatHistory([first, second])
    component = _component(question, 1)

    with patch("lfx.components.models_and_agents.agent.aget_agent_chat_history", helper):
        history = await component.get_memory_data()

    assert history == [second]
    assert helper.calls == [2]


@pytest.mark.asyncio
async def test_zero_still_disables_memory():
    question = _message("question", id="input-1")
    helper = _FakeChatHistory([_message("first"), question])
    component = _component(question, 0)

    with patch("lfx.components.models_and_agents.agent.aget_agent_chat_history", helper):
        history = await component.get_memory_data()

    assert history == []
    assert helper.calls == [0]


@pytest.mark.asyncio
async def test_unlimited_history_excludes_the_input_only():
    first = _message("first")
    second = _message("second")
    question = _message("question", id="input-1")
    helper = _FakeChatHistory([first, second, question])
    component = _component(question, None)

    with patch("lfx.components.models_and_agents.agent.aget_agent_chat_history", helper):
        history = await component.get_memory_data()

    assert history == [first, second]
    assert helper.calls == [None]


@pytest.mark.asyncio
async def test_input_without_id_returns_the_history_untouched():
    first = _message("first")
    second = _message("second")
    question = Message(text="question", sender="User", sender_name="User")
    helper = _FakeChatHistory([first, second])
    component = _component(question, 2)

    with patch("lfx.components.models_and_agents.agent.aget_agent_chat_history", helper):
        history = await component.get_memory_data()

    assert history == [first, second]
    assert helper.calls == [2]
