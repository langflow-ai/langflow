import asyncio

import pytest
from lfx.components.models_and_agents import VoiceAgentComponent
from lfx.components.models_and_agents.voice_agent import DEFAULT_VOICE_INSTRUCTIONS, GPT_LIVE_MODEL, GPT_LIVE_PROVIDER
from lfx.schema.message import Message


class FakeTool:
    """Stands in for a component in Tool Mode: one ``input_value`` field."""

    name = "customer_care"
    args = {"input_value": {"type": "string"}}

    def __init__(self, reply="Order 456 ships Dec 9."):
        self.reply = reply
        self.calls = []

    async def ainvoke(self, args):
        self.calls.append(args)
        return Message(text=self.reply)


def _reply(**kwargs):
    agent = VoiceAgentComponent(**kwargs)
    return asyncio.run(agent.reply())


def test_asks_its_tool_and_returns_the_reply():
    tool = FakeTool()

    reply = _reply(input_value=Message(text="where is order 456"), tools=[tool])

    assert reply.text == "Order 456 ships Dec 9."
    assert tool.calls == [{"input_value": "where is order 456"}]


def test_sends_the_call_history_with_the_question():
    tool = FakeTool()

    _reply(input_value=Message(text="can I get a refund on it?"), tools=[tool], memory=Message(text="User: order 456"))

    assert tool.calls == [{"input_value": "Conversation so far:\nUser: order 456\n\nCaller: can I get a refund on it?"}]


@pytest.mark.parametrize("tools", [[], [FakeTool(), FakeTool()]])
def test_takes_exactly_one_tool(tools):
    with pytest.raises(ValueError, match="exactly one tool"):
        _reply(input_value=Message(text="hi"), tools=tools)


def test_defaults_are_the_gpt_live_call_settings():
    fields = {i.name: i.value for i in VoiceAgentComponent.inputs}

    assert fields["provider"] == GPT_LIVE_PROVIDER
    assert fields["model_name"] == GPT_LIVE_MODEL
    assert fields["instructions"] == DEFAULT_VOICE_INSTRUCTIONS
