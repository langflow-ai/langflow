"""Agents hub API: chat-capable flows listed as agents with an editable persona."""

from uuid import UUID, uuid4

import pytest
from fastapi import status
from httpx import AsyncClient
from langflow.api.v1.agents import is_chat_capable
from langflow.services.database.models.agent_profile.model import AgentProfile
from langflow.services.database.models.flow.model import Flow
from langflow.services.deps import session_scope


def _graph(*node_types: str) -> dict:
    return {
        "nodes": [{"id": f"{node_type}-{i}", "data": {"type": node_type}} for i, node_type in enumerate(node_types)],
        "edges": [],
    }


async def _add_flow(user_id: UUID, name: str, data: dict, *, is_component: bool = False) -> UUID:
    flow_id = uuid4()
    async with session_scope() as session:
        session.add(Flow(id=flow_id, name=name, data=data, user_id=user_id, is_component=is_component))
    return flow_id


async def _login(client: AsyncClient, username: str, password: str) -> dict:
    response = await client.post("api/v1/login", data={"username": username, "password": password})
    assert response.status_code == status.HTTP_200_OK
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_is_chat_capable_requires_both_ends():
    assert is_chat_capable(_graph("ChatInput", "Agent", "ChatOutput"))
    assert not is_chat_capable(_graph("ChatInput", "Agent"))
    assert not is_chat_capable(_graph("Agent", "ChatOutput"))
    assert not is_chat_capable(None)
    assert not is_chat_capable({"nodes": "not-a-list-of-dicts"})


async def test_list_agents_returns_only_chat_capable_flows(client: AsyncClient, logged_in_headers, active_user):
    chat_flow = await _add_flow(active_user.id, "Researcher", _graph("ChatInput", "Agent", "ChatOutput"))
    await _add_flow(active_user.id, "ETL job", _graph("File", "SplitText"))
    await _add_flow(active_user.id, "Chat component", _graph("ChatInput", "ChatOutput"), is_component=True)

    response = await client.get("api/v1/agents", headers=logged_in_headers)

    assert response.status_code == status.HTTP_200_OK
    agents = response.json()
    assert [agent["id"] for agent in agents] == [str(chat_flow)]
    agent = agents[0]
    # No profile row yet: the card falls back to the flow's identity.
    assert agent["display_name"] == "Researcher"
    assert agent["has_profile"] is False
    assert agent["starter_prompts"] == []


async def test_update_profile_upserts_and_reorders_pinned_first(client: AsyncClient, logged_in_headers, active_user):
    first = await _add_flow(active_user.id, "First", _graph("ChatInput", "ChatOutput"))
    second = await _add_flow(active_user.id, "Second", _graph("ChatInput", "ChatOutput"))

    response = await client.patch(
        f"api/v1/agents/{first}/profile",
        json={
            "display_name": "Ana",
            "tagline": "Market research",
            "avatar_picture": "People/People Avatar-01-05.svg",
            "greeting": "Oi! Sobre qual mercado vamos falar?",
            "starter_prompts": ["Resuma o setor de energia", "  ", "Liste concorrentes"],
            "pinned": True,
        },
        headers=logged_in_headers,
    )

    assert response.status_code == status.HTTP_200_OK, response.text
    agent = response.json()
    assert agent["display_name"] == "Ana"
    assert agent["flow_name"] == "First"
    assert agent["has_profile"] is True
    assert agent["avatar_picture"] == "People/People Avatar-01-05.svg"
    assert agent["starter_prompts"] == ["Resuma o setor de energia", "Liste concorrentes"]

    listed = (await client.get("api/v1/agents", headers=logged_in_headers)).json()
    assert [item["id"] for item in listed] == [str(first), str(second)]

    # A partial update keeps untouched fields.
    response = await client.patch(f"api/v1/agents/{first}/profile", json={"tagline": None}, headers=logged_in_headers)
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["tagline"] is None
    assert response.json()["display_name"] == "Ana"
    assert response.json()["pinned"] is True
    assert response.json()["avatar_picture"] == "People/People Avatar-01-05.svg"


async def test_hidden_agents_are_excluded_unless_requested(client: AsyncClient, logged_in_headers, active_user):
    flow_id = await _add_flow(active_user.id, "Hidden", _graph("ChatInput", "ChatOutput"))
    await client.patch(f"api/v1/agents/{flow_id}/profile", json={"hidden": True}, headers=logged_in_headers)

    assert (await client.get("api/v1/agents", headers=logged_in_headers)).json() == []
    with_hidden = (await client.get("api/v1/agents?include_hidden=true", headers=logged_in_headers)).json()
    assert [agent["id"] for agent in with_hidden] == [str(flow_id)]


@pytest.mark.parametrize(
    "payload",
    [
        {"avatar_picture": "People/Not A Picture.svg"},
        {"avatar_picture": "../../etc/passwd"},
        {"avatar_picture": "People/../../secrets.svg"},
        {"starter_prompts": ["a", "b", "c", "d", "e"]},
    ],
)
async def test_update_profile_rejects_invalid_values(client: AsyncClient, logged_in_headers, active_user, payload):
    flow_id = await _add_flow(active_user.id, "Validated", _graph("ChatInput", "ChatOutput"))

    response = await client.patch(f"api/v1/agents/{flow_id}/profile", json=payload, headers=logged_in_headers)

    assert response.status_code == 422


async def test_other_users_agent_is_not_found(client: AsyncClient, logged_in_headers, user_two):
    foreign = await _add_flow(user_two.id, "Not yours", _graph("ChatInput", "ChatOutput"))

    assert (await client.get(f"api/v1/agents/{foreign}", headers=logged_in_headers)).status_code == 404
    response = await client.patch(
        f"api/v1/agents/{foreign}/profile", json={"display_name": "x"}, headers=logged_in_headers
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert (await client.get("api/v1/agents", headers=logged_in_headers)).json() == []

    owner_headers = await _login(client, user_two.username, "hashed_password")
    owner_view = (await client.get("api/v1/agents", headers=owner_headers)).json()
    assert [agent["id"] for agent in owner_view] == [str(foreign)]


async def test_deleting_flow_removes_its_profile(client: AsyncClient, logged_in_headers, active_user):
    flow_id = await _add_flow(active_user.id, "Ephemeral", _graph("ChatInput", "ChatOutput"))
    await client.patch(f"api/v1/agents/{flow_id}/profile", json={"display_name": "Temp"}, headers=logged_in_headers)

    response = await client.delete(f"api/v1/flows/{flow_id}", headers=logged_in_headers)
    assert response.status_code == status.HTTP_200_OK, response.text

    async with session_scope() as session:
        assert await session.get(AgentProfile, flow_id) is None
