"""Every lfx payload type goes out with names the IBM tracking plan accepts or names a block lists as dropped.

The plan removes any name not mapped to the event and still lets the event through, so a new name would lose its
value without an error anywhere. Each payload below has every field set, conditional ones included, and goes
through the real transport.
"""

from unittest.mock import AsyncMock

import pytest
from lfx.services.telemetry import schema
from lfx.services.telemetry.plan import PLAN_ACCEPTED, PLAN_CHANGES
from lfx.services.telemetry.service import TelemetryService

PAYLOADS = {
    "version": schema.VersionPayload(
        client_type="Langflow MCP",
        package="lfx",
        version="1.15.0",
        platform="macOS-26.3-arm64-arm-64bit",
        python="3.12",
        arch="arm64",
    ),
    "run": schema.RunPayload(
        client_type="Langflow OSS", run_is_webhook=True, run_seconds=3, run_success=True, run_error_message="private"
    ),
    "shutdown": schema.ShutdownPayload(client_type="Langflow MCP", time_running=120),
    "component": schema.ComponentPayload(
        client_type="Langflow MCP",
        component_name="ChatInput",
        component_seconds=1,
        component_success=True,
        component_error_message="private",
    ),
    "exception": schema.ExceptionPayload(
        client_type="Langflow MCP",
        exception_type="ValueError",
        exception_message="private",
        exception_context="handler",
        stack_trace_hash="9f2c1ab4",
    ),
    "mcp_tool": schema.MCPToolPayload(
        client_type="Langflow MCP", tool="list_flows", success=False, ms=120, error="RuntimeError"
    ),
    "integration_action": schema.IntegrationActionPayload(
        client_type="Langflow MCP",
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


def test_every_payload_type_has_a_contract_case():
    payload_types = {
        value
        for value in vars(schema).values()
        if isinstance(value, type) and issubclass(value, schema.BasePayload) and value is not schema.BasePayload
    }

    assert {type(payload) for payload in PAYLOADS.values()} == payload_types


@pytest.mark.parametrize("path", sorted(PAYLOADS))
def test_contract_case_populates_every_field(path):
    payload = PAYLOADS[path]
    populated = payload.model_dump(exclude_unset=True, exclude_none=True)

    assert set(populated) == set(type(payload).model_fields)


async def send(path: str, monkeypatch, tmp_path) -> dict:
    monkeypatch.setenv("LANGFLOW_CONFIG_DIR", str(tmp_path))
    service = TelemetryService(base_url="https://api.segment.test/v1/track", write_key="test-key", do_not_track=False)
    service.transport.client = AsyncMock()
    service.transport.client.post.return_value.status_code = 200

    await service.send_telemetry_data(PAYLOADS[path], None if path == "version" else path)

    service.transport.client.post.assert_awaited_once()
    return service.transport.client.post.await_args.kwargs["json"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", sorted(PAYLOADS))
async def test_every_name_is_accepted_or_listed_as_dropped(path, monkeypatch, tmp_path):
    body = await send(path, monkeypatch, tmp_path)

    unlisted = set(body["properties"]) - PLAN_ACCEPTED[body["event"]] - DROPPED

    assert not unlisted, f"{path} sends {sorted(unlisted)}: add each name to PLAN_ACCEPTED with evidence or to a block"
