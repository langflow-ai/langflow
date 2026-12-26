from collections.abc import Generator
from typing import Any

import orjson
from fastapi.encoders import jsonable_encoder

from lfx.base.io.chat import ChatComponent
from lfx.helpers.data import safe_convert
from lfx.inputs.inputs import BoolInput, DropdownInput, HandleInput, MessageTextInput
from lfx.memory.flow_context import reset_messages_persist, set_messages_persist
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame
from lfx.schema.message import Message
from lfx.schema.properties import Source
from lfx.template.field.base import Output
from lfx.utils.constants import (
    MESSAGE_SENDER_AI,
    MESSAGE_SENDER_NAME_AI,
    MESSAGE_SENDER_USER,
)


class ChatOutput(ChatComponent):
    display_name = "Chat Output"
    description = "Display a chat message in the Playground."
    documentation: str = "https://docs.langflow.org/chat-input-and-output"
    icon = "MessagesSquare"
    name = "ChatOutput"
    minimized = True

    inputs = [
        HandleInput(
            name="input_value",
            display_name="Inputs",
            info="Message to be passed as output.",
            input_types=["Data", "JSON", "DataFrame", "Table", "Message"],
            required=True,
        ),
        BoolInput(
            name="should_store_message",
            display_name="Store Messages",
            info="Store the message in the history.",
            value=True,
            advanced=True,
        ),
        DropdownInput(
            name="sender",
            display_name="Sender Type",
            options=[MESSAGE_SENDER_AI, MESSAGE_SENDER_USER],
            value=MESSAGE_SENDER_AI,
            advanced=True,
            info="Type of sender.",
        ),
        MessageTextInput(
            name="sender_name",
            display_name="Sender Name",
            info="Name of the sender.",
            value=MESSAGE_SENDER_NAME_AI,
            advanced=True,
        ),
        MessageTextInput(
            name="session_id",
            display_name="Session ID",
            info="The session ID of the chat. If empty, the current session ID parameter will be used.",
            advanced=True,
        ),
        MessageTextInput(
            name="context_id",
            display_name="Context ID",
            info="The context ID of the chat. Adds an extra layer to the local memory.",
            value="",
            advanced=True,
        ),
        MessageTextInput(
            name="data_template",
            display_name="Data Template",
            value="{text}",
            advanced=True,
            info="Template to convert Data to Text. If left empty, it will be dynamically set to the Data's text key.",
        ),
        BoolInput(
            name="clean_data",
            display_name="Basic Clean Data",
            value=True,
            advanced=True,
            info="Whether to clean data before converting to string.",
        ),
    ]
    outputs = [
        Output(
            display_name="Output Message",
            name="message",
            method="message_response",
        ),
    ]

    def _build_source(self, id_: str | None, display_name: str | None, source: str | None) -> Source:
        source_dict = {}
        if id_:
            source_dict["id"] = id_
        if display_name:
            source_dict["display_name"] = display_name
        if source:
            # Handle case where source is a ChatOpenAI object
            if hasattr(source, "model_name"):
                source_dict["source"] = source.model_name
            elif hasattr(source, "model"):
                source_dict["source"] = str(source.model)
            else:
                source_dict["source"] = str(source)
        return Source(**source_dict)

    async def build_results(self):
        if self.should_store_message or getattr(self, "_event_manager", None) is None:
            return await super().build_results()

        # Keep chat history disabled while the base build reports delivery failures.
        token = set_messages_persist(persist=False)
        try:
            return await super().build_results()
        finally:
            reset_messages_persist(token)

    async def message_response(self) -> Message:
        # First convert the input to string if needed
        text = self.convert_to_string()

        # Get source properties
        source, _, display_name, source_id = self.get_properties_from_source_component()

        input_message = (
            self.input_value
            if isinstance(self.input_value, Message) and not self.is_connected_to_chat_input()
            else None
        )
        session_id = (
            self.session_id
            or (input_message.session_id if input_message is not None else None)
            or (self.graph.session_id if hasattr(self, "graph") else None)
            or ""
        )
        emit_ephemeral = (
            bool(session_id) and not self.should_store_message and getattr(self, "_event_manager", None) is not None
        )
        if input_message is None:
            message = Message(text=text)
        else:
            message = input_message
            if emit_ephemeral:
                message = input_message.model_copy(
                    update={"data": input_message.data.copy(), "properties": input_message.properties.model_copy()}
                )
            message.text = text

        message.sender = self.sender
        message.sender_name = self.sender_name
        message.session_id = session_id
        message.context_id = self.context_id
        message.flow_id = self.graph.flow_id if hasattr(self, "graph") else None
        message.properties.source = self._build_source(source_id, display_name, source)

        # Give the Playground a fresh delivery ID so it cannot replace an upstream history entry.
        original_id = message.data.pop("id", None) if emit_ephemeral else None
        token = set_messages_persist(persist=False) if emit_ephemeral else None
        try:
            if message.session_id and (self.should_store_message or emit_ephemeral):
                message = await self.send_message(message)
                if self.should_store_message:
                    self.message.value = message

            # Streaming captures usage from chunks, so apply the upstream totals afterward.
            if hasattr(self, "_vertex") and self._vertex is not None:
                accumulated_usage = self._vertex._accumulate_upstream_token_usage()  # noqa: SLF001
                if accumulated_usage:
                    message.properties.usage = accumulated_usage
                    if (self.should_store_message or emit_ephemeral) and message.get_id():
                        if self.should_store_message:
                            message = await self._update_stored_message(message)
                        message_id = message.get_id()
                        await self._send_message_event(message, id_=str(message_id) if message_id is not None else None)
        finally:
            if token is not None:
                reset_messages_persist(token)

        # Only the events use the delivery ID. Preserve the graph result's original identity.
        if emit_ephemeral:
            if original_id is None:
                message.data.pop("id", None)
            else:
                message.data["id"] = original_id

        self.status = message
        return message

    def _serialize_data(self, data: Data) -> str:
        """Serialize Data object to JSON string."""
        # Convert data.data to JSON-serializable format
        serializable_data = jsonable_encoder(data.data)
        # Serialize with orjson, enabling pretty printing with indentation
        json_bytes = orjson.dumps(serializable_data, option=orjson.OPT_INDENT_2)
        # Convert bytes to string and wrap in Markdown code blocks
        return "```json\n" + json_bytes.decode("utf-8") + "\n```"

    def _validate_input(self) -> None:
        """Validate the input data and raise ValueError if invalid."""
        if self.input_value is None:
            msg = "Input data cannot be None"
            raise ValueError(msg)
        if isinstance(self.input_value, list) and not all(
            isinstance(item, Message | Data | DataFrame | str) for item in self.input_value
        ):
            invalid_types = [
                type(item).__name__
                for item in self.input_value
                if not isinstance(item, Message | Data | DataFrame | str)
            ]
            msg = f"Expected Data or DataFrame or Message or str, got {invalid_types}"
            raise TypeError(msg)
        if not isinstance(
            self.input_value,
            Message | Data | DataFrame | str | list | Generator | type(None),
        ):
            type_name = type(self.input_value).__name__
            msg = f"Expected Data or DataFrame or Message or str, Generator or None, got {type_name}"
            raise TypeError(msg)

    def convert_to_string(self) -> str | Generator[Any, None, None]:
        """Convert input data to string with proper error handling."""
        self._validate_input()
        clean_data: bool = getattr(self, "clean_data", False)
        if isinstance(self.input_value, list):
            return "\n".join([safe_convert(item, clean_data=clean_data) for item in self.input_value])
        if isinstance(self.input_value, Generator):
            return self.input_value
        return safe_convert(self.input_value, clean_data=clean_data)
