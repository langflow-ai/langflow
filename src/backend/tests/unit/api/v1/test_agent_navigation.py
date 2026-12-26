"""An agent asks the person's browser to open a Langflow page; one tab in view takes it."""

from typing import get_args
from uuid import UUID

import pytest
from httpx import AsyncClient
from langflow.services.database.models.flow.model import Flow
from langflow.services.deps import get_flow_events_service, session_scope
from langflow.services.flow_events import NAVIGATION_PAGES
from langflow.services.flow_events.service import FlowEventsService
from starlette import status

NAVIGATION = "api/v1/flows/events/navigation"
UNKNOWN_ID = "6f1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"


async def _request(client: AsyncClient, headers: dict, **body) -> dict:
    response = await client.post(NAVIGATION, json=body, headers=headers)
    assert response.status_code == status.HTTP_201_CREATED, response.text
    return response.json()


async def _pending_ids(client: AsyncClient, headers: dict) -> list[str]:
    response = await client.get(NAVIGATION, headers=headers)
    assert response.status_code == status.HTTP_200_OK
    return [request["id"] for request in response.json()["requests"]]


@pytest.mark.parametrize(("method", "path"), [("POST", NAVIGATION), ("GET", NAVIGATION)])
async def test_navigation_requires_login(client: AsyncClient, method, path):
    response = await client.request(method, path, json={"page": "settings"})
    assert response.status_code in {status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN}


async def test_a_tab_takes_the_request_and_the_agent_sees_it_opened(client: AsyncClient, logged_in_headers):
    request = await _request(client, logged_in_headers, page="model_providers")
    assert request["status"] == "pending"
    assert request["page"] == "model_providers"
    assert request["id"] in await _pending_ids(client, logged_in_headers)

    claim = await client.post(
        f"{NAVIGATION}/{request['id']}/claim", json={"outcome": "opened"}, headers=logged_in_headers
    )
    seen = await client.get(f"{NAVIGATION}/{request['id']}", headers=logged_in_headers)

    assert claim.status_code == status.HTTP_200_OK
    assert claim.json()["status"] == "opened"
    assert seen.json()["status"] == "opened"
    assert request["id"] not in await _pending_ids(client, logged_in_headers)


async def test_only_the_first_tab_gets_the_request(client: AsyncClient, logged_in_headers):
    request = await _request(client, logged_in_headers, page="settings")
    claim_url = f"{NAVIGATION}/{request['id']}/claim"

    first = await client.post(claim_url, json={"outcome": "opened"}, headers=logged_in_headers)
    second = await client.post(claim_url, json={"outcome": "opened"}, headers=logged_in_headers)

    assert first.status_code == status.HTTP_200_OK
    assert second.status_code == status.HTTP_409_CONFLICT


async def test_a_tab_that_cannot_show_the_page_says_so(client: AsyncClient, logged_in_headers):
    request = await _request(client, logged_in_headers, page="evaluations")

    claim = await client.post(
        f"{NAVIGATION}/{request['id']}/claim", json={"outcome": "unavailable"}, headers=logged_in_headers
    )

    assert claim.json()["status"] == "unavailable"


async def test_a_request_no_tab_takes_expires_and_can_no_longer_be_taken(
    client: AsyncClient, logged_in_headers, monkeypatch
):
    monkeypatch.setattr(get_flow_events_service(), "NAVIGATION_TTL_SECONDS", -1.0)
    request = await _request(client, logged_in_headers, page="api_keys")

    claim = await client.post(
        f"{NAVIGATION}/{request['id']}/claim", json={"outcome": "opened"}, headers=logged_in_headers
    )
    seen = await client.get(f"{NAVIGATION}/{request['id']}", headers=logged_in_headers)

    assert request["status"] == "expired"
    assert request["id"] not in await _pending_ids(client, logged_in_headers)
    assert claim.status_code == status.HTTP_409_CONFLICT
    assert seen.json()["status"] == "expired"


async def test_requests_of_another_user_stay_out_of_reach(client: AsyncClient, logged_in_headers, user_two):
    theirs = get_flow_events_service().request_navigation(str(user_two.id), "settings")

    pending = await _pending_ids(client, logged_in_headers)
    seen = await client.get(f"{NAVIGATION}/{theirs.id}", headers=logged_in_headers)
    claim = await client.post(f"{NAVIGATION}/{theirs.id}/claim", json={"outcome": "opened"}, headers=logged_in_headers)

    assert theirs.id not in pending
    assert seen.status_code == status.HTTP_404_NOT_FOUND
    assert claim.status_code == status.HTTP_404_NOT_FOUND
    assert get_flow_events_service().get_navigation(str(user_two.id), theirs.id).status(0) == "pending"


@pytest.mark.parametrize(
    "body",
    [
        {"page": "https://evil.example/login"},
        {"page": "/settings/api-keys"},
        {"page": "flow"},
        {"page": "settings", "flow_id": UNKNOWN_ID},
        {"page": "flow", "flow_id": "not-a-uuid"},
    ],
)
async def test_only_known_pages_can_be_requested(client: AsyncClient, logged_in_headers, body):
    response = await client.post(NAVIGATION, json=body, headers=logged_in_headers)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


async def test_the_flow_page_opens_one_of_the_users_flows(client: AsyncClient, logged_in_headers):
    created = await client.post(
        "api/v1/flows/", json={"name": "navigation-flow", "data": {}}, headers=logged_in_headers
    )
    flow_id = created.json()["id"]

    request = await _request(client, logged_in_headers, page="flow", flow_id=flow_id)

    assert request["flow_id"] == flow_id


async def test_the_flow_page_refuses_a_flow_the_user_does_not_own(client: AsyncClient, logged_in_headers, user_two):
    async with session_scope() as session:
        flow = Flow(name="someone-elses-flow", data={}, user_id=user_two.id)
        session.add(flow)
        await session.flush()
        flow_id = str(flow.id)
    try:
        theirs = await client.post(NAVIGATION, json={"page": "flow", "flow_id": flow_id}, headers=logged_in_headers)
        missing = await client.post(NAVIGATION, json={"page": "flow", "flow_id": UNKNOWN_ID}, headers=logged_in_headers)
    finally:
        async with session_scope() as session:
            await session.delete(await session.get(Flow, UUID(flow_id)))

    assert theirs.status_code == status.HTTP_404_NOT_FOUND
    assert missing.status_code == status.HTTP_404_NOT_FOUND
    # lfx open_page tells a missing flow from an older Langflow by this exact detail.
    assert theirs.json()["detail"] == missing.json()["detail"] == "Flow not found"


@pytest.mark.parametrize(
    ("request_id", "expected"),
    [(UNKNOWN_ID, status.HTTP_404_NOT_FOUND), ("nope", status.HTTP_422_UNPROCESSABLE_ENTITY)],
)
async def test_status_of_an_unknown_request(client: AsyncClient, logged_in_headers, request_id, expected):
    response = await client.get(f"{NAVIGATION}/{request_id}", headers=logged_in_headers)
    assert response.status_code == expected


async def test_a_claim_must_say_how_the_tab_handled_it(client: AsyncClient, logged_in_headers):
    request = await _request(client, logged_in_headers, page="settings")

    response = await client.post(
        f"{NAVIGATION}/{request['id']}/claim", json={"outcome": "ignored"}, headers=logged_in_headers
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


def test_ended_requests_are_dropped_after_one_more_window(tmp_path, monkeypatch):
    service = FlowEventsService(cache_dir=tmp_path / "cache")
    monkeypatch.setattr(service, "NAVIGATION_TTL_SECONDS", -15.0)
    old = service.request_navigation("user-1", "settings")
    monkeypatch.setattr(service, "NAVIGATION_TTL_SECONDS", 10.0)

    service.request_navigation("user-1", "settings")

    assert service.get_navigation("user-1", old.id) is None


def test_the_mcp_tool_offers_exactly_the_pages_the_server_accepts():
    from lfx.mcp.tools.navigation import OPENABLE_PAGES

    assert set(get_args(OPENABLE_PAGES)) == set(get_args(NAVIGATION_PAGES))
