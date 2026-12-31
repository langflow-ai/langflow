from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from lfx.schema.artifact import ArtifactType
from lfx.utils.schemas import ChatOutputResponse
from pydantic import ValidationError


def test_chat_output_response_coerces_uuid_session_id():
    """Model-level coercion should convert UUID session_id to string."""
    session_id = uuid4()
    response = ChatOutputResponse(message="hello", session_id=session_id, type="text")
    assert response.session_id == str(session_id)


def test_chat_output_response_rejects_non_string_non_uuid_session_id():
    """Non-string/non-UUID session_id should still fail validation."""
    with pytest.raises(ValidationError, match="must be a UUID, string, or None"):
        ChatOutputResponse(message="hello", session_id=123, type="text")


def test_chat_output_response_accepts_none_session_id():
    """None session_id should be accepted as-is."""
    response = ChatOutputResponse(message="hello", session_id=None, type="text")
    assert response.session_id is None


def test_chat_output_response_accepts_string_session_id():
    """String session_id should be accepted unchanged."""
    response = ChatOutputResponse(message="hello", session_id="session-123", type="text")
    assert response.session_id == "session-123"


@pytest.mark.parametrize("invalid_session_id", [{}, [], object()])
def test_chat_output_response_rejects_other_invalid_session_id_types(invalid_session_id):
    """Other non-string/non-UUID session_id types should fail validation."""
    with pytest.raises(ValidationError, match="must be a UUID, string, or None"):
        ChatOutputResponse(message="hello", session_id=invalid_session_id, type="text")


MULTIMODAL_CONTENT = [
    {"type": "text", "text": "Look at\nthis"},
    {"type": "image_url", "image_url": {"url": "https://example.com/cat.png"}},
]


@pytest.mark.parametrize("sender", ["Machine", "User"])
def test_chat_output_response_keeps_list_content_unchanged(sender):
    """List content has no markdown to normalise, so neither sender may alter it."""
    response = ChatOutputResponse(message=MULTIMODAL_CONTENT, sender=sender, type="message")
    assert response.message == MULTIMODAL_CONTENT


def test_chat_output_response_accepts_empty_list_for_ai_sender():
    response = ChatOutputResponse(message=[], sender="Machine", type="message")
    assert response.message == []


@pytest.mark.parametrize(
    ("message", "expected"),
    [("a\nb", "a\n\nb"), ("a\n\nb", "a\n\nb"), ("", "")],
)
def test_chat_output_response_normalises_newlines_for_ai_sender(message, expected):
    response = ChatOutputResponse(message=message, sender="Machine", type="text")
    assert response.message == expected


def test_chat_output_response_leaves_string_untouched_for_other_sender():
    response = ChatOutputResponse(message="a\nb", sender="User", type="text")
    assert response.message == "a\nb"


@pytest.mark.parametrize("content", ["Hello", MULTIMODAL_CONTENT])
def test_from_message_defaults_to_message_artifact_type(content):
    response = ChatOutputResponse.from_message(AIMessage(content=content))
    assert response.message == content
    assert response.type == ArtifactType.MESSAGE
    assert response.sender == "Machine"


def test_from_message_honours_explicit_artifact_type():
    response = ChatOutputResponse.from_message(AIMessage(content="Hello"), artifact_type=ArtifactType.OBJECT)
    assert response.type == ArtifactType.OBJECT


def test_from_message_normalises_files():
    response = ChatOutputResponse.from_message(AIMessage(content="Hi"), files=[{"path": "dir/a.png"}])
    assert response.files == [{"path": "dir/a.png", "name": "a.png", "type": "png"}]


def test_from_message_rejects_invalid_files():
    with pytest.raises(ValidationError, match="Files must be a list of dictionaries"):
        ChatOutputResponse.from_message(AIMessage(content="Hi"), files=["a.png"])
