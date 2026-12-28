import asyncio
import json
import time
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks
from langchain_core.messages import AIMessageChunk
from langflow.api.utils.execution_principal import FAMILY_WORKFLOW_V2
from langflow.services.database.models.user.model import User, UserRead
from lfx.base.agents.events import process_agent_events
from lfx.custom.custom_component.component import Component
from lfx.schema.message import Message
from lfx.workflow.adapters import StreamAdapterContext, get_stream_adapter
from lfx.workflow.converters import ParsedWorkflowRun

ANSWER = json.dumps({"rows": [{"id": index, "label": f"Row number {index}"} for index in range(60)]})
CHUNKS = [ANSWER[start : start + 12] for start in range(0, len(ANSWER), 12)]


async def stream_token_events(
    monkeypatch, *, protocol, mode="stream", emit_v1_side_channel=True, expose_graph_state=True, producer="async"
):
    from langflow.api.v2 import workflow_execution
    from langflow.services import deps

    flow_id = uuid4()
    user = User(username="preview", password="", is_active=True, optins=None)
    parsed = ParsedWorkflowRun(
        flow_id=str(flow_id),
        mode=mode,
        emit_v1_side_channel=emit_v1_side_channel,
        expose_graph_state=expose_graph_state,
    )

    async def build(**kwargs):
        manager = kwargs["event_manager"]
        component = Component()
        component.set_event_manager(manager)

        chunks = [AIMessageChunk(content=chunk) for chunk in CHUNKS]

        async def paced_chunks():
            for chunk in chunks:
                await asyncio.sleep(0)
                yield chunk

        async def agent_events():
            async for chunk in paced_chunks():
                yield {"event": "on_chat_model_stream", "data": {"chunk": chunk}}
            yield {"event": "on_chain_stream", "data": {"chunk": {"output": ANSWER}}}

        async def publish(message: Message | None = None, *_args, **_kwargs) -> Message:
            assert message is not None
            await component._send_message_event(message)
            return message

        message = Message(data={"id": "message", "text": ""}, sender="Machine")
        if producer == "agent":
            await process_agent_events(agent_events(), message, publish, manager.on_token)
        else:
            await component._stream_message(paced_chunks() if producer == "async" else iter(chunks), message)
        manager.on_end(data={})
        await manager.queue.put((None, None, time.time()))

    monkeypatch.setattr(workflow_execution, "generate_flow_events", build)
    monkeypatch.setattr(deps, "get_telemetry_service", lambda: None)
    adapter = get_stream_adapter(protocol, StreamAdapterContext(run_id="run-1", thread_id="thread-1"))

    frames = [
        json.loads(frame.decode().split("data: ", 1)[1].splitlines()[0])
        async for frame, _event_type in workflow_execution._stream_event_frames(
            adapter=adapter,
            flow_id=flow_id,
            flow_name="Preview",
            background_tasks=BackgroundTasks(),
            parsed=parsed,
            current_user=UserRead.model_validate(user, from_attributes=True),
            protocol=protocol,
            execution_family=FAMILY_WORKFLOW_V2,
            execution_timeout=None,
        )
    ]
    if protocol == "agui":
        return [
            frame["value"]["data"]
            for frame in frames
            if frame.get("name") == "langflow.event" and frame["value"]["event_type"] == "token"
        ], frames
    return [frame["data"] for frame in frames if frame["event"] == "token"], frames


@pytest.mark.parametrize("producer", ["agent", "sync", "async"])
async def test_playground_side_channel_tokens_carry_spaced_previews(monkeypatch, producer):
    tokens, frames = await stream_token_events(monkeypatch, protocol="agui", producer=producer)

    assert [token["chunk"] for token in tokens] == CHUNKS
    assert {token["id"] for token in tokens} == {"message"}
    previewed = [token for token in tokens if "json_preview" in token]
    assert 1 < len(previewed) < len(tokens)
    assert all(isinstance(json.loads(token["json_preview"]), dict) for token in previewed)
    rows = json.loads(previewed[-1]["json_preview"])["rows"]
    assert len(rows) > 20
    assert rows[:-1] == json.loads(ANSWER)["rows"][: len(rows) - 1]
    deltas = [frame["delta"] for frame in frames if frame.get("type") == "TEXT_MESSAGE_CONTENT"]
    assert "".join(deltas) == ANSWER
    assert all("json_preview" not in frame for frame in frames if frame.get("type") == "TEXT_MESSAGE_CONTENT")


@pytest.mark.parametrize(
    ("protocol", "mode", "emit_v1_side_channel", "expose_graph_state"),
    [
        ("langflow", "stream", True, True),
        ("agui", "stream", False, False),
        ("agui", "background", True, True),
        ("agui", "stream", True, False),
    ],
    ids=["public-langflow-protocol", "narrowed-agui-stream", "durable-background-run", "shared-playground"],
)
async def test_other_callers_keep_plain_tokens(monkeypatch, protocol, mode, emit_v1_side_channel, expose_graph_state):
    tokens, frames = await stream_token_events(
        monkeypatch,
        protocol=protocol,
        mode=mode,
        emit_v1_side_channel=emit_v1_side_channel,
        expose_graph_state=expose_graph_state,
    )

    if protocol == "agui":
        deltas = [frame["delta"] for frame in frames if frame.get("type") == "TEXT_MESSAGE_CONTENT"]
        assert "".join(deltas) == ANSWER
    else:
        assert [token["chunk"] for token in tokens] == CHUNKS
    assert all("json_preview" not in token for token in tokens)
    assert "json_preview" not in json.dumps(frames)
