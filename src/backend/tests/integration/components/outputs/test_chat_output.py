import asyncio
import json
from contextlib import nullcontext
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessageChunk
from langflow.memory import aget_messages
from langflow.services.database.models.message.model import MessageTable
from langflow.services.deps import session_scope
from lfx.components.input_output import ChatOutput
from lfx.events.event_manager import create_default_event_manager
from lfx.graph import Graph
from lfx.memory.flow_context import reset_messages_persist, set_messages_persist, should_persist_messages
from lfx.schema.message import Message
from sqlmodel import select

from tests.integration.utils import run_single_component


async def test_string(active_user):
    outputs = await run_single_component(ChatOutput, inputs={"input_value": "hello"}, user_id=str(active_user.id))
    assert isinstance(outputs["message"], Message)
    assert outputs["message"].text == "hello"
    assert outputs["message"].sender == "Machine"
    assert outputs["message"].sender_name == "AI"


async def test_message(active_user):
    outputs = await run_single_component(
        ChatOutput, inputs={"input_value": Message(text="hello")}, user_id=str(active_user.id)
    )
    assert isinstance(outputs["message"], Message)
    assert outputs["message"].text == "hello"
    assert outputs["message"].sender == "Machine"
    assert outputs["message"].sender_name == "AI"


async def test_do_not_store_message(active_user):
    session_id = "test-session-id"
    flow_id, user_id = str(uuid4()), str(active_user.id)
    outputs = await run_single_component(
        ChatOutput,
        inputs={"input_value": Message(text="hello"), "should_store_message": True},
        session_id=session_id,
        flow_id=flow_id,
        user_id=user_id,
    )
    assert isinstance(outputs["message"], Message)
    assert outputs["message"].text == "hello"

    assert len(await aget_messages(session_id=session_id, flow_id=flow_id, user_id=user_id)) == 1
    session_id = "test-session-id-another"

    outputs = await run_single_component(
        ChatOutput,
        inputs={"input_value": Message(text="hello"), "should_store_message": False},
        session_id=session_id,
        flow_id=flow_id,
        user_id=user_id,
    )
    assert isinstance(outputs["message"], Message)
    assert outputs["message"].text == "hello"

    assert outputs["message"].get_id() is None
    assert len(await aget_messages(session_id=session_id, flow_id=flow_id, user_id=user_id)) == 0


@pytest.mark.parametrize(
    ("store_messages", "stream"),
    [(False, None), (False, "sync"), (False, "async"), (True, None)],
    ids=["ephemeral", "ephemeral-sync-stream", "ephemeral-async-stream", "stored"],
)
async def test_chat_output_emits_playground_messages(active_user, store_messages, stream):
    session_id = f"chat-output-{uuid4()}"
    flow_id, user_id = str(uuid4()), str(active_user.id)
    text = "hello world"
    chunks = ("hello", " world")

    async def async_chunks():
        for chunk in chunks:
            yield AIMessageChunk(content=chunk)

    if stream == "async":
        input_value = Message(text=async_chunks())
    elif stream == "sync":
        input_value = (AIMessageChunk(content=chunk) for chunk in chunks)
    else:
        input_value = text
    chat_output = ChatOutput(input_value=input_value, session_id=session_id, should_store_message=store_messages)
    graph = Graph(chat_output, chat_output, flow_id=flow_id, user_id=user_id)
    queue = asyncio.Queue()
    event_manager = create_default_event_manager(queue)

    async for _ in graph.async_start(user_id=user_id, event_manager=event_manager):
        pass

    async with session_scope() as session:
        rows = (await session.exec(select(MessageTable).where(MessageTable.session_id == session_id))).all()
    assert [row.text for row in rows] == ([text] if store_messages else [])
    if store_messages:
        assert str(rows[0].user_id) == user_id
        assert str(rows[0].flow_id) == flow_id
    events = [json.loads(queue.get_nowait()[1]) for _ in range(queue.qsize())]
    messages = [event["data"] for event in events if event["event"] == "add_message"]
    assert len(messages) == (2 if stream else 1)
    reply = messages[-1]
    assert reply["text"] == text
    assert reply["session_id"] == session_id
    assert reply["id"]
    if stream:
        assert messages[0]["id"] == reply["id"]
        assert reply["properties"]["state"] == "complete"
        tokens = [event["data"] for event in events if event["event"] == "token"]
        assert tokens == [{"chunk": chunk, "id": reply["id"]} for chunk in chunks]


@pytest.mark.parametrize("outer_persistence", [True, False])
@pytest.mark.parametrize("delivery_fails", [False, True])
async def test_ephemeral_chat_output_restores_persistence_scope(outer_persistence, delivery_fails, monkeypatch):
    def deliver(*, manager, event_type, data):  # noqa: ARG001
        assert not should_persist_messages()
        delivered.append(data)
        if delivery_fails:
            msg = "test delivery failure"
            raise RuntimeError(msg)

    delivered = []
    input_value = Message(text="hello")

    output = ChatOutput(input_value=input_value, session_id="test-session", should_store_message=False)
    monkeypatch.setattr(output, "is_connected_to_chat_input", lambda: False)
    event_manager = create_default_event_manager()
    event_manager.register_event("on_message", "add_message", deliver)
    output.set_event_manager(event_manager)

    token = set_messages_persist(outer_persistence)
    try:
        with pytest.raises(RuntimeError, match="test delivery failure") if delivery_fails else nullcontext():
            await output.message_response()
        assert should_persist_messages() is outer_persistence
    finally:
        reset_messages_persist(token)

    assert len(delivered) == 1
    assert delivered[0]["id"]
    assert input_value.get_id() is None


async def test_chat_output_without_session_does_not_dispatch():
    queue = asyncio.Queue()
    output = ChatOutput(input_value="hello", should_store_message=False)
    output.set_event_manager(create_default_event_manager(queue))

    message = await output.message_response()

    assert message.text == "hello"
    assert message.get_id() is None
    assert queue.empty()
