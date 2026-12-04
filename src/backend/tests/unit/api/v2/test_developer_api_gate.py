"""BUG-04: ``developer_api_enabled`` actually gates the v2 Workflow API.

The setting defaults to True (the API is GA), so the authenticated v2 Workflow API
is reachable out of the box — existing callers are unaffected on upgrade. An operator
who sets it False closes the whole authenticated surface (execute + status/stop/events)
with a 403, so new callers cannot reach ``/api/v2/workflows``. Before this wiring the
flag had no effect: a disabled setting still executed runs.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from lfx.services.deps import get_settings_service

pytestmark = pytest.mark.usefixtures("client")


def _headers(api_key) -> dict:
    return {"x-api-key": api_key.api_key}


async def test_disabled_developer_api_blocks_the_v2_workflow_surface(client, created_api_key, monkeypatch):
    monkeypatch.setattr(get_settings_service().settings, "developer_api_enabled", False)
    body = {"flow_id": str(uuid4()), "mode": "sync", "input_value": "hi"}

    execute = await client.post("api/v2/workflows", json=body, headers=_headers(created_api_key))
    assert execute.status_code == 403, execute.text
    assert execute.json()["detail"]["code"] == "DEVELOPER_API_DISABLED"

    # The langflow-owned status/stop/events routes are gated by the same setting.
    params = {"job_id": str(uuid4())}
    status_poll = await client.get("api/v2/workflows", params=params, headers=_headers(created_api_key))
    assert status_poll.status_code == 403, status_poll.text


async def test_enabled_developer_api_lets_requests_through(client, created_api_key, monkeypatch):
    """Default True: the gate passes, so a request fails (if at all) on its own merits, not 403."""
    monkeypatch.setattr(get_settings_service().settings, "developer_api_enabled", True)
    body = {"flow_id": str(uuid4()), "mode": "sync", "input_value": "hi"}

    execute = await client.post("api/v2/workflows", json=body, headers=_headers(created_api_key))
    # The gate passes, so the request reaches flow resolution: an unknown flow_id yields
    # 404 FLOW_NOT_FOUND, never the 403 DEVELOPER_API_DISABLED gate. Asserting the exact
    # 404 (not merely "!= 403") keeps the test from passing on an unrelated 500/401.
    assert execute.status_code == 404, execute.text
    assert execute.json()["detail"]["code"] == "FLOW_NOT_FOUND"
