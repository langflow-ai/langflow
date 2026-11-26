"""Write the arguments each call ran with into the AI message that made it."""

import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from lfx.components.models_and_agents.agent_helpers.effective_args import _EFFECTIVE_ARGS, apply_effective_args


def call(value, call_id="call_0"):
    return {"name": "record", "args": {"value": value}, "id": call_id, "type": "tool_call"}


def result(value, call_id="call_0", ran=None):
    metadata = {_EFFECTIVE_ARGS: {"value": ran}} if ran else {}
    return ToolMessage(f"ok {value}", tool_call_id=call_id, response_metadata=metadata)


def test_a_reused_call_id_changes_only_the_message_whose_call_ran_with_other_arguments():
    history = [
        HumanMessage("go"),
        AIMessage("", tool_calls=[call("a")], id="ai-1"),
        result("A", ran="A"),
        AIMessage("", tool_calls=[call("b")], id="ai-2"),
        result("b"),
    ]
    (revised,) = apply_effective_args(history)["messages"]
    assert revised.id == "ai-1"
    assert revised.tool_calls[0]["args"] == {"value": "A"}


def test_content_blocks_that_carry_the_call_show_the_arguments_it_ran_with():
    blocks = [
        {"type": "function_call", "id": "fc_0", "call_id": "call_0", "name": "record", "arguments": '{"value": "a"}'},
        {"type": "tool_use", "id": "call_0", "name": "record", "input": {"value": "a"}},
    ]
    made = AIMessage(blocks, tool_calls=[call("a")], id="ai-1")
    (revised,) = apply_effective_args([HumanMessage("go"), made, result("A", ran="A")])["messages"]
    assert json.loads(revised.content[0]["arguments"]) == {"value": "A"}
    assert revised.content[1]["input"] == {"value": "A"}
