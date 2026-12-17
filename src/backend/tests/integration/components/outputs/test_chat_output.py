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
from lfx.custom import Component
from lfx.events.event_manager import create_default_event_manager
from lfx.exceptions.component import ComponentBuildError
from lfx.graph import Graph
from lfx.io import HandleInput, IntInput, Output
from lfx.memory.flow_context import reset_messages_persist, set_messages_persist, should_persist_messages
from lfx.schema.message import Message
from lfx.schema.properties import Properties, Usage
from sqlmodel import select

from tests.integration.utils import run_single_component


class UsageSource(Component):
    inputs = [HandleInput(name="message", input_types=["Message"]), IntInput(name="input_tokens")]
    outputs = [Output(name="response", method="respond")]

    def respond(self) -> Message:
        self._token_usage = Usage(input_tokens=self.input_tokens, output_tokens=2, total_tokens=self.input_tokens + 2)
        return self.message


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
    output = graph.get_vertex(chat_output.get_id()).built_object["message"]
    assert output.text == text
    if store_messages:
        assert str(output.get_id()) == reply["id"]
    else:
        assert output.get_id() is None
    if stream:
        assert messages[0]["id"] == reply["id"]
        assert reply["properties"]["state"] == "complete"
        tokens = [event["data"] for event in events if event["event"] == "token"]
        assert tokens == [{"chunk": chunk, "id": reply["id"]} for chunk in chunks]


@pytest.mark.parametrize("store_messages", [False, True], ids=["ephemeral", "stored"])
async def test_chat_output_emits_accumulated_stream_usage(active_user, store_messages):
    session_id = f"chat-output-usage-{uuid4()}"
    user_id = str(active_user.id)
    chunks = ("hello", " world")

    async def stream_chunks():
        yield AIMessageChunk(content=chunks[0])
        yield AIMessageChunk(
            content=chunks[1], usage_metadata={"input_tokens": 7, "output_tokens": 2, "total_tokens": 9}
        )

    first = UsageSource(message=Message(text=stream_chunks()), input_tokens=3)
    second = UsageSource(input_tokens=7).set(message=first.respond)
    output = ChatOutput(session_id=session_id, should_store_message=store_messages).set(input_value=second.respond)
    graph = Graph(first, output, flow_id=str(uuid4()), user_id=user_id)
    queue = asyncio.Queue()

    async for _ in graph.async_start(user_id=user_id, event_manager=create_default_event_manager(queue)):
        pass

    events = [json.loads(queue.get_nowait()[1]) for _ in range(queue.qsize())]
    messages = [event["data"] for event in events if event["event"] == "add_message"]
    reply = messages[-1]
    reply_id = reply["id"]
    assert reply_id
    assert all(message["id"] == reply_id for message in messages)
    assert [event["data"] for event in events if event["event"] == "token"] == [
        {"chunk": chunk, "id": reply_id} for chunk in chunks
    ]
    assert reply["text"] == "hello world"
    assert reply["properties"]["state"] == "complete"
    aggregate = Usage(input_tokens=10, output_tokens=4, total_tokens=14)
    assert Usage.model_validate(reply["properties"]["usage"]) == aggregate
    result = graph.get_vertex(output.get_id()).built_object["message"]
    assert result.properties.usage == aggregate
    async with session_scope() as session:
        rows = (await session.exec(select(MessageTable).where(MessageTable.session_id == session_id))).all()
    if store_messages:
        assert [str(row.id) for row in rows] == [reply_id]
        assert Properties.model_validate(rows[0].properties).usage == aggregate
        assert str(result.get_id()) == reply_id
    else:
        assert rows == []
        assert result.get_id() is None


async def test_stored_chat_output_accepts_an_ephemeral_chat_output_result(active_user):
    session_id = f"chained-chat-output-{uuid4()}"
    user_id = str(active_user.id)
    upstream = ChatOutput(input_value="hello", should_store_message=False)
    downstream = ChatOutput().set(input_value=upstream.message_response)
    graph = Graph(upstream, downstream, flow_id=str(uuid4()), user_id=user_id)
    graph.session_id = session_id
    queue = asyncio.Queue()
    event_manager = create_default_event_manager(queue)

    async for _ in graph.async_start(user_id=user_id, event_manager=event_manager):
        pass

    first_result = graph.get_vertex(upstream.get_id()).built_object["message"]
    second_result = graph.get_vertex(downstream.get_id()).built_object["message"]
    assert first_result.text == second_result.text == "hello"
    assert first_result.get_id() is None
    async with session_scope() as session:
        rows = (await session.exec(select(MessageTable).where(MessageTable.session_id == session_id))).all()
    assert len(rows) == 1
    events = [json.loads(queue.get_nowait()[1]) for _ in range(queue.qsize())]
    messages = [event["data"] for event in events if event["event"] == "add_message"]
    assert len(messages) == 2
    assert messages[0]["id"]
    assert messages[0]["id"] != messages[1]["id"]
    assert str(rows[0].id) == str(second_result.get_id()) == messages[1]["id"]


@pytest.mark.parametrize(
    ("store_messages", "stream"),
    [(False, False), (False, True), (True, False)],
    ids=["ephemeral", "ephemeral-stream", "stored"],
)
async def test_chat_output_delivery_failure_respects_store_messages(active_user, store_messages, stream):
    def fail_to_deliver(*, manager, event_type, data):  # noqa: ARG001
        msg = "test delivery failure"
        raise RuntimeError(msg)

    session_id = f"chat-output-error-{uuid4()}"
    user_id = str(active_user.id)
    input_value = (AIMessageChunk(content=part) for part in ("hello", " world")) if stream else "hello"
    chat_output = ChatOutput(input_value=input_value, should_store_message=store_messages)
    graph = Graph(chat_output, chat_output, flow_id=str(uuid4()), user_id=user_id)
    graph.session_id = session_id
    queue = asyncio.Queue()
    event_manager = create_default_event_manager(queue)
    event_manager.register_event("on_message", "add_message", fail_to_deliver)

    with pytest.raises(ComponentBuildError, match="test delivery failure"):
        async for _ in graph.async_start(user_id=user_id, event_manager=event_manager):
            pass

    events = [json.loads(queue.get_nowait()[1]) for _ in range(queue.qsize())]
    errors = [event["data"] for event in events if event["event"] == "error"]
    assert len(errors) == 1
    assert errors[0]["session_id"] == session_id
    assert errors[0]["id"]
    async with session_scope() as session:
        rows = (await session.exec(select(MessageTable).where(MessageTable.session_id == session_id))).all()
    assert [row.category for row in rows] == (["error"] if store_messages else [])


@pytest.mark.parametrize("incoming_id", [None, "upstream-id"])
@pytest.mark.parametrize("outer_persistence", [True, False])
@pytest.mark.parametrize("delivery_fails", [False, True])
async def test_ephemeral_chat_output_restores_persistence_scope(
    outer_persistence, delivery_fails, incoming_id, monkeypatch
):
    def deliver(*, manager, event_type, data):  # noqa: ARG001
        assert not should_persist_messages()
        delivered.append(data)
        if delivery_fails:
            msg = "test delivery failure"
            raise RuntimeError(msg)

    delivered = []
    input_value = Message(text="hello", id=incoming_id)
    original_input = input_value.model_dump()

    output = ChatOutput(input_value=input_value, session_id="test-session", should_store_message=False)
    monkeypatch.setattr(output, "is_connected_to_chat_input", lambda: False)
    event_manager = create_default_event_manager()
    event_manager.register_event("on_message", "add_message", deliver)
    output.set_event_manager(event_manager)

    token = set_messages_persist(outer_persistence)
    try:
        with pytest.raises(RuntimeError, match="test delivery failure") if delivery_fails else nullcontext():
            result = await output.message_response()
            assert result.get_id() == incoming_id
        assert should_persist_messages() is outer_persistence
    finally:
        reset_messages_persist(token)

    assert len(delivered) == 1
    assert delivered[0]["id"]
    if incoming_id:
        assert delivered[0]["id"] == incoming_id
    assert input_value.model_dump() == original_input


async def test_chat_output_without_session_does_not_dispatch():
    queue = asyncio.Queue()
    output = ChatOutput(input_value="hello", should_store_message=False)
    output.set_event_manager(create_default_event_manager(queue))

    message = await output.message_response()

    assert message.text == "hello"
    assert message.get_id() is None
    assert queue.empty()
