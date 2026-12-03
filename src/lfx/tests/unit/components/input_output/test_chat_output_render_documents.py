"""Tests for the ChatOutput "Render Documents" toggle.

The toggle is the flow-level opt-out of the Playground's inline rendering of
model-written diagrams and pages; it reaches the frontend as
``message.properties.render_documents``.
"""

from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from lfx.components.input_output.chat_output import ChatOutput
from lfx.schema.message import Message
from lfx.schema.properties import Properties


def _make_chat_output(**overrides):
    """Create a minimal ChatOutput instance with no graph attached."""
    component = ChatOutput.__new__(ChatOutput)
    component.input_value = "hello"
    component.should_store_message = False
    component.sender = "Machine"
    component.sender_name = "AI"
    component.session_id = ""
    component.context_id = ""
    component.data_template = "{text}"
    component.clean_data = True
    component.render_documents = True
    component._vertex = None
    component._user_id = None
    component.message = MagicMock()
    component.status = None
    for name, value in overrides.items():
        setattr(component, name, value)
    return component


def _stub_graph_lookups(stack: ExitStack, component, *, send_message=None) -> None:
    """Stub only the graph/vertex lookups; message building stays real."""
    stack.enter_context(patch.object(component, "convert_to_string", return_value="hello"))
    stack.enter_context(
        patch.object(component, "get_properties_from_source_component", return_value=(None, None, None, None))
    )
    stack.enter_context(patch.object(component, "is_connected_to_chat_input", return_value=False))
    if send_message is not None:
        stack.enter_context(patch.object(component, "send_message", new_callable=AsyncMock, side_effect=send_message))


class TestRenderDocumentsInput:
    def test_should_expose_a_discoverable_input_defaulting_to_true(self):
        field = next(i for i in ChatOutput.inputs if i.name == "render_documents")

        assert field.display_name == "Render Documents"
        assert field.value is True
        assert field.advanced is False
        assert field.info


class TestRenderDocumentsOnEmittedMessage:
    @pytest.mark.asyncio
    async def test_should_set_true_when_toggle_is_on(self):
        component = _make_chat_output(render_documents=True)

        with ExitStack() as stack:
            _stub_graph_lookups(stack, component)
            result = await component.message_response()

        assert result.properties.render_documents is True

    @pytest.mark.asyncio
    async def test_should_set_false_when_toggle_is_off(self):
        component = _make_chat_output(render_documents=False)

        with ExitStack() as stack:
            _stub_graph_lookups(stack, component)
            result = await component.message_response()

        assert result.properties.render_documents is False

    @pytest.mark.asyncio
    async def test_should_default_to_true_when_input_is_absent(self):
        """Flows saved before the input existed carry no value for it."""
        component = _make_chat_output()
        del component.render_documents

        with ExitStack() as stack:
            _stub_graph_lookups(stack, component)
            result = await component.message_response()

        assert result.properties.render_documents is True

    @pytest.mark.asyncio
    async def test_should_override_incoming_message_flag_when_toggle_is_off(self):
        component = _make_chat_output(render_documents=False)
        component.input_value = Message(text="hello", properties=Properties(render_documents=True))

        with ExitStack() as stack:
            _stub_graph_lookups(stack, component)
            result = await component.message_response()

        assert result.properties.render_documents is False

    @pytest.mark.asyncio
    async def test_should_carry_false_into_the_stored_message(self):
        seen: list[bool] = []

        async def _capture(message):
            seen.append(message.properties.render_documents)
            return message

        component = _make_chat_output(render_documents=False, session_id="s1", should_store_message=True)

        with ExitStack() as stack:
            _stub_graph_lookups(stack, component, send_message=_capture)
            result = await component.message_response()

        assert seen == [False]
        assert result.properties.render_documents is False
        assert result.properties.model_dump()["render_documents"] is False
