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
    {"type": "text", "text": "Look at this"},
    {"type": "image_url", "image_url": {"url": "https://example.com/cat.png"}},
]


def test_chat_output_response_keeps_multimodal_content_for_an_ai_sender():
    """List-form content has no markdown to normalise, so the AI-sender pass must leave it alone."""
    response = ChatOutputResponse(message=MULTIMODAL_CONTENT, sender="Machine", type="message")

    assert response.message == MULTIMODAL_CONTENT


def test_from_message_keeps_multimodal_content():
    """The factory has to accept the list content multimodal messages carry."""
    response = ChatOutputResponse.from_message(AIMessage(content=MULTIMODAL_CONTENT))

    assert response.message == MULTIMODAL_CONTENT
    assert response.type == ArtifactType.MESSAGE


def test_from_message_supplies_the_message_artifact_type():
    """A chat message is a message artifact, so the factory must not leave the required field unset."""
    response = ChatOutputResponse.from_message(AIMessage(content="Hello"))

    assert response.type == ArtifactType.MESSAGE
    assert response.message == "Hello"


def test_from_message_honours_an_explicit_artifact_type():
    """Callers that produce something other than a message can still say so."""
    response = ChatOutputResponse.from_message(AIMessage(content="Hello"), artifact_type=ArtifactType.TEXT)

    assert response.type == ArtifactType.TEXT
