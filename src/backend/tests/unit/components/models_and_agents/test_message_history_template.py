from uuid import uuid4

import pytest
from langflow.memory import aadd_messages
from langflow.schema.message import Message
from lfx.components.models_and_agents.memory import MemoryComponent
from lfx.memory.flow_context import (
    reset_current_flow_id,
    reset_current_message_owner_id,
    set_current_flow_id,
    set_current_message_owner_id,
)


@pytest.fixture
async def stored_session(client):  # noqa: ARG001
    """Store two messages and bind the flow and owner scope that reads them back."""
    flow_id, user_id = uuid4(), uuid4()
    session_id = f"message-history-template-{uuid4()}"
    messages = [
        Message(text="hello", sender="User", sender_name="Ana", session_id=session_id),
        Message(text="hi there", sender="Machine", sender_name="AI", session_id=session_id),
    ]
    stored = await aadd_messages(messages, flow_id=flow_id, user_id=user_id)

    flow_token = set_current_flow_id(flow_id)
    owner_token = set_current_message_owner_id(user_id)
    try:
        yield session_id, stored
    finally:
        reset_current_message_owner_id(owner_token)
        reset_current_flow_id(flow_token)


def _history(session_id: str, template: str) -> MemoryComponent:
    component = MemoryComponent()
    component.set(mode="Retrieve", session_id=session_id, template=template)
    return component


async def test_retrieve_renders_top_level_message_fields(stored_session):
    session_id, stored = stored_session

    result = await _history(session_id, "{sender_name}: {text}").retrieve_messages_as_text()

    assert result.text == "Ana: hello\nAI: hi there"

    with_ids = await _history(session_id, "{id}|{text!r}|{sender:>8}").retrieve_messages_as_text()

    assert with_ids.text == f"{stored[0].id}|'hello'|    User\n{stored[1].id}|'hi there'| Machine"


@pytest.mark.parametrize(
    "template",
    [
        "{id.__class__.__name__}",
        "{id.hex}",
        "{properties[source]}",
        "{data[text]}",
        "{text:{id.hex}}",
    ],
)
async def test_retrieve_rejects_templates_that_read_through_a_field(stored_session, template):
    session_id, _ = stored_session

    with pytest.raises(ValueError, match=r"Error formatting template: Templates only support top-level field names\."):
        await _history(session_id, template).retrieve_messages_as_text()
