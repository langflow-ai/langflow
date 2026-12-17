"""QA additions for created tools (LE-3684 PR 4): project upload, and the auth service hook lfx calls."""

from __future__ import annotations

import io
import json
import zipfile
from uuid import uuid4

import pytest
from httpx import AsyncClient  # noqa: TC002 - pytest fixtures are annotated at runtime
from langflow.services.deps import get_auth_service, get_settings_service
from lfx.services.authorization.base import ExecutionPrincipal

from tests.unit.api.v1.test_created_tools import _SECRET, _flow, _project, _tool


@pytest.fixture(autouse=True)
def permissive_code_mode(client, monkeypatch):  # noqa: ARG001 - the client fixture builds the settings service
    """The tools here are custom code, so run as a default install that allows it."""
    monkeypatch.setattr(get_settings_service().settings, "allow_custom_components", True)
    monkeypatch.setattr(get_settings_service().settings, "custom_component_admin_only", False)


def _created_row_tool_ids(flow: dict) -> list[str]:
    rows = flow["data"]["nodes"][0]["data"]["node"]["template"]["tool_catalog"]["value"]
    return [row["tool_id"] for row in rows if row.get("kind") == "created"]


async def test_project_upload_creates_the_embedded_tools_and_points_rows_at_them(
    client: AsyncClient, logged_in_headers
):
    home = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, home)
    await _flow(client, logged_in_headers, home, tool["id"])
    download = await client.get(f"api/v1/projects/download/{home}", headers=logged_in_headers)
    assert download.status_code == 200, download.text
    # Drop the flow ids so the upload creates new flows rather than refusing existing ones.
    archive_in = zipfile.ZipFile(io.BytesIO(download.content))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive_out:
        for name in archive_in.namelist():
            flow = json.loads(archive_in.read(name))
            flow.pop("id", None)
            archive_out.writestr(name, json.dumps(flow))

    uploaded = await client.post(
        "api/v1/projects/upload/",
        files={"file": ("project.zip", buffer.getvalue(), "application/zip")},
        headers=logged_in_headers,
    )

    assert uploaded.status_code == 201, uploaded.text
    [flow] = uploaded.json()
    new_project = flow["folder_id"]
    assert new_project != home
    tools = (await client.get(f"api/v1/projects/{new_project}/tools", headers=logged_in_headers)).json()
    assert [t["name"] for t in tools] == ["post_to_support"]
    assert tools[0]["id"] != tool["id"]
    assert _created_row_tool_ids(flow) == [tools[0]["id"]]
    # The file carried a scrubbed copy, so the secret is empty in the new project and the source keeps its own.
    assert tools[0]["fields"]["token"] == {"fixed": None}
    source = (await client.get(f"api/v1/projects/{home}/tools", headers=logged_in_headers)).json()
    assert source[0]["fields"]["token"] == {"fixed": _SECRET}


async def test_auth_service_fills_in_created_rows_for_the_flows_project_only(
    client: AsyncClient, logged_in_headers, active_user
):
    home, away = await _project(client, logged_in_headers), await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, home)
    flow_id = await _flow(client, logged_in_headers, home, tool["id"])
    stray_flow = await _flow(client, logged_in_headers, away, tool["id"])
    auth = get_auth_service()

    definition = await auth.get_created_tool(flow_id=flow_id, tool_id=tool["id"], user_id=active_user.id)
    elsewhere = await auth.get_created_tool(flow_id=stray_flow, tool_id=tool["id"], user_id=active_user.id)
    public = await auth.get_created_tool(
        flow_id=flow_id,
        tool_id=tool["id"],
        user_id=active_user.id,
        principal=ExecutionPrincipal(kind="anonymous_public", actor_id=str(uuid4())),
    )
    unknown_user = await auth.get_created_tool(flow_id=flow_id, tool_id=tool["id"], user_id=uuid4())

    assert definition is not None
    assert definition["name"] == "post_to_support"
    assert definition["digest"]
    assert elsewhere is None
    assert public is None
    assert unknown_user is None


# --- Round 2 (QA) ------------------------------------------------------------------------------


def _replacement_flow(flow: dict) -> dict:
    keys = ("id", "name", "description", "data", "is_component", "tags", "endpoint_name", "action_name")
    return {key: flow[key] for key in keys if key in flow}


async def test_project_replacement_keeps_created_tools_and_refuses_new_ones(client: AsyncClient, logged_in_headers):
    home = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, home)
    flow_id = await _flow(client, logged_in_headers, home, tool["id"])
    listing = (await client.get(f"api/v1/projects/{home}", headers=logged_in_headers)).json()["flows"]
    url = f"api/v1/projects/{home}/replacement-operations"

    rebuilt = await client.put(
        f"{url}/{uuid4()}",
        json={"description": "rebuilt", "flows": [_replacement_flow(f) for f in listing]},
        headers=logged_in_headers,
    )
    emptied = await client.put(f"{url}/{uuid4()}", json={"description": "", "flows": []}, headers=logged_in_headers)
    stored = (await client.get(f"api/v1/projects/{home}/tools/{tool['id']}", headers=logged_in_headers)).json()
    forged = {
        "id": str(uuid4()),
        "name": f"f-{uuid4().hex}",
        "data": {"nodes": [stored["node"]], "edges": []},
        "is_component": True,
        "tags": ["created_tool"],
    }
    created = await client.put(
        f"{url}/{uuid4()}", json={"description": "", "flows": [forged]}, headers=logged_in_headers
    )

    assert [f["id"] for f in listing] == [flow_id]
    assert rebuilt.status_code == 200, rebuilt.text
    assert emptied.status_code == 200, emptied.text
    assert created.status_code == 400, created.text
    assert "/tools" in created.json()["detail"]
    tools = (await client.get(f"api/v1/projects/{home}/tools", headers=logged_in_headers)).json()
    assert [(t["id"], t["name"]) for t in tools] == [(tool["id"], "post_to_support")]


async def test_uploading_an_exported_tool_row_is_refused(client: AsyncClient, logged_in_headers):
    home, away = await _project(client, logged_in_headers), await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, home)
    exported = await client.post("api/v1/flows/download/", json=[tool["id"]], headers=logged_in_headers)
    assert exported.status_code == 200, exported.text
    row = exported.json()
    row.pop("id", None)
    files = {"file": ("tool.json", json.dumps(row).encode(), "application/json")}

    response = await client.post(f"api/v1/flows/upload/?folder_id={away}", files=files, headers=logged_in_headers)

    assert response.status_code == 400, response.text
    assert "/tools" in response.json()["detail"]
    assert (await client.get(f"api/v1/projects/{away}/tools", headers=logged_in_headers)).json() == []


async def test_concurrent_rename_to_a_taken_name_is_a_conflict_not_a_500(
    client: AsyncClient, logged_in_headers, monkeypatch
):
    """Two tools renamed to one name at once: the loser gets the 409 a create gets (QA round 2: today a 500)."""
    import langflow.api.v1.created_tools as route

    project_id = await _project(client, logged_in_headers)
    await _tool(client, logged_in_headers, project_id, name="taken")
    other = await _tool(client, logged_in_headers, project_id, name="other")

    # The other request committed between our name check and our update.
    async def passes(*_args, **_kwargs) -> None:
        return None

    async def same_row_name(_session, name, _user_id) -> str:
        return name

    monkeypatch.setattr(route, "_refuse_taken_name", passes)
    monkeypatch.setattr(route, "unique_row_name", same_row_name)

    url = f"api/v1/projects/{project_id}/tools/{other['id']}"
    response = await client.patch(url, json={"name": "taken"}, headers=logged_in_headers)

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == 'A tool named "taken" already exists.'


async def test_mcp_project_settings_cannot_rename_a_created_tool(client: AsyncClient, logged_in_headers):
    """The project's MCP settings write action_name on every flow row in it (QA round 2: today they rename tools)."""
    project_id = await _project(client, logged_in_headers)
    await _tool(client, logged_in_headers, project_id, name="taken")
    tool = await _tool(client, logged_in_headers, project_id, name="post_to_support")
    settings = [{"id": tool["id"], "mcp_enabled": True, "action_name": "taken", "action_description": "renamed"}]

    await client.patch(f"api/v1/mcp/project/{project_id}", json={"settings": settings}, headers=logged_in_headers)

    names = [
        t["name"] for t in (await client.get(f"api/v1/projects/{project_id}/tools", headers=logged_in_headers)).json()
    ]
    assert sorted(names) == ["post_to_support", "taken"]
