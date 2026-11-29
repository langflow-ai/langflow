from lfx.schema.message import Message
from lfx.schema.schema import LogType, get_type


def _token_stream():
    yield "hello"
    yield " world"


def test_get_type_message_with_generator_text_is_stream():
    message = Message(text=_token_stream())

    assert get_type(message) == LogType.STREAM


def test_get_type_message_with_plain_text_is_message():
    assert get_type(Message(text="hello")) == LogType.MESSAGE


def test_get_type_bare_generator_is_stream():
    assert get_type(_token_stream()) == LogType.STREAM
