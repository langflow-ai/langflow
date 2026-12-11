"""A legacy agent sends a stored system rule as a system message ahead of its chat history."""

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import Runnable
from lfx.base.agents.agent import LCAgentComponent
from lfx.schema.message import Message
from lfx.utils.constants import MESSAGE_SENDER_AI, MESSAGE_SENDER_USER


class _LegacyAgent(LCAgentComponent):
    system_prompt = "Answer from the supplied history."

    def build_agent(self):
        raise NotImplementedError

    def create_agent_runnable(self) -> Runnable:
        raise NotImplementedError


def test_a_stored_system_rule_leads_the_legacy_agents_chat_history():
    history = [
        Message(text="hi", sender=MESSAGE_SENDER_USER),
        Message(text="hello", sender=MESSAGE_SENDER_AI),
        Message.from_lc_message(SystemMessage(content="The warehouse code is BANANA.")),
    ]

    messages = _LegacyAgent()._data_to_messages_skip_empty(history)

    # The prompt puts the system prompt right before the history, so a leading rule merges with it.
    assert [type(m) for m in messages] == [SystemMessage, HumanMessage, AIMessage]
    assert messages[0].content == "The warehouse code is BANANA."


def test_a_legacy_agent_with_a_blank_system_prompt_keeps_sending_a_stored_rule_as_before():
    agent = _LegacyAgent()
    agent.system_prompt = ""
    history = [
        Message(text="hi", sender=MESSAGE_SENDER_USER),
        Message.from_lc_message(SystemMessage(content="The warehouse code is BANANA.")),
    ]

    messages = agent._data_to_messages_skip_empty(history)

    # The XML and OpenAI Tools agents still render an empty system message for a blank prompt, and
    # Anthropic refuses it once the bundled Anthropic model merges a stored rule into it.
    assert [type(m) for m in messages] == [HumanMessage, AIMessage]
