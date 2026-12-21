import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import anyio
from httpx import AsyncClient, codes
from langflow.services.event_manager import CanvasMirrorQueue, webhook_event_manager
from lfx.events.event_manager import EventManager

from tests.unit.build_utils import create_flow


def _item(event_type: str, data: Any) -> tuple[str, bytes, float]:
    return EventManager._queue_item(event_type, data)


# What run_flow_generator puts on the queue last, after the run ends or stops.
STREAM_END: Any = (None, None, 0.0)


async def _canvas_events(queue: asyncio.Queue, *, until_verdict: bool = True) -> list[dict]:
    events = []
    with anyio.fail_after(30):
        while True:
            event = await queue.get()
            events.append(event)
            if until_verdict and event["event"] == "end" and "success" in event["data"]:
                return events


@asynccontextmanager
async def _open_canvas(flow_id: str):
    queue = await webhook_event_manager.subscribe(flow_id)
    try:
        yield queue
    finally:
        await webhook_event_manager.unsubscribe(flow_id, queue)


async def test_the_mirror_keeps_every_event_for_the_caller():
    caller: asyncio.Queue = asyncio.Queue()
    mirror = CanvasMirrorQueue(caller, str(uuid4()), "run-1")
    items = [_item("token", {"chunk": "Hi"}), _item("build_start", {"id": "A"}), _item("end", {"result": {}})]

    for item in items:
        mirror.put_nowait(item)

    assert [caller.get_nowait() for _ in items] == items


async def test_the_mirror_shows_progress_and_the_verdict_on_the_canvas():
    flow_id = str(uuid4())
    async with _open_canvas(flow_id) as canvas:
        mirror = CanvasMirrorQueue(asyncio.Queue(), flow_id, "run-1")
        mirror.put_nowait(_item("token", {"chunk": "Hi"}))
        mirror.put_nowait(_item("add_message", {"text": "Hi"}))
        mirror.put_nowait(_item("build_start", {"id": "A"}))
        mirror.put_nowait(_item("end_vertex", {"build_data": {"id": "A", "valid": True}}))
        mirror.put_nowait(_item("end", {"result": {}}))
        mirror.put_nowait(STREAM_END)

        events = await _canvas_events(canvas)

    assert [e["event"] for e in events] == ["build_start", "end_vertex", "end"]
    assert events[-1]["data"] == {"run_id": "run-1", "success": True}


async def test_the_mirror_reports_a_failed_run_on_the_canvas():
    flow_id = str(uuid4())
    async with _open_canvas(flow_id) as canvas:
        mirror = CanvasMirrorQueue(None, flow_id, "run-1")
        mirror.put_nowait(_item("error", {"error": "Component failed"}))
        mirror.put_nowait(STREAM_END)

        events = await _canvas_events(canvas)

    assert events[-1]["data"] == {"run_id": "run-1", "success": False, "error": "Component failed"}


async def _no_more_events(queue: asyncio.Queue) -> bool:
    await asyncio.sleep(0.2)
    return queue.empty()


async def test_a_component_error_message_does_not_end_the_run_on_the_canvas():
    flow_id = str(uuid4())
    async with _open_canvas(flow_id) as canvas:
        mirror = CanvasMirrorQueue(asyncio.Queue(), flow_id, "run-1")
        mirror.put_nowait(_item("error", {"text": "Tool call failed, retrying"}))
        mirror.put_nowait(_item("end", {"result": {}}))
        mirror.put_nowait(STREAM_END)

        events = await _canvas_events(canvas)

        assert [e["event"] for e in events] == ["end"]
        assert events[0]["data"] == {"run_id": "run-1", "success": True}
        assert await _no_more_events(canvas)


async def test_a_stream_that_stops_before_its_end_fails_on_the_canvas():
    flow_id = str(uuid4())
    async with _open_canvas(flow_id) as canvas:
        mirror = CanvasMirrorQueue(asyncio.Queue(), flow_id, "run-1")
        mirror.put_nowait(_item("build_start", {"id": "A"}))
        await mirror.put(STREAM_END)

        events = await _canvas_events(canvas)

    assert events[-1]["data"] == {"run_id": "run-1", "success": False, "error": "The run stopped"}


async def test_a_run_without_a_stream_reports_one_verdict():
    flow_id = str(uuid4())
    async with _open_canvas(flow_id) as canvas:
        mirror = CanvasMirrorQueue(None, flow_id, "run-1")
        mirror.put_nowait(_item("error", {"text": "Tool call failed, retrying"}))
        mirror.report_verdict(success=True)
        mirror.report_verdict(success=False)

        events = await _canvas_events(canvas)

        assert [e["data"] for e in events] == [{"run_id": "run-1", "success": True}]
        assert await _no_more_events(canvas)


async def test_an_owner_streamed_run_shows_on_the_open_canvas(
    client: AsyncClient, user_one_api_key: str, json_memory_chatbot_no_llm: str, logged_in_headers: dict[str, str]
):
    flow_id = await create_flow(client, json_memory_chatbot_no_llm, logged_in_headers)

    async with _open_canvas(str(flow_id)) as canvas:
        response = await client.post(
            f"/api/v1/run/{flow_id}",
            params={"stream": True},
            headers={"x-api-key": user_one_api_key},
            json={"input_value": "hello"},
        )
        assert response.status_code == codes.OK, response.text
        events = await _canvas_events(canvas)

    kinds = [e["event"] for e in events]
    assert kinds[0] == "vertices_sorted"
    assert "build_start" in kinds
    assert "end_vertex" in kinds
    run_id = events[0]["data"]["run_id"]
    assert events[-1]["data"] == {"run_id": run_id, "success": True}


async def test_an_owner_run_without_streaming_shows_on_the_open_canvas(
    client: AsyncClient, user_one_api_key: str, json_memory_chatbot_no_llm: str, logged_in_headers: dict[str, str]
):
    flow_id = await create_flow(client, json_memory_chatbot_no_llm, logged_in_headers)

    async with _open_canvas(str(flow_id)) as canvas:
        response = await client.post(
            f"/api/v1/run/{flow_id}",
            headers={"x-api-key": user_one_api_key},
            json={"input_value": "hello"},
        )
        assert response.status_code == codes.OK, response.text
        events = await _canvas_events(canvas)

    kinds = [e["event"] for e in events]
    assert kinds[0] == "vertices_sorted"
    assert "end_vertex" in kinds
    assert events[-1]["data"]["success"] is True


async def test_only_the_owner_run_reaches_the_owner_canvas():
    from langflow.api.v1.endpoints import _shows_on_open_canvas

    owner_id, other_id = uuid4(), uuid4()
    flow = SimpleNamespace(id=uuid4(), user_id=owner_id)
    queue = await webhook_event_manager.subscribe(str(flow.id))
    try:
        assert _shows_on_open_canvas(flow, SimpleNamespace(id=owner_id)) is True
        assert _shows_on_open_canvas(flow, SimpleNamespace(id=other_id)) is False
        assert _shows_on_open_canvas(flow, None) is False
    finally:
        await webhook_event_manager.unsubscribe(str(flow.id), queue)


async def test_a_run_with_no_canvas_open_sends_nothing():
    from langflow.api.v1.endpoints import _shows_on_open_canvas

    owner_id = uuid4()
    flow = SimpleNamespace(id=uuid4(), user_id=owner_id)

    assert _shows_on_open_canvas(flow, SimpleNamespace(id=owner_id)) is False
