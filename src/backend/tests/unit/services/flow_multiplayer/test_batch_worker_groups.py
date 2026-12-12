import asyncio
from uuid import uuid4

import pytest
from langflow.services.flow_multiplayer import batch_worker, config


def write(flow_id, number):
    loop = asyncio.get_running_loop()
    return batch_worker.Incoming({"type": "write", "flow_id": flow_id, "id": number}, b"[]", loop.time())


@pytest.mark.asyncio
async def test_the_window_runs_from_the_previous_group_start(monkeypatch):
    monkeypatch.setattr(config, "batch_window_ms", lambda: 50)
    loop = asyncio.get_running_loop()
    flow_id = str(uuid4())
    queue = asyncio.Queue()
    groups = batch_worker._groups(queue, 1 << 20)

    # An idle worker starts at once with the writes already queued.
    queue.put_nowait(write(flow_id, 1))
    queue.put_nowait(write(flow_id, 2))
    started = loop.time()
    group, linger_ms = await anext(groups)
    assert [item.header["id"] for item in group] == [1, 2]
    assert loop.time() - started < 0.025
    assert linger_ms == 0

    # The next group waits for the rest of the window, and takes the writes that arrive meanwhile.
    queue.put_nowait(write(flow_id, 3))
    loop.call_later(0.01, queue.put_nowait, write(flow_id, 4))
    group, linger_ms = await anext(groups)
    assert [item.header["id"] for item in group] == [3, 4]
    assert loop.time() - started >= 0.045
    assert linger_ms > 0

    # A write for another flow ends the group and starts the next one.
    other = str(uuid4())
    queue.put_nowait(write(other, 5))
    queue.put_nowait(None)
    group, _ = await anext(groups)
    assert [item.header["id"] for item in group] == [5]
    with pytest.raises(StopAsyncIteration):
        await anext(groups)
