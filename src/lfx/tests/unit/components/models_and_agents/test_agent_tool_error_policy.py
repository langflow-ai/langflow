"""Both agent run paths hand the graph's error policy to the tool-error block.

``AgentComponent`` streams the ``create_agent`` graph and ``ToolCallingAgentComponent`` the
legacy ``AgentExecutor``; each calls ``process_agent_events`` itself. Runs the real agent loop,
event adapter and tools; only the chat model is faked, and ``send_message`` records each
publication instead of storing it.
"""

import contextlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool, ToolException
from lfx.schema.message import Message

RAW_TOOL_ERROR = "connection to db.internal:5432 refused for svc_owner"
SAFE_TOOL_ERROR = "Tool execution failed."


class _ToolCapableFakeChat(FakeMessagesListChatModel):
    def bind_tools(self, _tools, **_kwargs):  # type: ignore[override]
        return self


def _lookup_raises(q: str) -> str:  # noqa: ARG001
    """Look a record up."""
    raise ValueError(RAW_TOOL_ERROR)


def _lookup_reports(q: str) -> str:  # noqa: ARG001
    """Look a record up."""
    # What Langflow's component tools do: the tool reports the error and the run goes on.
    raise ToolException(RAW_TOOL_ERROR)


RAISES = StructuredTool.from_function(_lookup_raises, name="lookup")
REPORTS = StructuredTool.from_function(_lookup_reports, name="lookup", handle_tool_error=True)


def _model() -> _ToolCapableFakeChat:
    tool_call = AIMessage(
        content="",
        tool_calls=[{"name": "lookup", "args": {"q": "x"}, "id": "call-1", "type": "tool_call"}],
    )
    return _ToolCapableFakeChat(responses=[tool_call, AIMessage(content="I could not look that up.")])


def _graph(*, expose_error_details: bool | None) -> SimpleNamespace:
    return SimpleNamespace(expose_error_details=expose_error_details, session_id="session-1")


async def _publications(component, run) -> list[str]:
    """Run the agent and return the wire form of every message it published, even if the run fails."""
    published: list[str] = []

    async def _record(message: Message, **_kwargs) -> Message:
        published.append(json.dumps(message.model_dump(), default=str))
        return message

    # If a tool error ends the run, what was already streamed is what matters here.
    with (
        patch.object(type(component), "send_message", new=AsyncMock(side_effect=_record)),
        contextlib.suppress(Exception),
    ):
        await run()
    assert published
    return published


async def _agent_component_publications(tool, *, expose_error_details: bool | None) -> list[str]:
    from lfx.components.models_and_agents.agent import AgentComponent

    llm = _model()
    component = AgentComponent()
    component._user_id = None
    component._vertex = SimpleNamespace(graph=_graph(expose_error_details=expose_error_details))
    component.set_attributes(
        {
            "model": "fake-model",
            "api_key": None,
            "tools": [tool],
            "chat_history": [],
            "input_value": "Look up x.",
            "system_prompt": "You are a helpful agent.",
            "max_iterations": 5,
            "handle_parsing_errors": True,
            "verbose": False,
        }
    )
    with (
        patch.object(type(component), "_get_llm", return_value=llm),
        patch.object(type(component), "get_agent_requirements", new=AsyncMock(return_value=(llm, [], [tool]))),
    ):
        return await _publications(component, component.message_response)


async def _tool_calling_agent_publications(*, expose_error_details: bool | None) -> list[str]:
    from lfx.components.langchain_utilities.tool_calling import ToolCallingAgentComponent

    llm = _model()
    component = ToolCallingAgentComponent()
    component._user_id = None
    component._vertex = SimpleNamespace(graph=_graph(expose_error_details=expose_error_details))
    component.set_attributes(
        {
            "llm": llm,
            "tools": [RAISES],
            "chat_history": [],
            "input_value": "Look up x.",
            "system_prompt": "You are a helpful agent.",
            "handle_parsing_errors": True,
            "verbose": False,
        }
    )
    with patch.object(type(component), "_get_llm", return_value=llm):
        return await _publications(component, component.message_response)


@pytest.mark.parametrize("tool", [RAISES, REPORTS], ids=["raises", "reports"])
async def test_agent_component_hides_the_tool_error_from_other_callers(tool):
    published = await _agent_component_publications(tool, expose_error_details=False)

    assert any(SAFE_TOOL_ERROR in publication for publication in published)
    assert all(RAW_TOOL_ERROR not in publication for publication in published)


@pytest.mark.parametrize("tool", [RAISES, REPORTS], ids=["raises", "reports"])
async def test_agent_component_shows_the_owner_the_tool_error(tool):
    published = await _agent_component_publications(tool, expose_error_details=True)

    assert any(RAW_TOOL_ERROR in publication for publication in published)


async def test_tool_calling_agent_hides_the_tool_error_from_other_callers():
    published = await _tool_calling_agent_publications(expose_error_details=False)

    assert any(SAFE_TOOL_ERROR in publication for publication in published)
    assert all(RAW_TOOL_ERROR not in publication for publication in published)


async def test_tool_calling_agent_shows_the_owner_the_tool_error():
    published = await _tool_calling_agent_publications(expose_error_details=True)

    assert any(RAW_TOOL_ERROR in publication for publication in published)
