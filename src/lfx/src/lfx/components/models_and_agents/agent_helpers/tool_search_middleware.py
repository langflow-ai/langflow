"""Tool search: above a tool-count threshold, send the model a few tool schemas plus a `search_tools` tool.

Every tool stays registered with the agent's tool runner, so a deferred tool still runs if the model calls it.
Only the schemas in each model request and the system prompt change. Which tools were searched is read from
the run's messages, so a HITL resume or a retried attempt that rebuilds the agent keeps them loaded.
"""

from __future__ import annotations

import json
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import SystemMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool

from lfx.components.models_and_agents.agent_helpers.tool_catalog import SEARCHABLE_KEY

SEARCH_TOOLS_NAME = "search_tools"
MAX_SEARCH_RESULTS = 5
_FOUND_HEADER = "Found {count} tool(s). You can call them now."
_DEFAULT_PROMPT_LINE = "- Only call tools listed in your available tools this turn."
_REWORDED_PROMPT_LINE = (
    "- Only call tools listed in your available tools this turn, or a tool under More tools "
    "once search_tools has loaded it."
)
_PROMPT_HEADER = (
    "# More tools\n"
    "These tools exist but their details aren't loaded. To use one, first call\n"
    "search_tools with a keyword or its exact name."
)


def build_tool_search_middleware(tools: list[Any], threshold: Any) -> ToolSearchMiddleware | None:
    """Return the middleware when the Agent binds more tools than the threshold (0 = off), else None."""
    limit = int(threshold or 0)
    if limit <= 0 or len(tools) <= limit:
        return None
    # A wired tool that already owns the name would clash with the meta-tool; keep that Agent as it was.
    if any(getattr(tool, "name", None) == SEARCH_TOOLS_NAME for tool in tools):
        return None
    deferred = [
        tool for tool in tools if isinstance(tool, BaseTool) and (tool.metadata or {}).get(SEARCHABLE_KEY) is not False
    ]
    return ToolSearchMiddleware(deferred) if deferred else None


def add_always_loaded_tool(tools: list[Any], builtin: BaseTool) -> None:
    """Add a built-in tool unless a tool already has its name; the tool holding that name is always loaded."""
    holder = next((tool for tool in tools if getattr(tool, "name", None) == builtin.name), builtin)
    holder.metadata = {**(holder.metadata or {}), SEARCHABLE_KEY: False}
    if holder is builtin:
        tools.append(builtin)


class ToolSearchMiddleware(AgentMiddleware):
    """Hide deferred tools' schemas until `search_tools` returns them, and list them by name in the prompt."""

    def __init__(self, deferred: list[BaseTool]) -> None:
        super().__init__()
        self._deferred = deferred
        self._prompt_block = "\n".join(
            [_PROMPT_HEADER, *(f"- {tool.name}: {_first_line(tool.description)}" for tool in deferred)]
        )
        self.tools = [
            StructuredTool.from_function(
                func=self._search,
                name=SEARCH_TOOLS_NAME,
                description=(
                    "Load the details of tools listed under More tools so you can call them. "
                    "Pass a keyword or a tool's exact name."
                ),
            )
        ]

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        return handler(self._narrow(request))

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        return await handler(self._narrow(request))

    def _narrow(self, request: Any) -> Any:
        deferred = {tool.name for tool in self._deferred}
        prompt = request.system_prompt or ""
        # The block is the same on every call of the run, so the provider's prompt cache keeps working.
        prompt = prompt.replace(_DEFAULT_PROMPT_LINE, _REWORDED_PROMPT_LINE, 1)
        prompt = f"{prompt}\n\n{self._prompt_block}" if prompt else self._prompt_block
        system_message = SystemMessage(content=prompt)
        if getattr(request.model, "_llm_type", None) == "anthropic-chat":
            # A thinking block's signature covers the tools list, so on Anthropic the list must stay the same
            # for the whole run: send every tool, defer the hidden ones, and load found ones by tool_reference.
            tools = [
                tool.model_copy(update={"extras": {**(tool.extras or {}), "defer_loading": True}})
                if isinstance(tool, BaseTool) and tool.name in deferred
                else tool
                for tool in request.tools
            ]
            messages = [_with_tool_references(message) for message in request.messages]
            return request.override(tools=tools, messages=messages, system_message=system_message)
        hidden = deferred - _searched_names(request.messages)
        tools = [tool for tool in request.tools if isinstance(tool, dict) or tool.name not in hidden]
        return request.override(tools=tools, system_message=system_message)

    def _search(self, query: str) -> str:
        """Return up to 5 deferred tools matching the query, one JSON schema per line."""
        found = _match(self._deferred, query)
        if not found:
            return f'No tools match "{query}". Try other words.'
        schemas = (json.dumps(convert_to_openai_tool(tool)["function"]) for tool in found)
        return "\n".join([_FOUND_HEADER.format(count=len(found)), *schemas])


def _match(tools: list[BaseTool], query: str) -> list[BaseTool]:
    needle = query.strip().lower()
    exact = [tool for tool in tools if tool.name.lower() == needle]
    if exact:
        return exact[:MAX_SEARCH_RESULTS]
    words = needle.split()
    scored = [(sum(word in f"{tool.name} {tool.description}".lower() for word in words), tool) for tool in tools]
    # sorted() is stable, so ties keep the Agent's tool order.
    return [tool for score, tool in sorted(scored, key=lambda pair: -pair[0]) if score][:MAX_SEARCH_RESULTS]


def _found_names(message: Any) -> list[str]:
    """Names a search_tools result loaded, parsed from the text `_search` wrote (the text the UI shows)."""
    if not (isinstance(message, ToolMessage) and message.name == SEARCH_TOOLS_NAME):
        return []
    if not isinstance(message.content, str):
        return []
    names = []
    for line in message.content.splitlines()[1:]:
        try:
            schema = json.loads(line)
        except ValueError:
            continue
        if isinstance(schema, dict) and isinstance(schema.get("name"), str):
            names.append(schema["name"])
    return names


def _searched_names(messages: list[Any]) -> set[str]:
    return {name for message in messages for name in _found_names(message)}


def _with_tool_references(message: Any) -> Any:
    names = _found_names(message)
    if not names:
        return message
    # Anthropic refuses text beside tool_reference blocks; the references load the same schemas the text lists.
    return message.model_copy(update={"content": [{"type": "tool_reference", "tool_name": name} for name in names]})


def _first_line(description: str | None) -> str:
    lines = (description or "").strip().splitlines()
    return lines[0] if lines else ""
