import pytest
from lfx.components.processing.message_to_data import MessageToDataComponent
from lfx.schema.content_block import ContentBlock
from lfx.schema.content_types import TextContent
from lfx.schema.data import Data
from lfx.schema.message import Message
from pydantic import BaseModel

from tests.base import ComponentTestBaseWithoutClient


def _model_instances(value, path="data"):
    """Return the path of every pydantic model found in a nested value."""
    if isinstance(value, BaseModel):
        return [path]
    if isinstance(value, dict):
        return [found for key, item in value.items() for found in _model_instances(item, f"{path}[{key!r}]")]
    if isinstance(value, list | tuple):
        return [found for index, item in enumerate(value) for found in _model_instances(item, f"{path}[{index}]")]
    return []


class TestMessageToDataComponent(ComponentTestBaseWithoutClient):
    @pytest.fixture
    def component_class(self):
        """Return the component class to test."""
        return MessageToDataComponent

    @pytest.fixture
    def default_kwargs(self):
        """Return the default kwargs for the component."""
        return {"message": Message(text="Hello", sender="User", sender_name="Ana", session_id="session-1")}

    @pytest.fixture
    def file_names_mapping(self):
        """Return an empty list since this component doesn't have version-specific files."""
        return []

    def test_returns_the_message_fields(self, component_class, default_kwargs):
        message = default_kwargs["message"]

        result = component_class(**default_kwargs).convert_message_to_data()

        assert isinstance(result, Data)
        assert not isinstance(result, Message)
        assert set(result.data) == set(message.data)
        assert result.data["text"] == "Hello"
        assert result.data["sender"] == "User"
        assert result.data["sender_name"] == "Ana"
        assert result.data["session_id"] == "session-1"
        assert result.data["timestamp"] == message.data["timestamp"]

    def test_returns_plain_values_instead_of_model_objects(self, component_class):
        message = Message(
            text="Hello",
            content_blocks=[ContentBlock(title="Steps", contents=[TextContent(text="first")])],
        )
        # The message itself holds model objects, which is what makes this test meaningful.
        assert _model_instances(message.data) != []

        result = component_class(message=message).convert_message_to_data()

        assert _model_instances(result.data) == []
        assert result.data["properties"] == message.properties.model_dump()
        assert result.data["content_blocks"] == [block.model_dump() for block in message.content_blocks]

    def test_does_not_share_state_with_the_message(self, component_class, default_kwargs):
        message = default_kwargs["message"]

        result = component_class(**default_kwargs).convert_message_to_data()
        result.data["properties"]["icon"] = "changed"
        result.data["text"] = "changed"

        assert message.properties.icon is None
        assert message.text == "Hello"

    def test_non_message_input_returns_an_error(self, component_class):
        component = component_class(message="not a message")

        result = component.convert_message_to_data()

        assert result.data == {"error": "Error converting Message to Data: Input must be a Message object"}
        assert component.status == "Error converting Message to Data: Input must be a Message object"
