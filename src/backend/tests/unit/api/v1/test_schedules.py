"""Scheduled runs: a cron + message facade over schedule triggers."""

from uuid import UUID, uuid4

import pytest
from fastapi import status
from httpx import AsyncClient
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.trigger.model import Trigger, TriggerEvent
from langflow.services.deps import session_scope
from langflow.services.triggers.dispatcher import build_submit_request, scheduled_input_value


async def _add_flow(user_id: UUID, name: str = "Morning briefing") -> UUID:
    flow_id = uuid4()
    async with session_scope() as session:
        session.add(Flow(id=flow_id, name=name, data={"nodes": [], "edges": []}, user_id=user_id))
    return flow_id


async def _create(client: AsyncClient, headers: dict, flow_id: UUID, **overrides) -> dict:
    body = {"flow_id": str(flow_id), "cron": "0 9 * * 1-5", "timezone": "America/Sao_Paulo"}
    body.update(overrides)
    response = await client.post("api/v1/schedules", json=body, headers=headers)
    assert response.status_code == status.HTTP_201_CREATED, response.text
    return response.json()


async def test_create_lists_and_carries_the_message(client: AsyncClient, logged_in_headers, active_user):
    flow_id = await _add_flow(active_user.id)

    created = await _create(client, logged_in_headers, flow_id, input_value="Resuma as notícias de hoje")

    assert created["enabled"] is True
    assert created["state"] == "active"
    assert created["cron"] == "0 9 * * 1-5"
    assert created["input_value"] == "Resuma as notícias de hoje"
    assert created["flow_name"] == "Morning briefing"
    assert created["last_run"] is None

    listed = (await client.get("api/v1/schedules", headers=logged_in_headers)).json()
    assert [item["id"] for item in listed] == [created["id"]]

    async with session_scope() as session:
        row = await session.get(Trigger, UUID(created["id"]))
        assert row.kind == "schedule"
        # Missed ticks are skipped, not replayed, for person-facing schedules.
        assert row.config["catchup_policy"] == "skip"


async def test_pause_resume_and_edit(client: AsyncClient, logged_in_headers, active_user):
    flow_id = await _add_flow(active_user.id)
    created = await _create(client, logged_in_headers, flow_id)
    url = f"api/v1/schedules/{created['id']}"

    paused = (await client.patch(url, json={"enabled": False}, headers=logged_in_headers)).json()
    assert (paused["enabled"], paused["state"]) == (False, "paused")

    edited = (
        await client.patch(url, json={"cron": "30 18 * * *", "input_value": "Boa noite"}, headers=logged_in_headers)
    ).json()
    assert (edited["cron"], edited["input_value"], edited["enabled"]) == ("30 18 * * *", "Boa noite", False)
    assert edited["timezone"] == "America/Sao_Paulo"

    resumed = (await client.patch(url, json={"enabled": True}, headers=logged_in_headers)).json()
    assert resumed["enabled"] is True


@pytest.mark.parametrize(
    "overrides",
    [{"cron": "every morning"}, {"cron": "0 0 31 2 *"}, {"timezone": "Mars/Olympus"}],
)
async def test_rejects_invalid_schedules(client: AsyncClient, logged_in_headers, active_user, overrides):
    flow_id = await _add_flow(active_user.id)
    body = {"flow_id": str(flow_id), "cron": "0 9 * * *", **overrides}

    response = await client.post("api/v1/schedules", json=body, headers=logged_in_headers)

    assert response.status_code == 422


async def test_run_now_queues_a_manual_run(client: AsyncClient, logged_in_headers, active_user):
    flow_id = await _add_flow(active_user.id)
    created = await _create(client, logged_in_headers, flow_id)

    response = await client.post(f"api/v1/schedules/{created['id']}/run", headers=logged_in_headers)

    assert response.status_code == status.HTTP_202_ACCEPTED, response.text
    assert response.json()["manual"] is True
    runs = (await client.get(f"api/v1/schedules/{created['id']}/runs", headers=logged_in_headers)).json()
    assert [run["id"] for run in runs] == [response.json()["id"]]
    listed = (await client.get("api/v1/schedules", headers=logged_in_headers)).json()
    assert listed[0]["last_run"]["id"] == response.json()["id"]
    # Timestamps carry their zone so browsers don't read UTC as local time.
    assert response.json()["created_at"].endswith(("+00:00", "Z"))


async def test_delete_removes_the_schedule(client: AsyncClient, logged_in_headers, active_user):
    flow_id = await _add_flow(active_user.id)
    created = await _create(client, logged_in_headers, flow_id)

    response = await client.delete(f"api/v1/schedules/{created['id']}", headers=logged_in_headers)

    assert response.status_code == status.HTTP_204_NO_CONTENT
    assert (await client.get("api/v1/schedules", headers=logged_in_headers)).json() == []


async def test_other_users_cannot_see_or_schedule(client: AsyncClient, logged_in_headers, user_two):
    foreign_flow = await _add_flow(user_two.id)

    response = await client.post(
        "api/v1/schedules", json={"flow_id": str(foreign_flow), "cron": "0 9 * * *"}, headers=logged_in_headers
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND

    owner_headers = {
        "Authorization": "Bearer "
        + (
            await client.post("api/v1/login", data={"username": user_two.username, "password": "hashed_password"})
        ).json()["access_token"]
    }
    theirs = await _create(client, owner_headers, foreign_flow)
    assert (await client.get("api/v1/schedules", headers=logged_in_headers)).json() == []
    assert (await client.get(f"api/v1/schedules/{theirs['id']}", headers=logged_in_headers)).status_code == 404
    response = await client.patch(
        f"api/v1/schedules/{theirs['id']}", json={"enabled": False}, headers=logged_in_headers
    )
    assert response.status_code == 404


def _trigger(kind: str, config: dict) -> Trigger:
    return Trigger(id=uuid4(), flow_id=uuid4(), user_id=uuid4(), name="t", kind=kind, config=config)


def test_dispatch_sends_the_schedule_message_as_flow_input():
    schedule = _trigger("schedule", {"cron": "0 9 * * *", "input_value": "Bom dia"})
    event = TriggerEvent(id=uuid4(), trigger_id=schedule.id, dedupe_key="tick:x", payload={})

    request = build_submit_request(trigger=schedule, event=event, binding_data=None)

    assert request["input_value"] == "Bom dia"


def test_only_schedules_carry_an_input_value():
    assert scheduled_input_value(_trigger("schedule", {"cron": "0 9 * * *"})) == ""
    assert scheduled_input_value(_trigger("inbound_webhook", {"input_value": "ignored"})) == ""
    assert scheduled_input_value(_trigger("schedule", {"input_value": 42})) == ""
