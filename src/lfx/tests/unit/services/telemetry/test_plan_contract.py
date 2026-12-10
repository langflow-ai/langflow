"""Every lfx payload type goes out with names the IBM tracking plan accepts or names a block lists as dropped.

The plan removes any name not mapped to the event and still lets the event through, so a new name would lose its
value without an error anywhere. Each payload below has every field set, conditional ones included, and goes
through the real transport.
"""

from unittest.mock import AsyncMock

import pytest
from lfx.services.telemetry.plan import PLAN_ACCEPTED, PLAN_CHANGES
from lfx.services.telemetry.schema import (
    ComponentPayload,
    ExceptionPayload,
    IntegrationActionPayload,
    MCPToolPayload,
    RunPayload,
    ShutdownPayload,
    VersionPayload,
)
from lfx.services.telemetry.service import TelemetryService

PAYLOADS = {
    "version": VersionPayload(
        client_type="Langflow MCP",
        package="lfx",
        version="1.15.0",
        platform="macOS-26.3-arm64-arm-64bit",
        python="3.12",
        arch="arm64",
    ),
    "run": RunPayload(
        client_type="Langflow OSS", run_is_webhook=True, run_seconds=3, run_success=True, run_error_message="private"
    ),
    "shutdown": ShutdownPayload(time_running=120),
    "component": ComponentPayload(
        component_name="ChatInput", component_seconds=1, component_success=True, component_error_message="private"
    ),
    "exception": ExceptionPayload(
        exception_type="ValueError",
        exception_message="private",
        exception_context="handler",
        stack_trace_hash="9f2c1ab4",
    ),
    "mcp_tool": MCPToolPayload(tool="list_flows", success=False, ms=120, error="RuntimeError"),
    "integration_action": IntegrationActionPayload(
        provider="github",
        capability="list_repos",
        ms=300,
        success=False,
        error_code="auth_failed",
        owner_kind="user",
        principal_kind="user",
    ),
}

DROPPED = frozenset().union(*(change.dropped for change in PLAN_CHANGES))


async def send(path: str, monkeypatch, tmp_path) -> dict:
    monkeypatch.setenv("LANGFLOW_CONFIG_DIR", str(tmp_path))
    service = TelemetryService(base_url="https://api.segment.test/v1/track", write_key="test-key", do_not_track=False)
    service._client = AsyncMock()
    service._client.post.return_value.status_code = 200

    await service.send_telemetry_data(PAYLOADS[path], None if path == "version" else path)

    service._client.post.assert_awaited_once()
    return service._client.post.await_args.kwargs["json"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", sorted(PAYLOADS))
async def test_every_name_is_accepted_or_listed_as_dropped(path, monkeypatch, tmp_path):
    body = await send(path, monkeypatch, tmp_path)

    unlisted = set(body["properties"]) - PLAN_ACCEPTED[body["event"]] - DROPPED

    assert not unlisted, f"{path} sends {sorted(unlisted)}: add each name to PLAN_ACCEPTED with evidence or to a block"
