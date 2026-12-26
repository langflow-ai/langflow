import asyncio
import json
from contextlib import closing, nullcontext
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk
from langflow.memory import aget_messages
from langflow.services.database.models.message.model import MessageTable
from langflow.services.deps import get_settings_service, session_scope
from lfx.components.files_and_knowledge.save_file import SaveToFileComponent
from lfx.components.input_output import ChatOutput
from lfx.custom import Component
from lfx.events.event_manager import create_default_event_manager
from lfx.exceptions.component import ComponentBuildError
from lfx.graph import Graph
from lfx.graph.graph.constants import Finish
from lfx.io import HandleInput, IntInput, Output
from lfx.memory.flow_context import (
    get_current_flow_id,
    get_current_message_execution_principal,
    get_current_message_executor_id,
    get_current_message_owner_id,
    reset_messages_persist,
    set_messages_persist,
    should_persist_messages,
)
from lfx.schema.message import Message
from lfx.schema.properties import Properties, Usage
from lfx.services.authorization.base import ExecutionPrincipal
from lfx.utils.file_path_security import StorageNamespaceError, enforce_current_storage_key_scope
from sqlmodel import select

from tests.integration.utils import run_single_component


class UsageSource(Component):
    inputs = [HandleInput(name="message", input_types=["Message"]), IntInput(name="input_tokens")]
    outputs = [Output(name="response", method="respond")]

    def respond(self) -> Message:
        self._token_usage = Usage(input_tokens=self.input_tokens, output_tokens=2, total_tokens=self.input_tokens + 2)
        return self.message


class LocalStreamSave(SaveToFileComponent):
    async def _upload_file(self, file_path, *, appended=False):  # noqa: ARG002
        return None


class StreamAfterConsumer(Component):
    inputs = [HandleInput(name=name, input_types=["Message"]) for name in ("stream", "consumed")]
    outputs = [Output(name="message", method="forward")]

    def forward(self) -> Message:
        return self.stream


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


@pytest.mark.parametrize("order", ["chat-first", "save-first", "siblings"])
@pytest.mark.parametrize("stream_kind", ["sync", "async"])
@pytest.mark.parametrize("chunk_type", [AIMessageChunk, AIMessage])
async def test_shared_stream_reaches_chat_and_save(active_user, tmp_path, monkeypatch, order, stream_kind, chunk_type):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(get_settings_service().settings, "config_dir", tmp_path)
    chunks = [
        chunk_type(content="hello"),
        chunk_type(content=" world", usage_metadata={"input_tokens": 7, "output_tokens": 2, "total_tokens": 9}),
    ]
    source_reads = []
    source_closed = []

    def sync_chunks():
        try:
            assert str(get_current_flow_id()) == str(graph.flow_id)
            assert str(get_current_message_owner_id()) == user_id
            assert str(get_current_message_executor_id()) == user_id
            assert get_current_message_execution_principal() is graph.execution_principal
            assert not should_persist_messages()
            enforce_current_storage_key_scope(f"user-{user_id}/owned-canary.txt")
            with pytest.raises(StorageNamespaceError):
                enforce_current_storage_key_scope(f"user-{uuid4()}/foreign-canary.txt")
            reused = chunks[0].model_copy()
            for chunk in chunks:
                reused.content = chunk.content
                reused.usage_metadata = chunk.usage_metadata
                source_reads.append(reused.content)
                yield reused
        finally:
            source_closed.append(True)

    async def async_chunks():
        yield_from = sync_chunks()
        with closing(yield_from):
            for chunk in yield_from:
                await asyncio.sleep(0)
                yield chunk

    stream = async_chunks() if stream_kind == "async" else sync_chunks()
    first = UsageSource(message=Message(text=stream), input_tokens=3)
    source = UsageSource(input_tokens=7).set(message=first.respond)
    chat = ChatOutput(should_store_message=False)
    save = LocalStreamSave(file_name="reply", local_format="txt", storage_location=[{"name": "Local"}])
    # Component.set appends edges. Connect each input once so a direct edge cannot bypass the ordering gate.
    if order == "chat-first":
        chat.set(input_value=source.respond)
        gate = StreamAfterConsumer().set(stream=source.respond, consumed=chat.message_response)
        save.set(input=gate.forward)
    elif order == "save-first":
        save.set(input=source.respond)
        gate = StreamAfterConsumer().set(stream=source.respond, consumed=save.save_to_file)
        chat.set(input_value=gate.forward)
    else:
        chat.set(input_value=source.respond)
        save.set(input=source.respond)
    assert len(chat.get_edges()) == len(save.get_edges()) == 1

    user_id = str(active_user.id)
    graph = Graph(first, chat, flow_id=str(uuid4()), user_id=user_id)
    graph.add_component(save)
    graph.session_id = str(uuid4())
    graph.execution_principal = ExecutionPrincipal(kind="actor", user_id=user_id)
    graph.persist_messages = False
    queue = asyncio.Queue()
    event_manager = create_default_event_manager(queue)
    if order == "siblings":
        graph.prepare(start_component_id=first.get_id())
        await graph.process(fallback_to_env_vars=False, start_component_id=first.get_id(), event_manager=event_manager)
    else:
        async for _ in graph.async_start(user_id=user_id, event_manager=event_manager):
            pass

    assert source_reads == [chunk.content for chunk in chunks]
    assert source_closed == [True]
    [saved_file] = list(tmp_path.rglob("reply*.txt"))
    assert saved_file.read_bytes() == " ".join(str(chunk) for chunk in chunks).encode()
    events = [json.loads(queue.get_nowait()[1]) for _ in range(queue.qsize())]
    replies = [event["data"] for event in events if event["event"] == "add_message"]
    assert replies[-1]["text"] == "hello world"
    assert replies[-1]["properties"]["usage"] == {"input_tokens": 10, "output_tokens": 4, "total_tokens": 14}
    reply_id = replies[-1]["id"]
    assert reply_id
    assert all(reply["id"] == reply_id for reply in replies)
    assert [event["data"] for event in events if event["event"] == "token"] == [
        {"chunk": chunk.content, "id": reply_id} for chunk in chunks
    ]
    assert graph.get_vertex(chat.get_id()).built_object["message"].get_id() is None
    async with session_scope() as session:
        assert (await session.exec(select(MessageTable).where(MessageTable.session_id == graph.session_id))).all() == []


@pytest.mark.parametrize("scope", ["single", "play-chat", "play-source", "excluded"])
async def test_single_stream_delivers_tokens_before_source_finishes(active_user, scope):
    source_started = asyncio.Event()
    first_token = asyncio.Event()
    loop = asyncio.get_running_loop()

    def token_callback(*, manager, event_type, data):  # noqa: ARG001
        loop.call_soon_threadsafe(first_token.set)

    async def chunks():
        source_started.set()
        yield AIMessageChunk(content="hello")
        await asyncio.wait_for(first_token.wait(), timeout=5)
        yield AIMessageChunk(content=" world")

    source = UsageSource(message=Message(text=chunks()), input_tokens=7)
    chat = ChatOutput(should_store_message=False).set(input_value=source.respond)
    user_id = str(active_user.id)
    graph = Graph(source, chat, flow_id=str(uuid4()), user_id=user_id)
    if scope != "single":
        save = LocalStreamSave().set(input=source.respond)
        graph.add_component(save)
    graph.session_id = str(uuid4())
    event_manager = create_default_event_manager()
    event_manager.register_event("on_token", "token", token_callback)
    stop_id = {"play-chat": chat.get_id(), "play-source": source.get_id()}.get(scope)
    graph.prepare(stop_component_id=stop_id)
    await graph.initialize_run()
    if scope == "excluded":
        graph.conditionally_excluded_vertices.add(save.get_id())
    while not isinstance(await graph.astep(user_id=user_id, event_manager=event_manager), Finish):
        pass
    if scope == "play-source":
        assert not source_started.is_set()
    else:
        assert graph.get_vertex(chat.get_id()).built_object["message"].text == "hello world"


async def test_shared_stream_source_failure_prevents_delivery(active_user, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(get_settings_service().settings, "config_dir", tmp_path)
    source_closed = []

    async def chunks():
        try:
            yield AIMessageChunk(content="hello")
            msg = "synthetic source failure"
            raise RuntimeError(msg)
        finally:
            source_closed.append(True)

    source = UsageSource(message=Message(text=chunks()), input_tokens=7)
    chat = ChatOutput(should_store_message=False).set(input_value=source.respond)
    save = LocalStreamSave(file_name="reply", local_format="txt", storage_location=[{"name": "Local"}]).set(
        input=source.respond
    )
    user_id = str(active_user.id)
    graph = Graph(source, chat, flow_id=str(uuid4()), user_id=user_id)
    graph.add_component(save)
    graph.session_id = str(uuid4())
    queue = asyncio.Queue()
    with pytest.raises(ComponentBuildError, match="synthetic source failure"):
        async for _ in graph.async_start(user_id=user_id, event_manager=create_default_event_manager(queue)):
            pass
    assert source_closed == [True]
    assert not list(tmp_path.rglob("reply*.txt"))
    events = [json.loads(queue.get_nowait()[1])["event"] for _ in range(queue.qsize())]
    assert "add_message" not in events
    assert "token" not in events


@pytest.mark.parametrize("store_first", [False, True])
async def test_chained_chat_outputs_keep_ephemeral_events_separate_from_history(active_user, store_first):
    session_id = f"chained-chat-output-{uuid4()}"
    user_id = str(active_user.id)
    upstream = ChatOutput(input_value="hello", sender_name="First", should_store_message=store_first)
    downstream = ChatOutput(sender_name="Second", should_store_message=not store_first).set(
        input_value=upstream.message_response
    )
    graph = Graph(upstream, downstream, flow_id=str(uuid4()), user_id=user_id)
    graph.session_id = session_id
    queue = asyncio.Queue()
    event_manager = create_default_event_manager(queue)

    async for _ in graph.async_start(user_id=user_id, event_manager=event_manager):
        pass

    first_result = graph.get_vertex(upstream.get_id()).built_object["message"]
    second_result = graph.get_vertex(downstream.get_id()).built_object["message"]
    assert first_result.text == second_result.text == "hello"
    async with session_scope() as session:
        rows = (await session.exec(select(MessageTable).where(MessageTable.session_id == session_id))).all()
    assert len(rows) == 1
    events = [json.loads(queue.get_nowait()[1]) for _ in range(queue.qsize())]
    messages = [event["data"] for event in events if event["event"] == "add_message"]
    assert len(messages) == 2
    assert [message["sender_name"] for message in messages] == ["First", "Second"]
    assert all(message["id"] for message in messages)
    assert messages[0]["id"] != messages[1]["id"]
    stored = messages[0] if store_first else messages[1]
    assert rows[0].sender_name == stored["sender_name"]
    assert str(rows[0].id) == str(second_result.get_id()) == stored["id"]
    if store_first:
        assert first_result.get_id() == second_result.get_id()
    else:
        assert first_result.get_id() is None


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
    assert delivered[0]["id"] != incoming_id
    assert input_value.model_dump() == original_input


async def test_chat_output_without_session_does_not_dispatch():
    queue = asyncio.Queue()
    output = ChatOutput(input_value="hello", should_store_message=False)
    output.set_event_manager(create_default_event_manager(queue))

    message = await output.message_response()

    assert message.text == "hello"
    assert message.get_id() is None
    assert queue.empty()
