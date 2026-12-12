from uuid import UUID

import pytest
from lfx.helpers.data import data_to_text, data_to_text_list
from lfx.schema.data import Data

MESSAGE_ID = UUID("12345678-1234-5678-1234-567812345678")


def _stored_message() -> Data:
    return Data(data={"id": MESSAGE_ID, "text": "hi", "sender_name": "User", "properties": {"source": "chat"}})


def test_top_level_fields_render_as_before():
    data = _stored_message()

    assert data_to_text("{sender_name}: {text} ({id})", data) == "User: hi (12345678-1234-5678-1234-567812345678)"
    assert data_to_text("{text!r}|{text:>4}|{{text}}", data) == "'hi'|  hi|{text}"
    assert data_to_text_list("Hello {missing_key}", data) == (["Hello "], [data])


@pytest.mark.parametrize(
    "template",
    [
        "{id.__class__.__name__}",
        "{id.hex}",
        "{properties[source]}",
        "{data[text]}",
        "{text:{id.hex}}",
        "{missing_key.attribute}",
    ],
)
def test_template_cannot_read_through_a_value(template):
    with pytest.raises(ValueError, match=r"Error formatting template: Templates only support top-level field names\."):
        data_to_text_list(template, _stored_message())


def test_refused_template_does_not_render_any_item():
    with pytest.raises(ValueError, match="top-level field names") as raised:
        data_to_text("{text} {id.__class__.__name__}", [_stored_message(), _stored_message()])

    assert "UUID" not in str(raised.value)
    assert "{id.__class__.__name__}" in str(raised.value)


@pytest.mark.parametrize("template", ["{}", "{0}"])
def test_positional_fields_still_fail_as_a_formatting_error(template):
    with pytest.raises(ValueError, match="Error formatting template: Format string contains positional fields"):
        data_to_text_list(template, _stored_message())
