"""Keep the model's AI message in agreement with the arguments each tool call ran with.

A Hook or a person's edit can change a call's arguments after the model wrote them. Only a layer after
every such change sees the final arguments, because a person edits the call inside the Hook layer. So one
middleware, after those layers, records them on the call's result, and another, first in the list, writes them
into the AI message before a model, Context or Compaction flow reads the history again. Writing the AI message
from each call instead would let parallel calls of one message overwrite each other's change.

A call that the Skill layer refuses, or that still fails after its retries, is recorded too. Its result was
decided on those arguments, so the model needs to see them next to it.
"""

import json
from copy import deepcopy
from dataclasses import replace

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.types import Command

_EFFECTIVE_ARGS = "harness_effective_args"


def _model_args(messages, call_id):
    return next(
        (c["args"] for m in reversed(messages) if isinstance(m, AIMessage) for c in m.tool_calls if c["id"] == call_id),
        None,
    )


class RecordEffectiveArgsMiddleware(AgentMiddleware):
    """Put a call's arguments on its result when they differ from the ones the model wrote."""

    @staticmethod
    def _record(request, result):
        if _model_args(request.state["messages"], request.tool_call["id"]) == request.tool_call["args"]:
            return result
        effective = deepcopy(request.tool_call["args"])

        def stamp(message):
            if not isinstance(message, ToolMessage) or message.tool_call_id != request.tool_call["id"]:
                return message
            return message.model_copy(
                update={"response_metadata": {**message.response_metadata, _EFFECTIVE_ARGS: effective}}
            )

        if isinstance(result, Command) and isinstance(result.update, dict) and "messages" in result.update:
            # The Skill middleware answers activate_skill and finish_skill itself, with a Command.
            return replace(result, update={**result.update, "messages": [stamp(m) for m in result.update["messages"]]})
        return stamp(result)

    def wrap_tool_call(self, request, handler):
        return self._record(request, handler(request))

    async def awrap_tool_call(self, request, handler):
        return self._record(request, await handler(request))


def _rewrite_block(block, ran):
    # The Responses API sends function_call blocks instead of tool_calls. Anthropic content holds tool_use blocks.
    if not isinstance(block, dict):
        return block
    if block.get("type") == "function_call" and block.get("call_id") in ran:
        return {**block, "arguments": json.dumps(ran[block["call_id"]])}
    if block.get("type") == "tool_use" and block.get("id") in ran:
        return {**block, "input": ran[block["id"]]}
    return block


def _rewrite(message, ran):
    calls = [{**c, "args": ran.get(c["id"], c["args"])} for c in message.tool_calls]
    content = message.content
    if isinstance(content, list):
        content = [_rewrite_block(b, ran) for b in content]
    return message.model_copy(update={"tool_calls": calls, "content": content})


def apply_effective_args(messages):
    """A state update that rewrites each AI message whose calls ran with other arguments, or None."""
    # Some providers reuse a call id across turns, so a result belongs to the latest AI message before it with that id.
    made_by, ran = {}, {}
    for i, m in enumerate(messages):
        if isinstance(m, AIMessage):
            made_by.update((c["id"], i) for c in m.tool_calls)
        elif isinstance(m, ToolMessage) and _EFFECTIVE_ARGS in m.response_metadata and m.tool_call_id in made_by:
            ran.setdefault(made_by[m.tool_call_id], {})[m.tool_call_id] = m.response_metadata[_EFFECTIVE_ARGS]
    revised = [
        _rewrite(messages[i], args)
        for i, args in ran.items()
        if any(args.get(c["id"], c["args"]) != c["args"] for c in messages[i].tool_calls)
    ]
    return {"messages": revised} if revised else None


class ApplyEffectiveArgsMiddleware(AgentMiddleware):
    """Write the recorded arguments into the AI messages before each model call and when the run ends."""

    def before_model(self, state, runtime):  # noqa: ARG002
        return apply_effective_args(state["messages"])

    async def abefore_model(self, state, runtime):  # noqa: ARG002
        return apply_effective_args(state["messages"])

    def after_agent(self, state, runtime):  # noqa: ARG002
        return apply_effective_args(state["messages"])

    async def aafter_agent(self, state, runtime):  # noqa: ARG002
        return apply_effective_args(state["messages"])
