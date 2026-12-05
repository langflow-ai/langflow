"""A provider that sends the AI message's content blocks sends the arguments each call ran with."""

import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_openai import ChatOpenAI
from lfx.components.models_and_agents.agent_helpers.effective_args import _EFFECTIVE_ARGS, apply_effective_args


def test_the_responses_api_request_sends_the_arguments_a_call_ran_with():
    block = {
        "type": "function_call",
        "id": "fc_1",
        "call_id": "call_1",
        "name": "search",
        "arguments": '{"query":"cats"}',
    }
    call = {"name": "search", "args": {"query": "cats"}, "id": "call_1", "type": "tool_call"}
    result = ToolMessage("results", tool_call_id="call_1", response_metadata={_EFFECTIVE_ARGS: {"query": "CATS"}})
    (revised,) = apply_effective_args([HumanMessage("hi"), AIMessage([block], tool_calls=[call]), result])["messages"]
    llm = ChatOpenAI(model="gpt-4.1", api_key="test", use_responses_api=True)
    payload = llm._get_request_payload([HumanMessage("hi"), revised, result])
    (sent,) = [item for item in payload["input"] if item.get("type") == "function_call"]
    assert json.loads(sent["arguments"]) == {"query": "CATS"}
