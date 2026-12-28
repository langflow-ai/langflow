"""The schedule card runs the MCP server's schedule_flow with the person's own credentials."""

from __future__ import annotations

import uuid

import httpx
import pytest
from httpx import AsyncClient

SCHEDULE = "api/v1/agentic/actions/schedule"


@pytest.fixture
def in_process_loopback(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the route's own loopback client, but send its REST calls to this test app instead of a TCP port."""
    from langflow.api.v1 import agentic_mcp

    real_loopback = agentic_mcp._loopback_client

    async def loopback(request, **kwargs):
        langflow = await real_loopback(request, **kwargs)
        langflow._http = httpx.AsyncClient(transport=client._transport, base_url=client.base_url)
        return langflow

    monkeypatch.setattr(agentic_mcp, "_loopback_client", loopback)


async def _new_flow(client: AsyncClient, headers: dict[str, str]) -> str:
    response = await client.post(
        "api/v1/flows/",
        json={"name": f"schedule {uuid.uuid4().hex[:6]}", "data": {"nodes": [], "edges": []}},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _schedule_nodes(client: AsyncClient, headers: dict[str, str], flow_id: str) -> list[str]:
    flow = (await client.get(f"api/v1/flows/{flow_id}", headers=headers)).json()
    return [n["id"] for n in flow["data"]["nodes"] if n["data"]["type"] == "ScheduleTrigger"]


@pytest.mark.usefixtures("in_process_loopback")
async def test_approving_the_card_adds_and_turns_on_the_schedule(client: AsyncClient, logged_in_headers):
    flow_id = await _new_flow(client, logged_in_headers)

    response = await client.post(
        SCHEDULE, json={"flow_id": flow_id, "interval_minutes": 60, "timezone": "UTC"}, headers=logged_in_headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == "active"
    assert body["interval_minutes"] == 60
    assert body["component_id"] in await _schedule_nodes(client, logged_in_headers, flow_id)
    triggers = (await client.get("api/v1/triggers", params={"flow_id": flow_id}, headers=logged_in_headers)).json()
    assert [t["state"] for t in triggers] == ["active"]


@pytest.mark.usefixtures("in_process_loopback")
async def test_a_schedule_from_the_card_does_not_show_an_outside_agent_at_work(client: AsyncClient, logged_in_headers):
    flow_id = await _new_flow(client, logged_in_headers)

    response = await client.post(SCHEDULE, json={"flow_id": flow_id, "interval_minutes": 60}, headers=logged_in_headers)

    assert response.status_code == 200, response.text
    events = await client.get(f"api/v1/flows/{flow_id}/events", params={"since": 0}, headers=logged_in_headers)
    assert events.json()["events"] == []


@pytest.mark.usefixtures("in_process_loopback")
async def test_an_invalid_schedule_changes_nothing(client: AsyncClient, logged_in_headers):
    flow_id = await _new_flow(client, logged_in_headers)

    response = await client.post(SCHEDULE, json={"flow_id": flow_id, "cron": "every hour"}, headers=logged_in_headers)

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_schedule"
    assert "cron" in response.json()["detail"]["message"]
    assert await _schedule_nodes(client, logged_in_headers, flow_id) == []


@pytest.mark.usefixtures("in_process_loopback")
async def test_a_cron_only_the_server_can_refuse_is_an_invalid_schedule(client: AsyncClient, logged_in_headers):
    flow_id = await _new_flow(client, logged_in_headers)

    response = await client.post(SCHEDULE, json={"flow_id": flow_id, "cron": "99 99 * * *"}, headers=logged_in_headers)

    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "invalid_schedule"
    assert await _schedule_nodes(client, logged_in_headers, flow_id) == []
    triggers = (await client.get("api/v1/triggers", params={"flow_id": flow_id}, headers=logged_in_headers)).json()
    assert triggers == []


@pytest.mark.usefixtures("in_process_loopback")
async def test_a_flow_gets_one_schedule(client: AsyncClient, logged_in_headers):
    flow_id = await _new_flow(client, logged_in_headers)
    first = await client.post(SCHEDULE, json={"flow_id": flow_id, "interval_minutes": 5}, headers=logged_in_headers)

    second = await client.post(SCHEDULE, json={"flow_id": flow_id, "interval_minutes": 5}, headers=logged_in_headers)

    assert first.status_code == 200, first.text
    assert second.status_code == 400
    assert second.json()["detail"]["code"] == "already_scheduled"
    assert len(await _schedule_nodes(client, logged_in_headers, flow_id)) == 1


@pytest.mark.usefixtures("in_process_loopback")
async def test_a_flow_the_person_cannot_see_is_not_found(client: AsyncClient, logged_in_headers):
    response = await client.post(
        SCHEDULE, json={"flow_id": str(uuid.uuid4()), "interval_minutes": 5}, headers=logged_in_headers
    )

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"


async def test_the_route_needs_a_signed_in_person(client: AsyncClient):
    response = await client.post(SCHEDULE, json={"flow_id": str(uuid.uuid4()), "interval_minutes": 5})

    assert response.status_code in {401, 403}


@pytest.mark.usefixtures("in_process_loopback")
async def test_oversized_fields_are_refused_before_any_call(client: AsyncClient, logged_in_headers):
    response = await client.post(
        SCHEDULE,
        json={"flow_id": str(uuid.uuid4()), "cron": "*" * 201, "timezone": "UTC"},
        headers=logged_in_headers,
    )

    assert response.status_code == 422


@pytest.mark.usefixtures("in_process_loopback")
async def test_another_persons_flow_is_not_found_and_stays_unscheduled(
    client: AsyncClient, logged_in_headers, user_two_api_key
):
    # The jar holds user one's session cookie, which would make every call below act as user one.
    client.cookies.clear()
    owner = {"x-api-key": user_two_api_key}
    flow_id = await _new_flow(client, owner)

    response = await client.post(SCHEDULE, json={"flow_id": flow_id, "interval_minutes": 5}, headers=logged_in_headers)

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"
    assert await _schedule_nodes(client, owner, flow_id) == []


@pytest.mark.usefixtures("in_process_loopback")
async def test_a_failure_inside_langflow_is_reported_as_a_bad_gateway(
    client: AsyncClient, logged_in_headers, monkeypatch: pytest.MonkeyPatch
):
    async def unavailable(*_args, **_kwargs):
        msg = "Could not load the component list"
        raise RuntimeError(msg)

    monkeypatch.setattr("lfx.mcp.tools.automation.add_component", unavailable)
    flow_id = await _new_flow(client, logged_in_headers)

    response = await client.post(SCHEDULE, json={"flow_id": flow_id, "interval_minutes": 5}, headers=logged_in_headers)

    assert response.status_code == 502
    assert response.json()["detail"]["code"] == "schedule_failed"


@pytest.mark.parametrize(
    ("status", "expected"),
    [(400, 400), (401, 404), (403, 404), (404, 404), (409, 409), (500, 502), (503, 502)],
)
def test_a_rest_failure_maps_to_a_status_the_ui_can_show(status, expected):
    from langflow.agentic.api.actions_router import _status_for
    from lfx.mcp.client import LangflowAPIError

    # 401 and 403 would make the UI renew the session instead of showing the error.
    assert _status_for(LangflowAPIError("failed", status_code=status)) == expected
