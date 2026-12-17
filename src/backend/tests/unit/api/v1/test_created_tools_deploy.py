"""Created tools in deployments: the snapshot carries each tool a flow uses, and the serving side runs that copy.

The control plane copies each snapshot flow's ``data`` into the serving project's replacement operation as is,
so these tests do the same over HTTP and then run the deployed Agent's tool through the real host services.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

import pytest
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.components.models_and_agents.agent_helpers.tool_catalog import build_catalog_tools
from lfx.graph.graph.base import Graph

from tests.unit.api.v1.test_created_tools import _agent_flow, _flow, _project, _tool, permissive_code_mode

if TYPE_CHECKING:
    from httpx import AsyncClient

__all__ = ["permissive_code_mode"]

# A literal secret can't be captured by a deploy, as on any flow; these tools fix only plain fields.
_FIELDS = {"channel": {"fixed": "#support"}, "message": "model"}


async def _snapshot(client: AsyncClient, headers: dict, project_id: str):
    return await client.get(f"api/v1/projects/{project_id}/deployment-snapshot", headers=headers)


async def _deploy(client: AsyncClient, headers: dict, snapshot: dict, *, previous: dict | None = None) -> dict:
    """Replace (or create) the serving project from a snapshot, as the control plane does.

    Serving runs on another instance in production; on this one the copies need ids and names of their own.
    """
    project_id = previous["project"]["id"] if previous else str(uuid4())
    ids = [f["id"] for f in previous["flows"]] if previous else [str(uuid4()) for _ in snapshot["flows"]]
    body: dict = {
        "description": "deployed",
        "flows": [
            {"id": flow_id, "name": f"{flow['name']}-served", "description": "", "data": flow["data"]}
            for flow_id, flow in zip(ids, snapshot["flows"], strict=True)
        ],
    }
    if previous is None:
        body["project_name"] = f"deploy-{uuid4().hex[:16]}"
    url = f"api/v1/projects/{project_id}/replacement-operations/{uuid4()}"
    response = await client.put(url, json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _deployed_tools(client: AsyncClient, headers: dict, project_id: str) -> list[dict]:
    return (await client.get(f"api/v1/projects/{project_id}/tools", headers=headers)).json()


async def _run_tool(flow_id: str, user_id, args: dict):
    """Build the deployed Agent's created tool and call it, through the real host fill-in and per-call check."""
    tools = await build_catalog_tools(_agent(flow_id, user_id, "Agent-1"), await _rows(flow_id))
    return await tools[0].ainvoke(args)


def _agent(flow_id: str, user_id, agent_id: str) -> AgentComponent:
    """The deployed Agent as a run builds it: its graph is the stored flow, run by ``user_id``."""
    agent = AgentComponent(_id=agent_id)
    agent._vertex = cast("Any", SimpleNamespace(graph=Graph(flow_id=flow_id, user_id=str(user_id)), id=agent_id))
    return agent


async def _rows(flow_id: str) -> list[dict]:
    from uuid import UUID

    from langflow.services.database.models.flow.model import Flow
    from langflow.services.deps import session_scope

    async with session_scope() as session:
        flow = await session.get(Flow, UUID(flow_id))
        assert flow is not None
        assert flow.data is not None
        return flow.data["nodes"][0]["data"]["node"]["template"]["tool_catalog"]["value"]


async def _editor(client: AsyncClient, headers: dict) -> tuple[str, dict, str]:
    project_id = await _project(client, headers)
    tool = await _tool(client, headers, project_id, fields=_FIELDS)
    flow_id = await _flow(client, headers, project_id, tool["id"])
    return project_id, tool, flow_id


async def test_snapshot_embeds_the_tool_in_the_flow_and_does_not_ship_it_as_a_flow(
    client: AsyncClient, logged_in_headers
):
    project_id, tool, flow_id = await _editor(client, logged_in_headers)

    response = await _snapshot(client, logged_in_headers, project_id)

    assert response.status_code == 200, response.text
    flows = response.json()["flows"]
    assert [flow["id"] for flow in flows] == [flow_id]
    [copy] = flows[0]["data"]["created_tools"]
    assert copy["id"] == tool["id"]
    assert copy["name"] == "post_to_support"
    assert copy["fields"] == _FIELDS


async def test_deployed_agent_calls_the_tool_and_fixed_fields_stay_fixed(
    client: AsyncClient, logged_in_headers, active_user
):
    project_id, tool, _ = await _editor(client, logged_in_headers)
    snapshot = (await _snapshot(client, logged_in_headers, project_id)).json()

    deployed = await _deploy(client, logged_in_headers, snapshot)

    serving_id = deployed["project"]["id"]
    [served_tool] = await _deployed_tools(client, logged_in_headers, serving_id)
    assert served_tool["id"] != tool["id"]
    [flow] = deployed["flows"]
    assert "created_tools" not in flow["data"]
    assert (await _rows(flow["id"]))[0]["tool_id"] == served_tool["id"]
    assert await _run_tool(flow["id"], active_user.id, {"message": "hi"}) == "#support|hi"
    refused = await _run_tool(flow["id"], active_user.id, {"message": "hi", "channel": "#general"})
    assert refused == "channel is fixed for this tool and can't be set."


async def test_deployment_keeps_its_copy_until_the_next_deploy(client: AsyncClient, logged_in_headers, active_user):
    project_id, tool, _ = await _editor(client, logged_in_headers)
    deployed = await _deploy(client, logged_in_headers, (await _snapshot(client, logged_in_headers, project_id)).json())
    serving_id, flow_id = deployed["project"]["id"], deployed["flows"][0]["id"]

    edit = {"fields": {**_FIELDS, "channel": {"fixed": "#other"}}}
    edited = await client.patch(
        f"api/v1/projects/{project_id}/tools/{tool['id']}", json=edit, headers=logged_in_headers
    )
    assert edited.status_code == 200, edited.text
    assert await _run_tool(flow_id, active_user.id, {"message": "hi"}) == "#support|hi"

    redeployed = await _deploy(
        client,
        logged_in_headers,
        (await _snapshot(client, logged_in_headers, project_id)).json(),
        previous=deployed,
    )
    assert [f["id"] for f in redeployed["flows"]] == [flow_id]
    assert len(await _deployed_tools(client, logged_in_headers, serving_id)) == 1
    assert await _run_tool(flow_id, active_user.id, {"message": "hi"}) == "#other|hi"


async def test_deploy_names_a_tool_the_project_no_longer_has(client: AsyncClient, logged_in_headers):
    project_id = await _project(client, logged_in_headers)
    await _flow(client, logged_in_headers, project_id, str(uuid4()))

    response = await _snapshot(client, logged_in_headers, project_id)

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail.startswith("Flow ")
    assert 'uses the tool "post", which no longer exists in this project.' in detail


async def test_switched_off_row_for_a_missing_tool_does_not_block_a_deploy(client: AsyncClient, logged_in_headers):
    project_id = await _project(client, logged_in_headers)
    row = {"kind": "created", "tool_id": str(uuid4()), "id": "row-1", "label": "post", "status": False}
    payload = {"name": f"flow-{uuid4().hex}", "data": _agent_flow("", digest_row=row), "folder_id": project_id}
    assert (await client.post("api/v1/flows/", json=payload, headers=logged_in_headers)).status_code == 201

    response = await _snapshot(client, logged_in_headers, project_id)

    assert response.status_code == 200, response.text
    assert "created_tools" not in response.json()["flows"][0]["data"]


async def test_agent_with_component_rows_deploys_and_runs(client: AsyncClient, logged_in_headers, active_user):
    """Ordinary catalog rows deploy too, including a row whose secret setting was left empty."""
    from tests.unit.api.test_tool_catalog_public_refusal import _agent_node, _row

    project_id = await _project(client, logged_in_headers)
    action = {"name": "evaluate_expression", "tags": ["evaluate_expression"], "status": True}
    agent = _agent_node({**_row("CalculatorComponent", {}), "actions": [action]})
    rows = agent["data"]["node"]["template"]["tool_catalog"]["value"]
    rows.append({**_row("TavilySearchComponent", {"api_key": ""}), "id": "row-2", "status": False})
    payload = {"name": f"flow-{uuid4().hex}", "data": {"nodes": [agent], "edges": []}, "folder_id": project_id}
    assert (await client.post("api/v1/flows/", json=payload, headers=logged_in_headers)).status_code == 201

    snapshot = await _snapshot(client, logged_in_headers, project_id)

    assert snapshot.status_code == 200, snapshot.text
    deployed = await _deploy(client, logged_in_headers, snapshot.json())
    flow_id = deployed["flows"][0]["id"]
    assert (await _rows(flow_id))[1]["settings"] == {"api_key": ""}
    [calculator] = await build_catalog_tools(_agent(flow_id, active_user.id, "Agent-cat1"), await _rows(flow_id))
    assert "4" in str(await calculator.ainvoke({"expression": "2+2"}))


async def test_missing_tool_refusal_carries_its_error_code(client: AsyncClient, logged_in_headers):
    """The control plane keys on the code, not the sentence, so the code must survive the snapshot route."""
    project_id = await _project(client, logged_in_headers)
    await _flow(client, logged_in_headers, project_id, str(uuid4()))

    response = await _snapshot(client, logged_in_headers, project_id)

    assert response.status_code == 422
    assert response.headers["X-Langflow-Error-Code"] == "snapshot_created_tool_missing"


async def test_redeploy_after_a_rename_points_the_rows_at_the_renamed_copy(
    client: AsyncClient, logged_in_headers, active_user
):
    project_id, tool, _ = await _editor(client, logged_in_headers)
    deployed = await _deploy(client, logged_in_headers, (await _snapshot(client, logged_in_headers, project_id)).json())
    serving_id, flow_id = deployed["project"]["id"], deployed["flows"][0]["id"]
    renamed = await client.patch(
        f"api/v1/projects/{project_id}/tools/{tool['id']}", json={"name": "post_to_helpdesk"}, headers=logged_in_headers
    )
    assert renamed.status_code == 200, renamed.text

    await _deploy(
        client, logged_in_headers, (await _snapshot(client, logged_in_headers, project_id)).json(), previous=deployed
    )

    by_name = {t["name"]: t["id"] for t in await _deployed_tools(client, logged_in_headers, serving_id)}
    assert (await _rows(flow_id))[0]["tool_id"] == by_name["post_to_helpdesk"]
    assert await _run_tool(flow_id, active_user.id, {"message": "hi"}) == "#support|hi"


async def _plain_flow(client: AsyncClient, headers: dict, project_id: str) -> str:
    payload = {"name": f"flow-{uuid4().hex}", "data": {"nodes": [], "edges": []}, "folder_id": project_id}
    response = await client.post("api/v1/flows/", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def test_unused_tool_with_a_literal_secret_does_not_block_a_deploy(client: AsyncClient, logged_in_headers):
    project_id = await _project(client, logged_in_headers)
    flow_id = await _plain_flow(client, logged_in_headers, project_id)
    await _tool(client, logged_in_headers, project_id)  # token fixed to a literal secret

    response = await _snapshot(client, logged_in_headers, project_id)

    assert response.status_code == 200, response.text
    assert [flow["id"] for flow in response.json()["flows"]] == [flow_id]


async def test_used_tool_with_a_literal_secret_names_the_flow_and_the_tool(client: AsyncClient, logged_in_headers):
    project_id = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, project_id)
    flow_id = await _flow(client, logged_in_headers, project_id, tool["id"])
    flow_name = (await client.get(f"api/v1/flows/{flow_id}", headers=logged_in_headers)).json()["name"]

    response = await _snapshot(client, logged_in_headers, project_id)

    assert response.status_code == 422
    assert response.headers["X-Langflow-Error-Code"] == "snapshot_created_tool_unsafe"
    detail = response.json()["detail"]
    assert f'Flow "{flow_name}" uses the tool "post"' in detail
    assert "Bind its secret fields to a global variable" in detail


async def test_project_with_only_created_tools_is_empty(client: AsyncClient, logged_in_headers):
    project_id = await _project(client, logged_in_headers)
    await _tool(client, logged_in_headers, project_id, fields=_FIELDS)

    response = await _snapshot(client, logged_in_headers, project_id)

    assert response.status_code == 422
    assert response.headers["X-Langflow-Error-Code"] == "snapshot_empty"


@pytest.mark.parametrize("listing", ["flows_list", "components_list"])
async def test_new_project_cannot_take_a_created_tool(client: AsyncClient, logged_in_headers, listing):
    home = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, home, fields=_FIELDS)
    name = f"project-{uuid4().hex}"

    response = await client.post(
        "api/v1/projects/", json={"name": name, listing: [tool["id"]]}, headers=logged_in_headers
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == f"Created tools can only be changed through /api/v1/projects/{home}/tools."
    moved = await client.get(f"api/v1/projects/{home}/tools/{tool['id']}", headers=logged_in_headers)
    assert moved.status_code == 200
    projects = (await client.get("api/v1/projects/", headers=logged_in_headers)).json()
    assert name not in {p["name"] for p in projects}


async def test_another_users_tool_id_looks_unknown_to_a_new_project(client: AsyncClient, logged_in_headers, user_two):
    home = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, home, fields=_FIELDS)
    login = await client.post("api/v1/login", data={"username": user_two.username, "password": "hashed_password"})
    other = {"Authorization": f"Bearer {login.json()['access_token']}"}

    unknown = await client.post(
        "api/v1/projects/", json={"name": f"p-{uuid4().hex}", "components_list": [str(uuid4())]}, headers=other
    )
    foreign = await client.post(
        "api/v1/projects/", json={"name": f"p-{uuid4().hex}", "components_list": [tool["id"]]}, headers=other
    )

    assert foreign.status_code == unknown.status_code == 201, foreign.text
    assert home not in foreign.text
    stored = await client.get(f"api/v1/projects/{home}/tools/{tool['id']}", headers=logged_in_headers)
    assert stored.status_code == 200
    assert stored.json() == tool


async def test_project_upsert_create_cannot_take_a_created_tool(client: AsyncClient, logged_in_headers):
    home = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, home, fields=_FIELDS)
    new_id = str(uuid4())

    response = await client.put(
        f"api/v1/projects/{new_id}",
        json={"name": f"p-{uuid4().hex}", "flows_list": [tool["id"]]},
        headers=logged_in_headers,
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == f"Created tools can only be changed through /api/v1/projects/{home}/tools."
    assert (await client.get(f"api/v1/projects/{new_id}", headers=logged_in_headers)).status_code == 404
    assert (
        await client.get(f"api/v1/projects/{home}/tools/{tool['id']}", headers=logged_in_headers)
    ).status_code == 200


async def test_switched_off_row_for_a_literal_secret_tool_deploys_without_the_secret(
    client: AsyncClient, logged_in_headers
):
    from tests.unit.api.v1.test_created_tools import _SECRET

    project_id = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, project_id)  # token fixed to a literal secret
    row = {"kind": "created", "tool_id": tool["id"], "id": "row-1", "label": "post", "status": False}
    payload = {"name": f"flow-{uuid4().hex}", "data": _agent_flow("", digest_row=row), "folder_id": project_id}
    assert (await client.post("api/v1/flows/", json=payload, headers=logged_in_headers)).status_code == 201

    response = await _snapshot(client, logged_in_headers, project_id)

    assert response.status_code == 200, response.text
    assert _SECRET not in response.text
    assert "created_tools" not in response.json()["flows"][0]["data"]


async def test_agent_with_an_empty_bound_api_key_deploys_and_keeps_it_empty(client: AsyncClient, logged_in_headers):
    """An Agent whose API key was never set (bound, empty) has nothing to scrub, so the strict capture accepts it."""
    import json
    from pathlib import Path

    starter = Path(__file__).parents[4] / "base/langflow/initial_setup/starter_projects/Simple Agent.json"
    data = json.loads(starter.read_text())["data"]
    api_key = next(n for n in data["nodes"] if n["data"]["type"] == "Agent")["data"]["node"]["template"]["api_key"]
    assert (api_key["load_from_db"], api_key["value"]) == (True, "")
    project_id = await _project(client, logged_in_headers)
    payload = {"name": f"flow-{uuid4().hex}", "data": data, "folder_id": project_id}
    assert (await client.post("api/v1/flows/", json=payload, headers=logged_in_headers)).status_code == 201

    response = await _snapshot(client, logged_in_headers, project_id)

    assert response.status_code == 200, response.text
    nodes = response.json()["flows"][0]["data"]["nodes"]
    agent = next(n for n in nodes if n["data"]["type"] == "Agent")
    assert agent["data"]["node"]["template"]["api_key"]["value"] == ""
