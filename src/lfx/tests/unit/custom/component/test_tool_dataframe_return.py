"""Test that component tools returning DataFrames pass them through without serialization.

When a component output method returns a pandas DataFrame, the tool wrapper
must return the DataFrame directly (not serialize it to a list of dicts).
This allows agents like OpenDsStar to use the DataFrame natively with
.shape, .columns, pd operations, etc.
"""

import pandas as pd
import pytest
from langchain_core.messages import ToolMessage
from lfx.base.tools.component_tool import ComponentStructuredTool, ComponentToolkit
from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import MessageTextInput
from lfx.io import Output
from lfx.schema.content_types import ContentBlock, ReasoningContent, TextContent, ToolContent
from lfx.schema.dataframe import DataFrame
from lfx.schema.message import Message


class DataFrameProducerComponent(Component):
    """Test component that returns a DataFrame from its output method."""

    display_name = "DataFrame Producer"
    description = "Returns a DataFrame for testing."
    name = "DataFrameProducerComponent"

    inputs = [
        MessageTextInput(name="query", display_name="Query", tool_mode=True),
    ]

    outputs = [
        Output(display_name="Table", name="table", method="get_table"),
        Output(display_name="Text", name="text", method="get_text"),
    ]

    def get_table(self) -> DataFrame:
        df = pd.DataFrame({"col1": [1, 2, 3], "col2": ["a", "b", "c"]})
        return DataFrame(df)

    def get_text(self) -> Message:
        return Message(text=f"query was: {self.query}")


class AsyncTextComponent(Component):
    """Test component with an async output method."""

    display_name = "Async Text"
    description = "Returns text asynchronously."
    name = "AsyncTextComponent"

    inputs = [
        MessageTextInput(name="query", display_name="Query", tool_mode=True),
    ]

    outputs = [
        Output(display_name="Table", name="table", method="get_table"),
        Output(display_name="Text", name="text", method="get_text"),
    ]

    async def get_table(self) -> DataFrame:
        return DataFrame(pd.DataFrame({"col1": [1, 2, 3], "col2": ["a", "b", "c"]}))

    async def get_text(self) -> Message:
        return Message(text=f"async query was: {self.query}")


class NestedAgentComponent(Component):
    display_name = "Nested Agent"
    description = "Returns an answer with tool activity."
    inputs = [MessageTextInput(name="query", display_name="Query", tool_mode=True)]
    outputs = [
        Output(display_name="Sync", name="sync_result", method="answer"),
        Output(display_name="Async", name="async_result", method="async_answer"),
    ]

    def answer(self) -> Message:
        return Message(
            content_blocks=[
                ReasoningContent(text="private reasoning", contents=[ToolContent(name="private")]),
                TextContent(text=self.query),
                ToolContent(name="lookup", id="first", duration=0, tool_input={"key": "private"}, output="private"),
                ContentBlock(
                    title="Agent Steps",
                    contents=[ToolContent(name="lookup", id="second", duration=12, error="private")],
                ),
                ToolContent(name="finish"),
            ],
        )

    async def async_answer(self) -> Message:
        return self.answer()


@pytest.mark.parametrize(("method", "use_async"), [("answer", False), ("answer", True), ("async_answer", True)])
async def test_nested_tool_calls_are_artifact_only(method, use_async):
    tools = ComponentToolkit(component=NestedAgentComponent()).get_tools()
    tool = next(t for t in tools if t.name == method)
    call = {"name": method, "args": {"query": "final answer"}, "id": "outer", "type": "tool_call"}

    result = await tool.ainvoke(call) if use_async else tool.invoke(call)

    assert isinstance(result, ToolMessage)
    assert result.content == "final answer"
    assert result.tool_call_id == "outer"
    assert result.artifact == {
        "tool_calls": [
            {"name": "lookup", "id": "first", "duration": 0},
            {"name": "lookup", "id": "second", "duration": 12},
            {"name": "finish", "id": None, "duration": None},
        ]
    }
    assert await tool.ainvoke({"query": "no call id"}) == "no call id"
    assert isinstance(tool, ComponentStructuredTool)
    if tool.coroutine:
        assert await tool.coroutine("direct") == "direct"
    else:
        assert tool.func is not None
        assert tool.func("direct") == "direct"


def test_plain_message_has_no_tool_artifact():
    tools = ComponentToolkit(component=DataFrameProducerComponent()).get_tools()
    tool = next(t for t in tools if t.name == "get_text")
    result = tool.invoke({"name": tool.name, "args": {"query": "hello"}, "id": "plain", "type": "tool_call"})

    assert result.content == "query was: hello"
    assert result.artifact is None


def test_tool_returns_dataframe_not_list():
    """Tool wrapping a DataFrame output must return a DataFrame, not a serialized list."""
    component = DataFrameProducerComponent()
    toolkit = ComponentToolkit(component=component)
    tools = toolkit.get_tools()

    # Find the table tool
    table_tool = next(t for t in tools if t.name == "get_table")

    result = table_tool.invoke({"query": "test"})

    assert isinstance(result, pd.DataFrame), f"Expected pandas DataFrame, got {type(result).__name__}: {result!r}"
    assert list(result.columns) == ["col1", "col2"]
    assert len(result) == 3
    assert result["col1"].tolist() == [1, 2, 3]


def test_agent_tool_preserves_dataframe_as_artifact():
    """Agent tool calls must keep structured rows instead of only a lossy DataFrame string."""
    component = DataFrameProducerComponent()
    table_tool = next(t for t in ComponentToolkit(component=component).get_tools() if t.name == "get_table")

    result = table_tool.invoke(
        {
            "name": "get_table",
            "args": {"query": "test"},
            "id": "call-sync-table",
            "type": "tool_call",
        }
    )

    assert isinstance(result, ToolMessage)
    assert isinstance(result.content, str)
    assert "col1" in result.content
    assert result.artifact == [
        {"col1": 1, "col2": "a"},
        {"col1": 2, "col2": "b"},
        {"col1": 3, "col2": "c"},
    ]


async def test_sync_agent_tool_preserves_dataframe_as_artifact_when_awaited():
    """Async agent execution of a sync tool must not wrap the response tuple twice."""
    component = DataFrameProducerComponent()
    table_tool = next(t for t in ComponentToolkit(component=component).get_tools() if t.name == "get_table")

    result = await table_tool.ainvoke(
        {
            "name": "get_table",
            "args": {"query": "test"},
            "id": "call-awaited-sync-table",
            "type": "tool_call",
        }
    )

    assert isinstance(result, ToolMessage)
    assert result.artifact == [
        {"col1": 1, "col2": "a"},
        {"col1": 2, "col2": "b"},
        {"col1": 3, "col2": "c"},
    ]


async def test_sync_tool_arun_returns_dataframe_not_wrapped_tuple():
    """Direct arun calls on sync tools must preserve the legacy raw-result contract."""
    component = DataFrameProducerComponent()
    table_tool = next(t for t in ComponentToolkit(component=component).get_tools() if t.name == "get_table")

    result = await table_tool.arun({"query": "test"})

    assert isinstance(result, pd.DataFrame), f"Expected pandas DataFrame, got {type(result).__name__}: {result!r}"
    assert result["col1"].tolist() == [1, 2, 3]


def test_tool_returns_text_for_message():
    """Tool wrapping a Message output must still return text (not change behavior)."""
    component = DataFrameProducerComponent()
    toolkit = ComponentToolkit(component=component)
    tools = toolkit.get_tools()

    text_tool = next(t for t in tools if t.name == "get_text")

    result = text_tool.invoke({"query": "hello"})

    assert isinstance(result, str)
    assert "hello" in result


def test_dataframe_is_picklable():
    """DataFrame returned by tool must be picklable for cross-process transfer."""
    import pickle

    component = DataFrameProducerComponent()
    toolkit = ComponentToolkit(component=component)
    tools = toolkit.get_tools()

    table_tool = next(t for t in tools if t.name == "get_table")
    result = table_tool.invoke({"query": "test"})

    # Must be picklable for multiprocessing pipe
    pickled = pickle.dumps(result)
    restored = pickle.loads(pickled)  # noqa: S301

    assert isinstance(restored, pd.DataFrame)
    assert list(restored.columns) == ["col1", "col2"]
    assert len(restored) == 3


def test_tool_handles_positional_args():
    """Tool must accept positional args by mapping them to tool_mode input names."""
    component = DataFrameProducerComponent()
    toolkit = ComponentToolkit(component=component)
    tools = toolkit.get_tools()

    text_tool = next(t for t in tools if t.name == "get_text")

    # Invoke with positional arg (as OpenDsStar's generated code does)
    assert isinstance(text_tool, ComponentStructuredTool)
    assert text_tool.func is not None
    result = text_tool.func("my_query")

    assert isinstance(result, str)
    assert "my_query" in result


@pytest.mark.asyncio
async def test_tool_handles_positional_args_async():
    """Async tool must accept positional args by mapping them to tool_mode input names."""
    component = AsyncTextComponent()
    toolkit = ComponentToolkit(component=component)
    tools = toolkit.get_tools()

    text_tool = next(t for t in tools if t.name == "get_text")

    # Invoke the async coroutine with a positional arg
    assert isinstance(text_tool, ComponentStructuredTool)
    assert text_tool.coroutine is not None
    result = await text_tool.coroutine("my_async_query")

    assert isinstance(result, str)
    assert "my_async_query" in result


async def test_async_agent_tool_preserves_dataframe_as_artifact():
    """Async component tools must preserve structured output under the same Agent contract."""
    component = AsyncTextComponent()
    table_tool = next(t for t in ComponentToolkit(component=component).get_tools() if t.name == "get_table")

    result = await table_tool.ainvoke(
        {
            "name": "get_table",
            "args": {"query": "test"},
            "id": "call-async-table",
            "type": "tool_call",
        }
    )

    assert isinstance(result, ToolMessage)
    assert isinstance(result.content, str)
    assert "col1" in result.content
    assert result.artifact == [
        {"col1": 1, "col2": "a"},
        {"col1": 2, "col2": "b"},
        {"col1": 3, "col2": "c"},
    ]
