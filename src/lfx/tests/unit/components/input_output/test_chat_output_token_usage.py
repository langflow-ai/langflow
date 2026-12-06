"""Tests for ChatOutput upstream token usage accumulation in message_response()."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from lfx.components.input_output.chat_output import ChatOutput
from lfx.schema.message import Message
from lfx.schema.properties import Source, Usage


def _make_graph_stub():
    """Return a minimal graph stub with required attributes."""
    return SimpleNamespace(session_id="test-session", flow_id=None, user_id=None, run_id=None, end_user_id=None)


def _make_vertex(*, accumulate_return=None):
    """Create a vertex mock with a proper graph attribute."""
    vertex = MagicMock()
    vertex.graph = _make_graph_stub()
    vertex._accumulate_upstream_token_usage.return_value = accumulate_return
    return vertex


def _make_chat_output(*, should_store_message=False, vertex=None, input_value="hello"):
    """Create a minimal ChatOutput instance with mocked dependencies.

    Uses __new__ to bypass __init__; sets required attributes manually.
    The `graph` property on CustomComponent reads self._vertex.graph,
    so vertex must carry a proper graph stub.
    """
    component = ChatOutput.__new__(ChatOutput)
    component.input_value = input_value
    component.should_store_message = should_store_message
    component.sender = "Machine"
    component.sender_name = "AI"
    component.session_id = ""
    component.context_id = ""
    component.data_template = "{text}"
    component.clean_data = True
    component._vertex = vertex
    component._user_id = None
    component._tracing_service = None
    component._event_manager = None
    component.message = MagicMock()
    component.status = None
    return component


class TestChatOutputTokenUsageAccumulation:
    """Tests for upstream token usage accumulation in message_response()."""

    @pytest.mark.asyncio
    async def test_sets_usage_on_message_when_vertex_returns_usage(self):
        # Arrange
        usage = Usage(input_tokens=100, output_tokens=50, total_tokens=150)
        vertex = _make_vertex(accumulate_return=usage)
        component = _make_chat_output(vertex=vertex)

        with (
            patch.object(component, "convert_to_string", return_value="hello"),
            patch.object(component, "get_properties_from_source_component", return_value=(None, None, None, None)),
            patch.object(component, "is_connected_to_chat_input", return_value=False),
            patch.object(component, "_build_source", return_value=MagicMock()),
        ):
            # Act
            result = await component.message_response()

        # Assert
        assert result.properties.usage == usage
        vertex._accumulate_upstream_token_usage.assert_called_once()

    @pytest.mark.asyncio
    async def test_does_not_set_usage_when_vertex_is_none(self):
        # Arrange — no vertex means graph property raises AttributeError, so
        # hasattr(self, "graph") returns False, and accumulation is skipped
        component = _make_chat_output(vertex=None)

        with (
            patch.object(component, "convert_to_string", return_value="hello"),
            patch.object(component, "get_properties_from_source_component", return_value=(None, None, None, None)),
            patch.object(component, "is_connected_to_chat_input", return_value=False),
            patch.object(component, "_build_source", return_value=MagicMock()),
        ):
            # Act
            result = await component.message_response()

        # Assert
        assert result.properties.usage is None

    @pytest.mark.asyncio
    async def test_does_not_set_usage_when_accumulation_returns_none(self):
        # Arrange
        vertex = _make_vertex(accumulate_return=None)
        component = _make_chat_output(vertex=vertex)

        with (
            patch.object(component, "convert_to_string", return_value="hello"),
            patch.object(component, "get_properties_from_source_component", return_value=(None, None, None, None)),
            patch.object(component, "is_connected_to_chat_input", return_value=False),
            patch.object(component, "_build_source", return_value=MagicMock()),
        ):
            # Act
            result = await component.message_response()

        # Assert
        assert result.properties.usage is None

    @pytest.mark.asyncio
    async def test_stores_non_streamed_message_once_with_usage(self):
        """Non-streamed ChatOutput attaches known upstream usage before the single write."""
        usage = Usage(input_tokens=10, output_tokens=20, total_tokens=30)
        vertex = _make_vertex(accumulate_return=usage)

        component = _make_chat_output(should_store_message=True, vertex=vertex)
        component.session_id = "test-session"

        sent_messages: list[Message] = []

        async def fake_send_message(msg: Message) -> Message:
            sent_messages.append(msg)
            stored = msg.model_copy()
            stored.data = dict(msg.data)
            stored.id = "stored-id"
            return stored

        with (
            patch.object(component, "convert_to_string", return_value="hello"),
            patch.object(component, "get_properties_from_source_component", return_value=(None, None, None, None)),
            patch.object(component, "is_connected_to_chat_input", return_value=False),
            patch.object(component, "_build_source", return_value=MagicMock()),
            patch.object(component, "send_message", side_effect=fake_send_message) as mock_send,
            patch.object(component, "_update_stored_message", new_callable=AsyncMock) as mock_update,
            patch.object(component, "_send_message_event", new_callable=AsyncMock) as mock_send_event,
        ):
            result = await component.message_response()

            assert result.properties.usage == usage
            assert len(sent_messages) == 1
            assert sent_messages[0].properties.usage == usage
            mock_send.assert_called_once()
            mock_update.assert_not_called()
            mock_send_event.assert_not_called()

    @pytest.mark.asyncio
    async def test_non_streamed_single_insert_single_event_and_insert_shape(self):
        """Full send_message flow: 1 astore_message, 0 aupdate_messages, 1 add_message event with usage."""
        usage = Usage(input_tokens=100, output_tokens=50, total_tokens=150)
        vertex = _make_vertex(accumulate_return=usage)

        component = _make_chat_output(should_store_message=True, vertex=vertex)
        component.session_id = "test-session"
        event_manager = MagicMock()
        component._event_manager = event_manager

        stored_inputs: list[Message] = []

        async def fake_astore_message(msg: Message, **_kwargs):
            stored_inputs.append(msg)
            persisted = msg.model_copy()
            persisted.data = dict(msg.data)
            persisted.id = "stored-id-1"
            return [persisted]

        with (
            patch.object(component, "convert_to_string", return_value="hello"),
            patch.object(component, "get_properties_from_source_component", return_value=(None, None, None, None)),
            patch.object(component, "is_connected_to_chat_input", return_value=False),
            patch.object(component, "_build_source", return_value=Source()),
            patch(
                "lfx.custom.custom_component.component.astore_message",
                side_effect=fake_astore_message,
            ) as mock_store,
            patch(
                "lfx.custom.custom_component.component.aupdate_messages",
                new_callable=AsyncMock,
            ) as mock_aupdate,
        ):
            result = await component.message_response()

        assert result.properties.usage == usage
        # Exactly one INSERT, zero UPDATEs
        mock_store.assert_called_once()
        mock_aupdate.assert_not_called()
        # Preserves INSERT shape: properties dict retains all keys (including usage) and content_blocks is intact
        stored_msg = stored_inputs[0]
        raw_properties = stored_msg.properties.model_dump()
        assert raw_properties["usage"] == usage.model_dump()
        assert "source" in raw_properties
        assert stored_msg.content_blocks == result.content_blocks
        # Exactly one add_message event emitted, already carrying the accumulated usage
        event_manager.on_message.assert_called_once()
        emitted_payload = event_manager.on_message.call_args.kwargs["data"]
        assert emitted_payload["properties"]["usage"] == usage.model_dump()
        assert emitted_payload["id"] == "stored-id-1"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("should_store", [True, False])
    async def test_shared_upstream_message_is_not_mutated_with_usage(self, *, should_store: bool):
        """Reusing an upstream Message must not mutate its properties.usage for other consumers."""
        original_usage = Usage(input_tokens=5, output_tokens=3, total_tokens=8)
        accumulated_usage = Usage(input_tokens=100, output_tokens=50, total_tokens=150)

        upstream_message = Message(text="hello", session_id="test-session")
        upstream_message.properties.usage = original_usage

        vertex = _make_vertex(accumulate_return=accumulated_usage)
        component = _make_chat_output(
            should_store_message=should_store,
            vertex=vertex,
            input_value=upstream_message,
        )
        component.session_id = "test-session"

        async def fake_send_message(msg: Message) -> Message:
            stored = msg.model_copy()
            stored.data = dict(msg.data)
            stored.id = "stored-id-2"
            return stored

        with (
            patch.object(component, "convert_to_string", return_value="hello"),
            patch.object(component, "get_properties_from_source_component", return_value=(None, None, None, None)),
            patch.object(component, "is_connected_to_chat_input", return_value=False),
            patch.object(component, "_build_source", return_value=MagicMock()),
            patch.object(component, "send_message", side_effect=fake_send_message),
            patch.object(component, "_update_stored_message", new_callable=AsyncMock) as mock_update,
        ):
            result = await component.message_response()

        assert result.properties.usage == accumulated_usage
        assert upstream_message.properties.usage == original_usage
        assert result is not upstream_message
        mock_update.assert_not_called()

    @pytest.mark.asyncio
    async def test_streaming_path_still_updates_stored_message_after_send(self):
        """When text_stream is set, usage must still be accumulated and updated after streaming."""
        usage = Usage(input_tokens=40, output_tokens=60, total_tokens=100)
        vertex = _make_vertex(accumulate_return=usage)

        component = _make_chat_output(should_store_message=True, vertex=vertex)
        component.session_id = "test-session"

        call_order: list[str] = []

        def track_accumulate():
            call_order.append("accumulate")
            return usage

        vertex._accumulate_upstream_token_usage.side_effect = track_accumulate

        stored_message = Message(text="hello", id="streamed-id")
        updated_message = Message(text="hello", id="streamed-id")
        updated_message.properties.usage = usage

        async def fake_send_message(msg: Message) -> Message:
            call_order.append("send_message")
            assert msg.text_stream is not None
            assert msg.properties.usage is None
            return stored_message

        with (
            patch.object(component, "convert_to_string", return_value=iter(["hel", "lo"])),
            patch.object(component, "get_properties_from_source_component", return_value=(None, None, None, None)),
            patch.object(component, "is_connected_to_chat_input", return_value=False),
            patch.object(component, "_build_source", return_value=MagicMock()),
            patch.object(component, "send_message", side_effect=fake_send_message),
            patch.object(
                component, "_update_stored_message", new_callable=AsyncMock, return_value=updated_message
            ) as mock_update,
            patch.object(component, "_send_message_event", new_callable=AsyncMock) as mock_send_event,
        ):
            result = await component.message_response()

            assert call_order == ["send_message", "accumulate"]
            assert result.properties.usage == usage
            mock_update.assert_called_once()
            mock_send_event.assert_called_once_with(updated_message, id_="streamed-id")

    @pytest.mark.asyncio
    async def test_ephemeral_run_sets_usage_without_db_update(self):
        """Ephemeral runs attach usage and emit one event without calling aupdate_messages."""
        usage = Usage(input_tokens=12, output_tokens=8, total_tokens=20)
        vertex = _make_vertex(accumulate_return=usage)

        component = _make_chat_output(should_store_message=True, vertex=vertex)
        component.session_id = "test-session"
        event_manager = MagicMock()
        component._event_manager = event_manager

        async def fake_astore_ephemeral(msg: Message, **_kwargs):
            return [msg]

        with (
            patch.object(component, "convert_to_string", return_value="hello"),
            patch.object(component, "get_properties_from_source_component", return_value=(None, None, None, None)),
            patch.object(component, "is_connected_to_chat_input", return_value=False),
            patch.object(component, "_build_source", return_value=Source()),
            patch("lfx.memory.flow_context.should_persist_messages", return_value=False),
            patch("lfx.custom.custom_component.component.astore_message", side_effect=fake_astore_ephemeral),
            patch("lfx.custom.custom_component.component.aupdate_messages", new_callable=AsyncMock) as mock_aupdate,
        ):
            result = await component.message_response()

        assert result.properties.usage == usage
        mock_aupdate.assert_not_called()
        event_manager.on_message.assert_called_once()
        emitted_payload = event_manager.on_message.call_args.kwargs["data"]
        assert emitted_payload["properties"]["usage"] == usage.model_dump()
