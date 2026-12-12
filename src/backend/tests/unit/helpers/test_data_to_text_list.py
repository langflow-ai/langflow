from uuid import UUID

import pytest
from langflow.helpers.data import data_to_text_list, messages_to_text
from langflow.schema.message import Message
from lfx.schema import Data


@pytest.mark.parametrize(
    ("template", "data", "expected_text"),
    [
        # Test basic string data
        (
            "Text: {text}",
            Data(text="Hello"),
            ["Text: Hello"],
        ),
        # Test dictionary data
        (
            "{name} is {age} years old",
            Data(data={"name": "Alice", "age": 25}),
            ["Alice is 25 years old"],
        ),
        # Test list of Data objects
        (
            "{name} is {age} years old",
            [
                Data(data={"name": "Alice", "age": 25}),
                Data(data={"name": "Bob", "age": 30}),
            ],
            ["Alice is 25 years old", "Bob is 30 years old"],
        ),
        # Test nested data dictionary
        (
            "User: {text}",
            Data(data={"data": {"text": "Hello World"}}),
            ["User: Hello World"],
        ),
        # Test error message in data
        (
            "Error: {text}",
            Data(data={"error": "Something went wrong"}),
            ["Error: Something went wrong"],
        ),
        # Test non-Data object conversion
        (
            "Value: {text}",
            Data(text="Simple string"),
            ["Value: Simple string"],
        ),
    ],
)
def test_data_to_text_list_parametrized(template, data, expected_text):
    """Test various input combinations for data_to_text_list."""
    result = data_to_text_list(template, data)
    assert result[0] == expected_text
    assert all(isinstance(d, Data) for d in result[1])


def test_data_to_text_list_none_data():
    """Test handling of None data input."""
    result = data_to_text_list("template", None)
    assert result == ([], [])


def test_data_to_text_list_none_template():
    """Test handling of None template input."""
    with pytest.raises(ValueError, match="Template must be a string, but got None"):
        data_to_text_list(None, Data(text="test"))


def test_data_to_text_list_invalid_template_type():
    """Test handling of invalid template type."""
    with pytest.raises(TypeError, match="Template must be a string, but got"):
        data_to_text_list(123, Data(text="test"))


def test_data_to_text_list_missing_key():
    """Test handling of missing template key."""
    template = "Hello {missing_key}"
    data = Data(data={"existing_key": "value"})
    # Should not raise KeyError due to defaultdict
    result = data_to_text_list(template, data)
    assert result == (["Hello "], [data])


def test_data_to_text_list_empty_data_dict():
    """Test handling of empty data dictionary."""
    template = "Hello {text}"
    data = Data(data={})
    result = data_to_text_list(template, data)
    assert result == (["Hello "], [data])


def test_data_to_text_list_mixed_data_types():
    """Test handling of mixed data types in list."""
    template = "Item: {text}"
    data = [
        Data(text="First"),
        "Second",
        Data(data={"text": "Third"}),
        123,
    ]
    result = data_to_text_list(template, data)
    expected_texts = [
        "Item: First",
        "Item: Second",
        "Item: Third",
        "Item: 123",
    ]
    assert result[0] == expected_texts
    assert len(result[1]) == 4
    assert all(isinstance(d, Data) for d in result[1])


def test_data_to_text_list_complex_nested_data():
    """Test handling of complex nested data structures."""
    template = "Name: {name}, Info: {text}, Status: {status}"
    data = Data(data={"name": "Test", "data": {"text": "Nested text", "status": "active"}})
    result = data_to_text_list(template, data)
    expected = (["Name: Test, Info: Nested text, Status: active"], [data])
    assert result == expected


def test_data_to_text_list_empty_template():
    """Test handling of empty template string."""
    data = Data(data={"key": "value"})
    result = data_to_text_list("", data)
    assert result == ([""], [data])


def test_data_to_text_list_string_data():
    """Test handling of string data in Data object."""
    template = "Message: {text}"
    data = Data(data={"text": "Direct string"})
    result = data_to_text_list(template, data)
    assert result == (["Message: Direct string"], [data])


@pytest.mark.parametrize(
    "template",
    ["{id.__class__.__name__}", "{id.hex}", "{properties[source]}", "{data[text]}", "{text:{id.hex}}"],
)
def test_data_to_text_list_rejects_nested_fields(template):
    """A template field may not read an attribute or an item of a value."""
    data = Data(data={"id": UUID("12345678-1234-5678-1234-567812345678"), "text": "hi", "properties": {"source": "a"}})

    with pytest.raises(ValueError, match=r"Error formatting template: Templates only support top-level field names\."):
        data_to_text_list(template, data)


def test_data_to_text_list_keeps_conversions_and_format_specifiers():
    """Conversions, format specifiers and escaped braces render as before."""
    data = Data(data={"id": UUID("12345678-1234-5678-1234-567812345678"), "text": "hi", "count": 7})

    result = data_to_text_list("{id}|{text!r}|{text:>4}|{count:03d}|{{text}}", data)

    assert result[0] == ["12345678-1234-5678-1234-567812345678|'hi'|  hi|007|{text}"]


def test_messages_to_text_renders_top_level_fields():
    """Message fields render by name, and the whole message is available as {data}."""
    message = Message(text="hi", sender="User", sender_name="Ana", session_id="s")

    assert messages_to_text("{sender_name}: {text}", [message, message]) == "Ana: hi\nAna: hi"
    assert "'text': 'hi'" in messages_to_text("{data}", message)


@pytest.mark.parametrize("template", ["{timestamp.__class__}", "{data[text]}", "{properties[source]}"])
def test_messages_to_text_rejects_nested_fields(template):
    """A template field may not read an attribute or an item of a message value."""
    message = Message(text="hi", sender="User", sender_name="Ana", session_id="s")

    with pytest.raises(ValueError, match=r"Templates only support top-level field names\."):
        messages_to_text(template, message)
