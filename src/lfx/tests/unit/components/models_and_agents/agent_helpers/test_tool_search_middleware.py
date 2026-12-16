"""Tool search: above the threshold the model gets a few schemas plus search_tools; every tool still runs.

The run tests use the real AgentComponent, create_agent loop and tools; only the chat model is faked, and it
records the tool schemas and messages of every request it gets.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from langchain.agents.middleware.types import ModelRequest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from lfx.base.agents.default_system_prompt import DEFAULT_SYSTEM_PROMPT_TEMPLATE
from lfx.components.altk.altk_agent import ALTKAgentComponent
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.components.models_and_agents.agent_helpers.tool_search_middleware import (
    SEARCH_TOOLS_NAME,
    build_tool_search_middleware,
)
from lfx.schema.content_types import ToolContent
from pydantic import Field

PROMPT = "You are a helpful agent."
BUILT_INS = {"get_current_date", "evaluate_expression"}


def _tool(name: str, description: str, calls: list | None = None, **metadata) -> StructuredTool:
    def _run(q: str) -> str:
        if calls is not None:
            calls.append((name, q))
        return f"{name} ran with {q}"

    return StructuredTool.from_function(_run, name=name, description=description, metadata=metadata or None)


def _wired(calls: list | None = None) -> list[StructuredTool]:
    return [
        _tool("weather_lookup", "Get the weather forecast for a city.\nUses the forecast API.", calls),
        _tool("send_email", "Send an email to a recipient.", calls),
        _tool("stock_price", "Get the latest stock price for a ticker.", calls),
    ]


class _RecordingChat(FakeMessagesListChatModel):
    """Answers from a script and records what each request carried."""

    bound: list = Field(default_factory=list)
    requests: list = Field(default_factory=list)
    published: list = Field(default_factory=list)

    def bind_tools(self, tools, **_kwargs):  # type: ignore[override]
        self.bound = [convert_to_openai_tool(tool) for tool in tools]
        return self

    def _generate(self, messages, *args, **kwargs):
        self.requests.append({"tools": self.bound, "messages": [(type(m).__name__, m.content) for m in messages]})
        return super()._generate(messages, *args, **kwargs)


def _call(name: str, args: dict, call_id: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}])


async def _run(responses: list[AIMessage], wired: list, threshold: int | None, prompt: str = PROMPT) -> _RecordingChat:
    llm = _RecordingChat(responses=responses)
    component = AgentComponent(_id="Agent-1")
    attributes = {
        "model": llm,
        "tools": wired,
        "input_value": "Help me.",
        "system_prompt": prompt,
        "max_iterations": 10,
        "add_current_date_tool": True,
        "add_calculator_tool": True,
    }
    if threshold is not None:
        attributes["tool_search_threshold"] = threshold
    component.set_attributes(attributes)

    async def _send(message, **_kwargs):
        llm.published.append(message)
        return message

    with (
        patch.object(AgentComponent, "_get_llm", return_value=llm),
        patch.object(AgentComponent, "get_memory_data", new=AsyncMock(return_value=[])),
        patch.object(AgentComponent, "send_message", new=AsyncMock(side_effect=_send)),
    ):
        await component.message_response()
    return llm


def _names(request: dict) -> list[str]:
    return [tool["function"]["name"] for tool in request["tools"]]


def _system(request: dict) -> str:
    return next(content for kind, content in request["messages"] if kind == "SystemMessage")


def test_agent_declares_tool_search_threshold_default_30_advanced():
    field = next(i for i in AgentComponent().inputs if i.name == "tool_search_threshold")

    assert (field.value, field.advanced) == (30, True)


def test_retired_altk_agent_has_no_tool_search_threshold():
    assert "tool_search_threshold" not in [i.name for i in ALTKAgentComponent().inputs]


async def test_at_threshold_request_is_the_same_as_with_tool_search_off():
    # 3 wired + 2 built-ins = 5 tools, at the threshold.
    at_threshold = await _run([AIMessage(content="done")], _wired(), threshold=5)
    off = await _run([AIMessage(content="done")], _wired(), threshold=0)

    assert at_threshold.requests == off.requests
    assert SEARCH_TOOLS_NAME not in _names(at_threshold.requests[0])
    assert _system(at_threshold.requests[0]) == PROMPT


async def test_default_prompt_is_not_reworded_at_or_below_the_threshold():
    llm = await _run([AIMessage(content="done")], _wired(), threshold=5, prompt=DEFAULT_SYSTEM_PROMPT_TEMPLATE)

    assert "- Only call tools listed in your available tools this turn. Do not" in _system(llm.requests[0])
    assert "# More tools" not in _system(llm.requests[0])


async def test_over_threshold_sends_only_built_ins_and_search_tools_and_lists_the_rest():
    llm = await _run([AIMessage(content="done")], _wired(), threshold=4)

    assert set(_names(llm.requests[0])) == {SEARCH_TOOLS_NAME, *BUILT_INS}
    assert _system(llm.requests[0]) == (
        f"{PROMPT}\n\n# More tools\n"
        "These tools exist but their details aren't loaded. To use one, first call\n"
        "search_tools with a keyword or its exact name.\n"
        "- weather_lookup: Get the weather forecast for a city.\n"
        "- send_email: Send an email to a recipient.\n"
        "- stock_price: Get the latest stock price for a ticker."
    )


async def test_over_threshold_rewords_the_default_prompt_line():
    llm = await _run([AIMessage(content="done")], _wired(), threshold=4, prompt=DEFAULT_SYSTEM_PROMPT_TEMPLATE)

    system = _system(llm.requests[0])
    assert "- Only call tools listed in your available tools this turn. Do not" not in system
    assert "or a tool under More tools once search_tools has loaded it. Do not invent" in system


async def test_agent_searches_then_calls_the_found_tool_which_stays_loaded():
    calls: list = []
    llm = await _run(
        [
            _call(SEARCH_TOOLS_NAME, {"query": "stock"}, "c1"),
            _call("stock_price", {"q": "IBM"}, "c2"),
            AIMessage(content="IBM is up."),
        ],
        _wired(calls),
        threshold=4,
    )

    assert "stock_price" not in _names(llm.requests[0])
    assert "stock_price" in _names(llm.requests[1])
    assert "stock_price" in _names(llm.requests[2])
    assert "weather_lookup" not in _names(llm.requests[2])
    assert calls == [("stock_price", "IBM")]
    # The prompt block does not change during the run, so the provider's prompt cache keeps working.
    assert len({_system(request) for request in llm.requests}) == 1


async def test_deferred_tool_called_without_a_search_still_runs():
    calls: list = []
    llm = await _run(
        [_call("send_email", {"q": "hi"}, "c1"), AIMessage(content="sent")],
        _wired(calls),
        threshold=4,
    )

    assert "send_email" not in _names(llm.requests[0])
    assert calls == [("send_email", "hi")]


def _many(count: int) -> list[StructuredTool]:
    return [_tool(f"tool_{i}", f"Does task {i} with widgets.") for i in range(count)]


@pytest.mark.parametrize("threshold", [0, None, -1])
def test_threshold_zero_or_unset_turns_tool_search_off(threshold):
    assert build_tool_search_middleware(_many(40), threshold) is None


def test_over_threshold_keeps_searchable_false_tools_loaded():
    pinned = _tool("pinned", "Always here.", searchable=False)
    middleware = build_tool_search_middleware([*_many(3), pinned], 2)

    request = _request([*middleware.tools, *_many(3), pinned], [])
    names = [tool.name for tool in _narrowed(middleware, request).tools]

    assert names == [SEARCH_TOOLS_NAME, "pinned"]


def test_does_nothing_when_every_tool_is_always_loaded():
    tools = [_tool(f"pinned_{i}", "Always here.", searchable=False) for i in range(3)]

    assert build_tool_search_middleware(tools, 2) is None


def test_keeps_the_agent_as_is_when_a_wired_tool_is_named_search_tools():
    assert build_tool_search_middleware([*_many(3), _tool(SEARCH_TOOLS_NAME, "Mine.")], 2) is None


def _search(middleware, query: str) -> ToolMessage:
    return middleware.tools[0].invoke(
        {"type": "tool_call", "name": SEARCH_TOOLS_NAME, "args": {"query": query}, "id": "s1"}
    )


def _found(result: ToolMessage) -> list[str]:
    return [json.loads(line)["name"] for line in result.content.splitlines()[1:]]


def test_search_by_keyword_returns_full_schemas_of_matching_tools():
    middleware = build_tool_search_middleware(_wired(), 2)

    result = _search(middleware, "forecast")

    assert result.content.splitlines()[0] == "Found 1 tool(s). You can call them now."
    schema = json.loads(result.content.splitlines()[1])
    assert schema["name"] == "weather_lookup"
    assert schema["description"].startswith("Get the weather forecast")
    assert "q" in schema["parameters"]["properties"]


def test_search_by_exact_name_returns_only_that_tool():
    tools = [_tool("send_email", "Send mail."), _tool("send_email_draft", "Send email draft.")]
    middleware = build_tool_search_middleware(tools, 1)

    assert _found(_search(middleware, "SEND_EMAIL")) == ["send_email"]


def test_search_returns_at_most_five_tools_best_match_first():
    tools = [*_many(7), _tool("gadget", "Does widgets and gizmos.")]
    middleware = build_tool_search_middleware(tools, 1)

    found = _found(_search(middleware, "widgets gizmos"))

    assert len(found) == 5
    assert found[0] == "gadget"


@pytest.mark.parametrize("query", ["teleport", "   "])
def test_search_with_no_match_says_so(query):
    middleware = build_tool_search_middleware(_wired(), 2)

    result = _search(middleware, query)

    assert result.content == f'No tools match "{query}". Try other words.'


def test_search_does_not_return_always_loaded_tools():
    pinned = _tool("pinned_widgets", "Widgets.", searchable=False)
    middleware = build_tool_search_middleware([*_many(2), pinned], 1)

    assert "pinned_widgets" not in _found(_search(middleware, "widgets"))


def _request(tools: list, messages: list) -> ModelRequest:
    return ModelRequest(
        model=FakeMessagesListChatModel(responses=[]),
        messages=messages,
        system_message=SystemMessage(content=PROMPT),
        tools=tools,
    )


def _narrowed(middleware, request: ModelRequest) -> Any:
    return middleware.wrap_model_call(request, lambda narrowed: narrowed)


def test_searched_tools_stay_loaded_after_the_agent_is_rebuilt():
    history = [HumanMessage(content="hi"), _search(build_tool_search_middleware(_wired(), 2), "email")]
    # A HITL resume or a retried attempt builds a new middleware; the history carries what was searched.
    rebuilt = build_tool_search_middleware(_wired(), 2)

    names = [tool.name for tool in _narrowed(rebuilt, _request([*rebuilt.tools, *_wired()], history)).tools]

    assert names == [SEARCH_TOOLS_NAME, "send_email"]


def test_only_search_tools_results_load_tools_from_history():
    middleware = build_tool_search_middleware(_wired(), 2)
    lookalike = _search(middleware, "stock").content
    other = ToolMessage(content=lookalike, name="send_email", tool_call_id="t1")

    names = [tool.name for tool in _narrowed(middleware, _request([*middleware.tools, *_wired()], [other])).tools]

    assert names == [SEARCH_TOOLS_NAME]


async def test_async_model_call_is_narrowed_too():
    middleware = build_tool_search_middleware(_wired(), 2)

    async def _handler(narrowed):
        return narrowed

    narrowed = await middleware.awrap_model_call(_request([*middleware.tools, *_wired()], []), _handler)

    assert [tool.name for tool in narrowed.tools] == [SEARCH_TOOLS_NAME]


async def test_playground_shows_the_text_search_tools_returned():
    llm = await _run(
        [_call(SEARCH_TOOLS_NAME, {"query": "teleport"}, "c1"), AIMessage(content="none")],
        _wired(),
        threshold=4,
    )

    steps = [
        block
        for message in llm.published
        for block in message.content_blocks or []
        if isinstance(block, ToolContent) and block.name == SEARCH_TOOLS_NAME and block.output is not None
    ]
    assert steps
    output = steps[-1].output.model_dump()
    # The Playground's ToolOutputDisplay shows `artifact` whenever it is set, and `content` only otherwise.
    assert output["artifact"] is None
    assert output["content"] == 'No tools match "teleport". Try other words.'


async def test_a_tool_holding_a_built_in_name_stays_loaded():
    # A catalog or wired Calculator takes the built-in's name, so the built-in is skipped; it must not be deferred.
    calculator = _tool("evaluate_expression", "Perform basic arithmetic operations on a given expression.")
    llm = await _run([AIMessage(content="done")], [*_wired(), calculator], threshold=4)

    assert set(_names(llm.requests[0])) == {SEARCH_TOOLS_NAME, *BUILT_INS}
    assert "evaluate_expression:" not in _system(llm.requests[0])


def _anthropic_payload(middleware, messages: list) -> dict:
    """The body ChatAnthropic would send for this call; nothing is sent."""
    from langchain_anthropic import ChatAnthropic

    chat = ChatAnthropic(model="claude-test", api_key="test-key")
    request = ModelRequest(
        model=chat,
        messages=messages,
        system_message=SystemMessage(content=PROMPT),
        tools=[*middleware.tools, *_wired()],
    )
    narrowed = _narrowed(middleware, request)
    bound = chat.bind_tools(narrowed.tools)
    return chat._get_request_payload([narrowed.system_message, *narrowed.messages], **bound.kwargs)


def _thinking_search_call() -> AIMessage:
    return AIMessage(
        content=[
            {"type": "thinking", "thinking": "", "signature": "sig-1"},
            {"type": "tool_use", "id": "s1", "name": SEARCH_TOOLS_NAME, "input": {"query": "email"}},
        ],
        tool_calls=[{"name": SEARCH_TOOLS_NAME, "args": {"query": "email"}, "id": "s1", "type": "tool_call"}],
    )


def test_anthropic_tools_list_stays_the_same_after_a_search_so_thinking_signatures_hold():
    middleware = build_tool_search_middleware(_wired(), 2)
    found = _search(middleware, "email")

    before = _anthropic_payload(middleware, [HumanMessage(content="hi")])
    after = _anthropic_payload(middleware, [HumanMessage(content="hi"), _thinking_search_call(), found])

    # The signature of a thinking block covers the tools list; a changed list is a 400 on the next call.
    assert after["tools"] == before["tools"]
    assert {tool["name"]: tool.get("defer_loading", False) for tool in after["tools"]} == {
        SEARCH_TOOLS_NAME: False,
        "weather_lookup": True,
        "send_email": True,
        "stock_price": True,
    }
    assert after["messages"][1]["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig-1"}
    # Anthropic loads a deferred tool from a tool_reference, and refuses text beside one.
    assert after["messages"][2]["content"][0]["content"] == [{"type": "tool_reference", "tool_name": "send_email"}]
    # Only the request is converted; the run's history keeps the text the Playground shows.
    assert isinstance(found.content, str)


def test_anthropic_no_match_result_stays_text():
    middleware = build_tool_search_middleware(_wired(), 2)
    none_found = _search(middleware, "teleport")

    payload = _anthropic_payload(middleware, [HumanMessage(content="hi"), _thinking_search_call(), none_found])

    assert payload["messages"][2]["content"][0]["content"] == 'No tools match "teleport". Try other words.'
