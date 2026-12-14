"""A non-fatal error notice leaves the workflow stream open in both protocols."""

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks
from langflow.api.utils.execution_principal import FAMILY_WORKFLOW_V2
from lfx.workflow.adapters import StreamAdapterContext, get_stream_adapter
from lfx.workflow.converters import ParsedWorkflowRun


@pytest.mark.parametrize(
    ("error_data", "expect_success"),
    [
        ({"error": False, "text": "non-fatal notice"}, True),
        ({"text": "no error flag"}, False),  # unexpected shape -> fatal
        ({"error": True, "text": "real failure"}, False),
    ],
    ids=["non-fatal", "no-flag-fatal", "fatal"],
)
@pytest.mark.parametrize("protocol", ["langflow", "agui"])
async def test_stream_error_terminal_only_when_fatal(monkeypatch, error_data, expect_success, protocol):
    from langflow.api.v2 import workflow_execution
    from langflow.services import deps

    flow = SimpleNamespace(id=uuid4(), user_id=uuid4(), name="Stream policy", data={"nodes": [], "edges": []})
    user = SimpleNamespace(id=flow.user_id, is_superuser=False)
    parsed = ParsedWorkflowRun(flow_id=str(flow.id), emit_v1_side_channel=True)

    async def emit(**kwargs):
        manager = kwargs["event_manager"]
        await manager.queue.put((uuid4(), json.dumps({"event": "error", "data": error_data}).encode(), time.time()))
        manager.on_end(data={})
        await manager.queue.put((None, None, time.time()))

    telemetry = SimpleNamespace(log_package_run=AsyncMock())
    monkeypatch.setattr(workflow_execution, "generate_flow_events", emit)
    monkeypatch.setattr(deps, "get_telemetry_service", lambda: telemetry)
    adapter = get_stream_adapter(protocol, StreamAdapterContext(run_id="run-1", thread_id="thread-1"))

    frames = [
        json.loads(frame.decode().split("data: ", 1)[1].splitlines()[0])
        async for frame, _event_type in workflow_execution._stream_event_frames(
            adapter=adapter,
            flow_id=flow.id,
            flow_name=flow.name,
            background_tasks=BackgroundTasks(),
            parsed=parsed,
            current_user=user,
            protocol=protocol,
            execution_family=FAMILY_WORKFLOW_V2,
            execution_timeout=None,
        )
    ]

    telemetry.log_package_run.assert_awaited_once()
    run_payload = telemetry.log_package_run.await_args.args[0]
    assert run_payload.run_success is expect_success

    if protocol == "agui":
        if expect_success:
            assert frames[-1]["type"] == "RUN_FINISHED"
            assert not any(frame["type"] == "RUN_ERROR" for frame in frames)
            assert {"type": "CUSTOM", "name": "langflow.warning", "value": {"message": error_data["text"]}} in frames
            assert not any(
                frame.get("name") == "langflow.event" and frame["value"]["event_type"] == "error" for frame in frames
            )
        else:
            assert frames[-1]["type"] == "RUN_ERROR"
    else:
        assert frames[0] == {"event": "error", "data": error_data}
        assert frames[-1]["event"] == "end"
