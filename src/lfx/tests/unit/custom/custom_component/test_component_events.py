import asyncio
import time
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from lfx.custom.custom_component.component import Component
from lfx.events.event_manager import EventManager, create_default_event_manager
from lfx.schema.content_block import ContentBlock
from lfx.schema.content_types import TextContent, ToolContent
from lfx.schema.data import Data
from lfx.schema.message import Message
from lfx.schema.properties import Properties, Source
from lfx.template.field.base import Output


def blocking_cb(manager, event_type, data):
    time.sleep(0.01)
    manager.send_event(event_type=event_type, data=data)


class ComponentForTesting(Component):
    """Test component that implements basic functionality."""

    def build(self) -> None:
        pass

    def get_text(self) -> str:
        """Return a simple text output."""
        return "test output"

    def get_tool(self) -> dict[str, Any]:
        """Return a tool output."""
        return {"name": "test_tool", "description": "A test tool"}


@pytest.mark.asyncio
async def test_component_message_sending():
    """Test component's message sending functionality."""
    # Create event queue and manager
    queue = asyncio.Queue()
    event_manager = EventManager(queue)

    event_manager.register_event("on_message", "message", callback=blocking_cb)

    # Create component
    component = ComponentForTesting()
    component.set_event_manager(event_manager)

    # Create a message
    properties = Properties()
    message = Message(
        sender="test_sender",
        session_id="test_session",
        sender_name="test_sender_name",
        content_blocks=[ContentBlock(title="Test Block", contents=[TextContent(type="text", text="Test message")])],
        properties=properties,
    )

    # Send the message
    sent_message = await component.send_message(message)

    # Verify the message was sent
    assert sent_message.id is not None
    assert len(sent_message.content_blocks) == 1
    assert isinstance(sent_message.content_blocks[0].contents[0], TextContent)


@pytest.mark.asyncio
async def test_component_tool_output():
    """Test component's tool output functionality."""
    # Create event queue and manager
    queue = asyncio.Queue()
    event_manager = EventManager(queue)

    # Create component
    component = ComponentForTesting()
    component.set_event_manager(event_manager)

    # Create a message with tool content
    properties = Properties()
    message = Message(
        sender="test_sender",
        session_id="test_session",
        sender_name="test_sender_name",
        content_blocks=[
            ContentBlock(
                title="Tool Output",
                contents=[ToolContent(type="tool_use", name="test_tool", tool_input={"query": "test input"})],
            )
        ],
        properties=properties,
    )

    # Send the message
    sent_message = await component.send_message(message)

    # Verify the message was stored and processed
    assert sent_message.id is not None
    assert len(sent_message.content_blocks) == 1
    assert isinstance(sent_message.content_blocks[0].contents[0], ToolContent)


@pytest.mark.asyncio
async def test_component_error_handling():
    """Test component's error handling."""
    # Create event queue and manager
    queue = asyncio.Queue()
    event_manager = EventManager(queue)

    # Create component
    component = ComponentForTesting()
    component.set_event_manager(event_manager)

    # Trigger an error
    class CustomError(Exception):
        pass

    try:
        msg = "Test error"
        raise CustomError(msg)
    except CustomError as e:
        sent_message = await component.send_error(
            exception=e,
            session_id="test_session",
            trace_name="test_trace",
            source=Source(id="test_id", display_name="Test Component", source="Test Component"),
        )

    # Verify error message
    assert sent_message is not None
    assert "Test error" in str(sent_message.text)


def _queued_text(queue: asyncio.Queue) -> str:
    items = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return " ".join(item[1].decode() if isinstance(item[1], bytes) else str(item[1]) for item in items)


@pytest.mark.asyncio
async def test_delegated_error_event_hides_the_blocked_model():
    """A non-owner's stream gets the policy code and provider, not the model or a traceback."""
    from lfx.services.model_provider_policy import ModelProviderPolicyError, ModelProviderPolicyPurpose

    queue = asyncio.Queue()
    component = ComponentForTesting()
    component.set_event_manager(create_default_event_manager(queue))

    try:
        try:
            provider = "openai"
            raise ModelProviderPolicyError(provider, ModelProviderPolicyPurpose.USE, model_name="gpt-4.1-mini")
        except ModelProviderPolicyError as policy:
            msg = "Error building Component Language Model"
            raise ValueError(msg) from policy
    except ValueError as e:
        await component.send_error(
            exception=e,
            session_id="test_session",
            trace_name="test_trace",
            source=Source(id="test_id", display_name="Language Model", source="Language Model"),
        )

    sent = _queued_text(queue)
    assert "This flow uses a model that is not enabled here." in sent
    assert "policy_blocked" in sent
    assert "gpt-4.1-mini" not in sent
    assert "Traceback" not in sent


@pytest.mark.asyncio
async def test_owner_error_event_keeps_the_blocked_model():
    from lfx.services.model_provider_policy import ModelProviderPolicyError, ModelProviderPolicyPurpose

    queue = asyncio.Queue()
    component = ComponentForTesting()
    component.set_event_manager(create_default_event_manager(queue))
    component._vertex = MagicMock(graph=MagicMock(expose_error_details=True, flow_id=None), data=None)

    try:
        provider = "openai"
        raise ModelProviderPolicyError(provider, ModelProviderPolicyPurpose.USE, model_name="gpt-4.1-mini")
    except ModelProviderPolicyError as e:
        await component.send_error(
            exception=e,
            session_id="test_session",
            trace_name="test_trace",
            source=Source(id="test_id", display_name="Language Model", source="Language Model"),
        )

    assert "gpt-4.1-mini" in _queued_text(queue)


@pytest.mark.asyncio
async def test_component_build_results():
    """Test that build_results correctly generates output results and artifacts for defined outputs.

    Test that the results dictionary contains the correct output keys and values,
    and that the artifacts dictionary includes the correct types for each output.
    """
    # Create event queue and manager
    queue = asyncio.Queue()
    event_manager = EventManager(queue)

    # Create component
    component = ComponentForTesting()
    component.set_event_manager(event_manager)

    # Add outputs to the component
    component._outputs_map = {
        "text_output": Output(name="text_output", method="get_text"),
        "tool_output": Output(name="tool_output", method="get_tool"),
    }

    component.outputs = [
        Output(name="text_output", method="get_text"),
        Output(name="tool_output", method="get_tool"),
    ]

    # Build results
    results, artifacts = await component._build_results()

    # Verify results
    assert "text_output" in results
    assert results["text_output"] == "test output"
    assert "tool_output" in results
    assert results["tool_output"]["name"] == "test_tool"

    # Verify artifacts
    assert "text_output" in artifacts
    assert "tool_output" in artifacts
    assert artifacts["text_output"]["type"] == "text"


@pytest.mark.asyncio
async def test_component_build_results_masks_display_values_without_mutating_output_value():
    """Display results are masked copies while graph-edge output values remain usable."""

    class SecretOutputComponent(Component):
        def get_connection_string(self) -> Message:
            return Message(text="postgresql://demo:hunter2@localhost/db")  # pragma: allowlist secret

        def get_connection_data(self) -> Data:
            return Data(
                data={"url": "postgresql://demo:hunter2@localhost/db"},  # pragma: allowlist secret
                default_value="token=hunter2",  # pragma: allowlist secret
            )

    component = SecretOutputComponent()
    component._secret_values.add("hunter2")  # pragma: allowlist secret
    message_output = Output(name="connection_string", method="get_connection_string")
    data_output = Output(name="connection_data", method="get_connection_data")
    component._outputs_map = {message_output.name: message_output, data_output.name: data_output}
    component.outputs = [message_output, data_output]

    results, artifacts = await component._build_results()

    displayed_message = results[message_output.name]
    assert displayed_message.text == "postgresql://demo:**********@localhost/db"
    assert artifacts[message_output.name]["raw"] == "postgresql://demo:**********@localhost/db"
    assert message_output.value.text == "postgresql://demo:hunter2@localhost/db"  # pragma: allowlist secret
    assert displayed_message is not message_output.value

    displayed_data = results[data_output.name]
    assert displayed_data.data["url"] == "postgresql://demo:**********@localhost/db"
    assert displayed_data.default_value == "token=**********"
    assert artifacts[data_output.name]["raw"]["url"] == "postgresql://demo:**********@localhost/db"
    assert data_output.value.data["url"] == "postgresql://demo:hunter2@localhost/db"  # pragma: allowlist secret
    assert data_output.value.default_value == "token=hunter2"  # pragma: allowlist secret
    assert displayed_data is not data_output.value


@pytest.mark.asyncio
async def test_component_logging():
    """Test component's logging functionality."""
    # Create event queue and manager
    queue = asyncio.Queue()
    event_manager = EventManager(queue)

    # Create component
    component = ComponentForTesting()
    component.set_event_manager(event_manager)

    # Set current output (required for logging)
    component._current_output = "test_output"
    component._id = "test_component_id"  # Set component ID

    # Create a custom callback for logging
    def log_callback(*, manager: EventManager, event_type: str, data: dict):  # noqa: ARG001
        manager.send_event(
            event_type="info", data={"message": data["message"], "id": data.get("component_id", "test_id")}
        )

    # Register the log event with custom callback
    event_manager.register_event("on_log", "info", callback=log_callback)

    # Log a message
    await asyncio.to_thread(component.log, "Test log message")

    # Get the event from the queue with timeout to avoid race conditions
    try:
        event_id, event_data, _ = await asyncio.wait_for(queue.get(), timeout=5.0)
    except asyncio.TimeoutError:
        pytest.fail("Timeout waiting for log event in queue")

    event = event_data.decode("utf-8")

    assert "Test log message" in event
    assert event_id.startswith("info-")


@pytest.mark.asyncio
async def test_component_streaming_message():
    """Test component's streaming message functionality."""
    queue = asyncio.Queue()
    event_manager = EventManager(queue)

    event_manager.register_event("on_token", "token", blocking_cb)

    # Create a proper mock vertex with graph and flow_id
    vertex = MagicMock()
    mock_graph = MagicMock()
    mock_graph.flow_id = str(uuid4())
    vertex.graph = mock_graph

    component = ComponentForTesting(_vertex=vertex)
    component.set_event_manager(event_manager)

    # Create a chunk class that mimics LangChain's streaming format
    class StreamChunk:
        def __init__(self, content: str):
            self.content = content

    async def text_generator():
        chunks = ["Hello", " ", "World", "!"]
        for chunk in chunks:
            yield StreamChunk(chunk)

    # Create a streaming message
    properties = Properties()
    message = Message(
        sender="test_sender",
        session_id="test_session",
        sender_name="test_sender_name",
        text=text_generator(),
        properties=properties,
    )

    # Send the streaming message
    sent_message = await component.send_message(message)

    # Verify the message
    assert sent_message.id is not None
    assert sent_message.text == "Hello World!"

    # Check tokens in queue
    tokens = []
    while not queue.empty():
        _, event_data, _ = queue.get_nowait()
        event = event_data.decode("utf-8")
        if "token" in event:
            tokens.append(event)

    assert len(tokens) > 0
