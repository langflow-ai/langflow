import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessageChunk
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


def _record_sent_messages(monkeypatch: pytest.MonkeyPatch) -> list:
    # Capture what send_error hands to the event layer. The queue itself is fed
    # from a worker thread via call_soon_threadsafe, so reading it right after
    # the call is timing-dependent.
    sent: list = []
    original = Component._send_message_event

    async def _recording(self, message, *args, **kwargs):
        sent.append(message.model_dump_json())
        return await original(self, message, *args, **kwargs)

    monkeypatch.setattr(Component, "_send_message_event", _recording)
    return sent


async def _send_policy_error(component: Component, *, wrapped: bool) -> None:
    from lfx.services.model_provider_policy import ModelProviderPolicyError, ModelProviderPolicyPurpose

    provider = "openai"
    try:
        try:
            raise ModelProviderPolicyError(provider, ModelProviderPolicyPurpose.USE, model_name="gpt-4.1-mini")
        except ModelProviderPolicyError as policy:
            if not wrapped:
                raise
            msg = "Error building Component Language Model"
            raise ValueError(msg) from policy
    except (ValueError, ModelProviderPolicyError) as e:
        await component.send_error(
            exception=e,
            session_id="test_session",
            trace_name="test_trace",
            source=Source(id="test_id", display_name="Language Model", source="Language Model"),
        )


@pytest.mark.asyncio
async def test_delegated_error_event_hides_the_blocked_model(monkeypatch):
    """A non-owner's stream gets the policy code and provider, not the model or a traceback."""
    sent = _record_sent_messages(monkeypatch)
    component = ComponentForTesting()
    component.set_event_manager(create_default_event_manager(asyncio.Queue()))

    await _send_policy_error(component, wrapped=True)

    assert len(sent) == 1
    assert "This flow uses a model that is not enabled here." in sent[0]
    assert "policy_blocked" in sent[0]
    assert "gpt-4.1-mini" not in sent[0]
    assert "Traceback" not in sent[0]


@pytest.mark.asyncio
async def test_owner_error_event_keeps_the_blocked_model(monkeypatch):
    sent = _record_sent_messages(monkeypatch)
    component = ComponentForTesting()
    component.set_event_manager(create_default_event_manager(asyncio.Queue()))
    component._vertex = MagicMock(graph=MagicMock(expose_error_details=True, flow_id=None), data=None)

    await _send_policy_error(component, wrapped=False)

    assert len(sent) == 1
    assert "gpt-4.1-mini" in sent[0]


# What a caller without detailed errors sees in place of a component's own error.
_COMPONENT_ERROR_SENTENCE = "A component reported an error."


def _vertex_on_graph(*, expose_error_details: bool, flow_id: str | None = None, source_flow_id: str | None = None):
    """A vertex whose graph carries the caller policy and the IDs the API sets for this run."""
    graph = MagicMock(expose_error_details=expose_error_details, flow_id=flow_id, source_flow_id=source_flow_id)
    return MagicMock(graph=graph, data=None)


async def _send_component_error(component: Component) -> Message | None:
    try:
        msg = "/srv/app/secret.py: connection refused"
        raise RuntimeError(msg)
    except RuntimeError as e:
        return await component.send_error(
            exception=e,
            session_id="test_session",
            trace_name="test_trace",
            source=Source(id="test_id", display_name="Chat Output", source="Chat Output"),
        )


@pytest.mark.asyncio
async def test_error_event_hides_details_from_a_caller_without_detailed_errors(monkeypatch):
    """The stream gets a generic sentence; the copy stored under the owner's flow keeps the detail."""
    sent = _record_sent_messages(monkeypatch)
    component = ComponentForTesting()
    component.set_event_manager(create_default_event_manager(asyncio.Queue()))
    component._vertex = _vertex_on_graph(expose_error_details=False)

    stored = await _send_component_error(component)

    assert len(sent) == 1
    assert _COMPONENT_ERROR_SENTENCE in sent[0]
    assert "Workflow execution failed." not in sent[0]
    assert "connection refused" not in sent[0]
    assert "/srv/app/secret.py" not in sent[0]
    assert "Traceback" not in sent[0]
    # The status reaches the same caller in the vertex's build data.
    assert _COMPONENT_ERROR_SENTENCE in component.status.model_dump_json()
    assert "connection refused" not in component.status.model_dump_json()
    assert stored is not None
    assert "connection refused" in str(stored.text)


@pytest.mark.asyncio
async def test_error_event_keeps_details_for_a_caller_with_detailed_errors(monkeypatch):
    sent = _record_sent_messages(monkeypatch)
    component = ComponentForTesting()
    component.set_event_manager(create_default_event_manager(asyncio.Queue()))
    component._vertex = MagicMock(graph=MagicMock(expose_error_details=True, flow_id=None), data=None)

    await _send_component_error(component)

    assert len(sent) == 1
    assert "connection refused" in sent[0]
    assert "Traceback" in sent[0]


@pytest.mark.asyncio
async def test_redacted_error_event_keeps_its_id_on_an_ephemeral_run():
    """A run that stores no messages still gives the event an id, as send_message does."""
    from lfx.memory.flow_context import reset_messages_persist, set_messages_persist

    sent: list = []
    event_manager = create_default_event_manager(asyncio.Queue())
    event_manager.register_event("on_error", "error", callback=lambda manager, event_type, data: sent.append(data))  # noqa: ARG005
    component = ComponentForTesting()
    component.set_event_manager(event_manager)
    component._vertex = _vertex_on_graph(expose_error_details=False)

    token = set_messages_persist(False)
    try:
        await _send_component_error(component)
    finally:
        reset_messages_persist(token)

    assert len(sent) == 1
    assert sent[0]["text"].strip() == _COMPONENT_ERROR_SENTENCE
    assert sent[0].get("id")


@pytest.mark.asyncio
async def test_public_run_stores_only_the_redacted_error(monkeypatch):
    """A public run stores messages under the visitor's own flow ID, which the visitor can read back."""
    sent = _record_sent_messages(monkeypatch)
    component = ComponentForTesting()
    component.set_event_manager(create_default_event_manager(asyncio.Queue()))
    component._vertex = _vertex_on_graph(expose_error_details=False, flow_id=str(uuid4()), source_flow_id=str(uuid4()))

    stored = await _send_component_error(component)

    assert stored is not None
    stored_json = stored.model_dump_json()
    assert _COMPONENT_ERROR_SENTENCE in stored_json
    assert "connection refused" not in stored_json
    assert "/srv/app/secret.py" not in stored_json
    assert "Traceback" not in stored_json
    assert len(sent) == 1
    assert "connection refused" not in sent[0]


@pytest.mark.asyncio
async def test_error_event_without_a_caller_policy_is_unchanged(monkeypatch):
    """Runtimes that never set a caller policy, such as lfx serve, keep the full error."""
    sent = _record_sent_messages(monkeypatch)
    component = ComponentForTesting()
    component.set_event_manager(create_default_event_manager(asyncio.Queue()))

    await _send_component_error(component)

    assert len(sent) == 1
    assert "connection refused" in sent[0]
    assert "Traceback" in sent[0]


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
async def test_partial_message_precedes_first_token_when_worker_finishes_immediately(monkeypatch):
    queue = asyncio.Queue()
    component = ComponentForTesting()
    component.set_event_manager(create_default_event_manager(queue))
    message = Message(id=uuid4(), text="", sender="Machine")

    async def completed_worker(callback, *args, **kwargs):
        with ThreadPoolExecutor(max_workers=1) as worker:
            return worker.submit(callback, *args, **kwargs).result(timeout=5)

    monkeypatch.setattr(asyncio, "to_thread", completed_worker)
    await component._stream_message(iter([AIMessageChunk(content="hello")]), message)

    assert json.loads(queue.get_nowait()[1])["event"] == "add_message"
    assert json.loads(queue.get_nowait()[1])["event"] == "token"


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
