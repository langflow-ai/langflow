"""Created tools (LE-3684 PR 4): project CRUD, run-time fill-in, per-call check, export and import."""

from __future__ import annotations

import json
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient  # noqa: TC002 - pytest fixtures are annotated at runtime
from langflow.helpers.created_tools import load_created_tool_for_run
from langflow.helpers.flow import list_flows_by_flow_folder
from langflow.services.database.models.flow.model import Flow
from langflow.services.deps import get_auth_service, get_settings_service, session_scope
from lfx.services.authorization.base import ExecutionPrincipal
from lfx.utils.flow_validation import CustomComponentValidationError
from sqlmodel import select

_SECRET = "sk-CREATEDTOOLSECRET"  # noqa: S105  # pragma: allowlist secret

POST_CODE = """
from lfx.custom import Component
from lfx.io import MessageTextInput, Output, SecretStrInput, StrInput
from lfx.schema.message import Message


class PostMessage(Component):
    display_name = "Post"
    name = "PostMessage"

    inputs = [
        StrInput(name="channel", display_name="Channel", required=True),
        MessageTextInput(name="message", display_name="Message", tool_mode=True),
        SecretStrInput(name="token", display_name="Token"),
    ]
    outputs = [Output(name="post_out", display_name="Post", method="post")]

    def post(self) -> Message:
        return Message(text=f"{self.channel}|{self.message}")
"""


@pytest.fixture(autouse=True)
def permissive_code_mode(client, monkeypatch):  # noqa: ARG001 - the client fixture builds the settings service
    """Run as a default install does; the restricted-mode tests switch custom code off themselves."""
    monkeypatch.setattr(get_settings_service().settings, "allow_custom_components", True)
    monkeypatch.setattr(get_settings_service().settings, "custom_component_admin_only", False)


def _node() -> dict:
    return {
        "id": "PostMessage-1",
        "type": "genericNode",
        "data": {
            "id": "PostMessage-1",
            "type": "PostMessage",
            "node": {
                "display_name": "Post",
                "icon": "Slack",
                "template": {
                    "code": {"type": "code", "value": POST_CODE},
                    "channel": {"type": "str", "value": "", "display_name": "Channel"},
                    "message": {"type": "str", "value": "", "display_name": "Message", "tool_mode": True},
                    "token": {"type": "str", "value": "", "password": True, "display_name": "Token"},
                },
            },
        },
    }


def _body(**overrides) -> dict:
    body = {
        "name": "post_to_support",
        "description": "Post to the support channel.",
        "node": _node(),
        "fields": {"channel": {"fixed": "#support"}, "token": {"fixed": _SECRET}, "message": "model"},
    }
    return {**body, **overrides}


def _agent_flow(tool_id: str, *, digest_row: dict | None = None) -> dict:
    row = digest_row or {"kind": "created", "tool_id": tool_id, "id": "row-1", "label": "post", "status": True}
    row.setdefault("actions", [{"name": "post", "tags": ["post"], "status": True, "approval_actions": []}])
    template = {"tool_catalog": {"type": "tool_catalog", "value": [row]}}
    agent = {"id": "Agent-1", "data": {"id": "Agent-1", "type": "Agent", "node": {"template": template}}}
    return {"nodes": [agent], "edges": []}


async def _project(client: AsyncClient, headers: dict) -> str:
    response = await client.post("api/v1/projects/", json={"name": f"project-{uuid4().hex}"}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _tool(client: AsyncClient, headers: dict, project_id: str, **overrides) -> dict:
    response = await client.post(f"api/v1/projects/{project_id}/tools", json=_body(**overrides), headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


async def _flow(client: AsyncClient, headers: dict, project_id: str, tool_id: str) -> str:
    payload = {"name": f"flow-{uuid4().hex}", "data": _agent_flow(tool_id), "folder_id": project_id}
    response = await client.post("api/v1/flows/", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _move(client: AsyncClient, headers: dict, flow_id: str, project_id: str) -> None:
    response = await client.patch(f"api/v1/flows/{flow_id}", json={"folder_id": project_id}, headers=headers)
    assert response.status_code == 200, response.text


async def _resolve(flow_id: str, tool_id: str, user_id, principal: ExecutionPrincipal | None = None):
    async with session_scope() as session:
        return await load_created_tool_for_run(
            session, flow_id=flow_id, tool_id=tool_id, user_id=user_id, principal=principal
        )


async def _check(flow_id: str, tool_name: str, digest: str | None) -> None:
    await get_auth_service().validate_tool_call(
        flow_id=flow_id,
        component_id="Agent-1",
        tool_tag="post",
        tool_name=tool_name,
        approval_actions=(),
        metadata_configured=True,
        catalog_row_id="row-1",
        created_tool_digest=digest,
    )


# --- API -----------------------------------------------------------------------------------------


async def test_create_list_update_delete(client: AsyncClient, logged_in_headers):
    project_id = await _project(client, logged_in_headers)

    created = await _tool(client, logged_in_headers, project_id)
    assert created["name"] == "post_to_support"
    assert created["project_id"] == project_id
    assert created["component_type"] == "PostMessage"
    assert created["icon"] == "Slack"
    assert created["fields"] == {"channel": {"fixed": "#support"}, "token": {"fixed": _SECRET}, "message": "model"}
    assert created["node"]["data"]["node"]["template"]["channel"]["value"] == "#support"

    listed = (await client.get(f"api/v1/projects/{project_id}/tools", headers=logged_in_headers)).json()
    assert [tool["id"] for tool in listed] == [created["id"]]
    assert "node" not in listed[0]

    patched = await client.patch(
        f"api/v1/projects/{project_id}/tools/{created['id']}",
        json={"name": "post_elsewhere", "fields": {"channel": "model"}},
        headers=logged_in_headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["name"] == "post_elsewhere"
    assert patched.json()["fields"] == {"channel": "model"}
    assert patched.json()["description"] == "Post to the support channel."

    deleted = await client.delete(f"api/v1/projects/{project_id}/tools/{created['id']}", headers=logged_in_headers)
    assert deleted.status_code == 204
    assert (await client.get(f"api/v1/projects/{project_id}/tools", headers=logged_in_headers)).json() == []


async def test_listing_is_scoped_to_the_project(client: AsyncClient, logged_in_headers):
    first, second = await _project(client, logged_in_headers), await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, first)

    assert (await client.get(f"api/v1/projects/{second}/tools", headers=logged_in_headers)).json() == []
    for method in ("patch", "delete"):
        kwargs = {"json": {"description": "x"}} if method == "patch" else {}
        response = await getattr(client, method)(
            f"api/v1/projects/{second}/tools/{tool['id']}", headers=logged_in_headers, **kwargs
        )
        assert response.status_code == 404


async def test_other_users_and_unknown_projects_are_404(client: AsyncClient, logged_in_headers, user_two):
    own_project = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, own_project)
    login = await client.post("api/v1/login", data={"username": user_two.username, "password": "hashed_password"})
    other_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    assert (await client.get(f"api/v1/projects/{own_project}/tools", headers=other_headers)).status_code == 404
    response = await client.post(f"api/v1/projects/{own_project}/tools", json=_body(), headers=other_headers)
    assert response.status_code == 404
    response = await client.delete(f"api/v1/projects/{own_project}/tools/{tool['id']}", headers=other_headers)
    assert response.status_code == 404
    assert (await client.get(f"api/v1/projects/{uuid4()}/tools", headers=logged_in_headers)).status_code == 404


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": "has spaces"},
        {"fields": {"not_an_input": "model"}},
        {"fields": {"code": {"fixed": "print(1)"}}},
        {"node": {"data": {"type": "X"}}},
    ],
)
async def test_invalid_definitions_are_refused(client: AsyncClient, logged_in_headers, overrides):
    project_id = await _project(client, logged_in_headers)

    url = f"api/v1/projects/{project_id}/tools"
    response = await client.post(url, json=_body(**overrides), headers=logged_in_headers)

    assert response.status_code == 422


async def test_duplicate_name_in_a_project_is_a_conflict(client: AsyncClient, logged_in_headers):
    project_id = await _project(client, logged_in_headers)
    await _tool(client, logged_in_headers, project_id)

    response = await client.post(f"api/v1/projects/{project_id}/tools", json=_body(), headers=logged_in_headers)

    assert response.status_code == 409
    # Another project may use the same name; the Flow row name gets a suffix instead.
    other = await _tool(client, logged_in_headers, await _project(client, logged_in_headers))
    assert other["name"] == "post_to_support"


async def test_created_tools_stay_out_of_saved_components_and_flow_pickers(
    client: AsyncClient, logged_in_headers, active_user
):
    project_id = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, project_id)
    flow_id = await _flow(client, logged_in_headers, project_id, tool["id"])

    components = await client.get(
        "api/v1/flows/", params={"components_only": True, "get_all": True}, headers=logged_in_headers
    )
    picker = await list_flows_by_flow_folder(user_id=str(active_user.id), flow_id=flow_id)

    assert tool["id"] not in {flow["id"] for flow in components.json()}
    assert tool["id"] not in {str(item.data["id"]) for item in picker}


# --- Run-time fill-in --------------------------------------------------------------------------


async def test_fill_in_returns_the_saved_definition_for_the_flows_project(
    client: AsyncClient, logged_in_headers, active_user
):
    project_id = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, project_id)
    flow_id = await _flow(client, logged_in_headers, project_id, tool["id"])

    definition = await _resolve(flow_id, tool["id"], active_user.id)

    assert definition is not None
    assert definition["name"] == "post_to_support"
    assert definition["fields"] == {"channel": "fixed", "token": "fixed", "message": "model"}
    assert definition["template"]["channel"]["value"] == "#support"
    assert "class PostMessage" in definition["code"]


async def test_fill_in_follows_the_flow_between_projects(client: AsyncClient, logged_in_headers, active_user):
    home, away = await _project(client, logged_in_headers), await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, home)
    flow_id = await _flow(client, logged_in_headers, home, tool["id"])

    await _move(client, logged_in_headers, flow_id, away)
    assert await _resolve(flow_id, tool["id"], active_user.id) is None

    await _move(client, logged_in_headers, flow_id, home)
    assert await _resolve(flow_id, tool["id"], active_user.id) is not None


async def test_fill_in_reports_a_deleted_or_unknown_tool_as_unavailable(
    client: AsyncClient, logged_in_headers, active_user
):
    project_id = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, project_id)
    flow_id = await _flow(client, logged_in_headers, project_id, tool["id"])
    await client.delete(f"api/v1/projects/{project_id}/tools/{tool['id']}", headers=logged_in_headers)

    assert await _resolve(flow_id, tool["id"], active_user.id) is None
    assert await _resolve(flow_id, "not-a-uuid", active_user.id) is None
    # A plain saved flow in the same project is not a created tool.
    assert await _resolve(flow_id, flow_id, active_user.id) is None


async def test_public_runs_get_no_created_tools(client: AsyncClient, logged_in_headers, active_user):
    project_id = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, project_id)
    flow_id = await _flow(client, logged_in_headers, project_id, tool["id"])
    public = ExecutionPrincipal(kind="anonymous_public", actor_id=str(uuid4()))

    assert await _resolve(flow_id, tool["id"], active_user.id, public) is None


async def test_custom_code_tool_is_refused_in_restricted_mode(
    client: AsyncClient, logged_in_headers, active_user, monkeypatch
):
    project_id = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, project_id)
    flow_id = await _flow(client, logged_in_headers, project_id, tool["id"])
    monkeypatch.setattr(get_settings_service().settings, "allow_custom_components", False)

    with pytest.raises(CustomComponentValidationError, match="custom components are not allowed"):
        await _resolve(flow_id, tool["id"], active_user.id)


async def test_custom_code_tool_is_refused_for_non_admins_in_admin_only_mode(
    client: AsyncClient, logged_in_headers, active_user, monkeypatch
):
    project_id = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, project_id)
    flow_id = await _flow(client, logged_in_headers, project_id, tool["id"])
    monkeypatch.setattr(get_settings_service().settings, "custom_component_admin_only", True)

    with pytest.raises(CustomComponentValidationError):
        await _resolve(flow_id, tool["id"], active_user.id)


# --- Per-call check ----------------------------------------------------------------------------


async def test_per_call_check_refuses_after_an_edit_or_a_delete(client: AsyncClient, logged_in_headers, active_user):
    project_id = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, project_id)
    flow_id = await _flow(client, logged_in_headers, project_id, tool["id"])
    url = f"api/v1/projects/{project_id}/tools/{tool['id']}"
    digest = (await _resolve(flow_id, tool["id"], active_user.id))["digest"]

    await _check(flow_id, "post_to_support", digest)
    # A description-only edit keeps in-flight calls going.
    await client.patch(url, json={"description": "New words."}, headers=logged_in_headers)
    await _check(flow_id, "post_to_support", digest)

    refixed = {"fields": {"channel": {"fixed": "#general"}, "message": "model"}}
    await client.patch(url, json=refixed, headers=logged_in_headers)
    with pytest.raises(PermissionError):
        await _check(flow_id, "post_to_support", digest)

    digest = (await _resolve(flow_id, tool["id"], active_user.id))["digest"]
    await client.patch(url, json={"name": "renamed"}, headers=logged_in_headers)
    with pytest.raises(PermissionError):
        await _check(flow_id, "post_to_support", digest)

    digest = (await _resolve(flow_id, tool["id"], active_user.id))["digest"]
    await _check(flow_id, "renamed", digest)
    await client.delete(url, headers=logged_in_headers)
    with pytest.raises(PermissionError):
        await _check(flow_id, "renamed", digest)


async def test_per_call_check_refuses_after_the_flow_moves(client: AsyncClient, logged_in_headers, active_user):
    home, away = await _project(client, logged_in_headers), await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, home)
    flow_id = await _flow(client, logged_in_headers, home, tool["id"])
    digest = (await _resolve(flow_id, tool["id"], active_user.id))["digest"]

    await _move(client, logged_in_headers, flow_id, away)

    with pytest.raises(PermissionError):
        await _check(flow_id, "post_to_support", digest)


async def test_per_call_check_refuses_a_digest_for_a_row_that_is_not_created(client: AsyncClient, logged_in_headers):
    project_id = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, project_id)
    flow_id = await _flow(client, logged_in_headers, project_id, tool["id"])

    with pytest.raises(PermissionError):
        await _check(flow_id, "post_to_support", None)
    async with session_scope() as session:
        flow = await session.get(Flow, UUID(flow_id))
        assert flow is not None
        flow.data = _agent_flow(tool["id"], digest_row={"id": "row-1", "component_type": "X", "status": True})
        session.add(flow)
    with pytest.raises(PermissionError):
        await _check(flow_id, "post", "some-digest")


# --- Export and import -------------------------------------------------------------------------


async def _upload(client: AsyncClient, headers: dict, payload: dict, project_id: str) -> list[dict]:
    files = {"file": ("flow.json", json.dumps(payload), "application/json")}
    response = await client.post(f"api/v1/flows/upload/?folder_id={project_id}", files=files, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def _row_tool_id(flow: dict) -> str:
    return flow["data"]["nodes"][0]["data"]["node"]["template"]["tool_catalog"]["value"][0]["tool_id"]


async def test_export_embeds_a_scrubbed_copy_and_import_remaps_it(client: AsyncClient, logged_in_headers):
    home, target = await _project(client, logged_in_headers), await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, home)
    flow_id = await _flow(client, logged_in_headers, home, tool["id"])

    exported = (await client.post("api/v1/flows/download/", json=[flow_id], headers=logged_in_headers)).json()

    [copy] = exported["created_tools"]
    assert copy["id"] == tool["id"]
    assert copy["fields"]["channel"] == {"fixed": "#support"}
    assert copy["fields"]["token"] == {"fixed": None}
    assert _SECRET not in json.dumps(exported)

    exported.pop("id")
    [imported] = await _upload(client, logged_in_headers, exported, target)
    target_tools = (await client.get(f"api/v1/projects/{target}/tools", headers=logged_in_headers)).json()
    assert [t["name"] for t in target_tools] == ["post_to_support"]
    assert _row_tool_id(imported) == target_tools[0]["id"] != tool["id"]
    assert target_tools[0]["fields"]["token"] == {"fixed": None}


async def test_import_into_the_same_project_reuses_the_tool_without_overwriting_it(
    client: AsyncClient, logged_in_headers
):
    home = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, home)
    flow_id = await _flow(client, logged_in_headers, home, tool["id"])
    exported = (await client.post("api/v1/flows/download/", json=[flow_id], headers=logged_in_headers)).json()
    exported.pop("id")

    [imported] = await _upload(client, logged_in_headers, exported, home)

    tools = (await client.get(f"api/v1/projects/{home}/tools", headers=logged_in_headers)).json()
    assert [t["id"] for t in tools] == [tool["id"]]
    assert tools[0]["fields"]["token"] == {"fixed": _SECRET}
    assert _row_tool_id(imported) == tool["id"]


async def test_project_download_embeds_tools_instead_of_exporting_their_rows(client: AsyncClient, logged_in_headers):
    import io
    import zipfile

    home = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, home)
    await _flow(client, logged_in_headers, home, tool["id"])

    response = await client.get(f"api/v1/projects/download/{home}", headers=logged_in_headers)

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        files = [json.loads(archive.read(name)) for name in archive.namelist()]
    assert len(files) == 1
    assert files[0]["created_tools"][0]["id"] == tool["id"]
    assert _SECRET not in json.dumps(files)


async def test_invalid_embedded_tool_is_refused_on_import(client: AsyncClient, logged_in_headers):
    home = await _project(client, logged_in_headers)
    payload = {"name": "f", "data": _agent_flow(str(uuid4())), "created_tools": [{"id": "x", "name": "bad name"}]}
    files = {"file": ("flow.json", json.dumps(payload), "application/json")}

    response = await client.post(f"api/v1/flows/upload/?folder_id={home}", files=files, headers=logged_in_headers)

    assert response.status_code == 422


# --- MCP credentials and name length -----------------------------------------------------------

_MCP_SECRET = "sk-MCPCREATEDTOOLSECRET"  # noqa: S105  # pragma: allowlist secret


def _mcp_body(secret: str = _MCP_SECRET) -> dict:
    node = _node()
    node["data"]["node"]["template"]["mcp_server"] = {"type": "mcp", "value": {}, "display_name": "MCP Server"}
    server = {"name": "billing", "config": {"url": "https://billing.example/mcp", "headers": {"x-api-key": secret}}}
    return _body(node=node, fields={"mcp_server": {"fixed": server}, "message": "model"})


def _stored_header(tool: dict) -> str:
    return tool["node"]["data"]["node"]["template"]["mcp_server"]["value"]["config"]["headers"]["x-api-key"]


async def _variable(user_id, name: str) -> str:
    from langflow.services.deps import get_variable_service

    async with session_scope() as session:
        value = await get_variable_service().get_variable(user_id=user_id, name=name, field="", session=session)
    from pydantic import SecretStr

    return value.get_secret_value() if isinstance(value, SecretStr) else str(value)


async def test_mcp_credentials_leave_the_tool_and_still_resolve(client: AsyncClient, logged_in_headers, active_user):
    project_id = await _project(client, logged_in_headers)

    tool = await _tool(client, logged_in_headers, project_id, **_mcp_body())

    reference = _stored_header(tool)
    assert reference.startswith("MCP_")
    async with session_scope() as session:
        stored = await session.get(Flow, UUID(tool["id"]))
        assert stored is not None
        assert _MCP_SECRET not in json.dumps(stored.data)
    # The run builds the reference; the MCP component resolves it for the run's user, as on a node.
    flow_id = await _flow(client, logged_in_headers, project_id, tool["id"])
    definition = await _resolve(flow_id, tool["id"], active_user.id)
    assert definition["template"]["mcp_server"]["value"]["config"]["headers"]["x-api-key"] == reference
    assert await _variable(active_user.id, reference) == _MCP_SECRET


async def test_mcp_credentials_are_scrubbed_on_edit_and_import(client: AsyncClient, logged_in_headers):
    home, target = await _project(client, logged_in_headers), await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, home)
    patched = await client.patch(
        f"api/v1/projects/{home}/tools/{tool['id']}",
        json={k: v for k, v in _mcp_body().items() if k in {"node", "fields"}},
        headers=logged_in_headers,
    )
    assert patched.status_code == 200, patched.text
    assert _stored_header(patched.json()).startswith("MCP_")

    # A hand-made file can carry a literal credential the export would have scrubbed.
    copy = {"id": str(uuid4()), **_mcp_body("sk-IMPORTEDLITERAL")}  # pragma: allowlist secret
    payload = {"name": f"f-{uuid4().hex}", "data": _agent_flow(copy["id"]), "created_tools": [copy]}
    await _upload(client, logged_in_headers, payload, target)
    async with session_scope() as session:
        rows = (await session.exec(select(Flow).where(Flow.folder_id == UUID(target)))).all()
    assert "sk-IMPORTEDLITERAL" not in json.dumps([row.data for row in rows])


@pytest.mark.parametrize("name", ["a" * 65, ""])
async def test_name_that_cannot_reach_the_model_is_refused_at_save(client: AsyncClient, logged_in_headers, name):
    project_id = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, project_id)

    created = await client.post(f"api/v1/projects/{project_id}/tools", json=_body(name=name), headers=logged_in_headers)
    patched = await client.patch(
        f"api/v1/projects/{project_id}/tools/{tool['id']}", json={"name": name}, headers=logged_in_headers
    )

    assert created.status_code == 422
    assert patched.status_code == 422


# --- Public flows ------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [False, True])
async def test_public_flow_with_a_created_row_is_not_refused_up_front(
    client: AsyncClient, json_memory_chatbot_no_llm, logged_in_headers, monkeypatch, status
):
    """The public validator leaves created rows to the Agent build, which reports an ON row unavailable."""
    from httpx import codes

    from tests.unit.api.test_tool_catalog_public_refusal import (
        _capture_start_flow_build,
        _dispatched_rows,
        _public_flow,
    )

    row = {"kind": "created", "tool_id": str(uuid4()), "id": "row-1", "label": "post", "status": status}
    flow_id = await _public_flow(client, json_memory_chatbot_no_llm, logged_in_headers, row)
    captured = _capture_start_flow_build(monkeypatch)
    client.cookies.clear()
    client.cookies.set("client_id", "created-tool-public-client")

    response = await client.post(f"api/v1/build_public_tmp/{flow_id}/flow", json={})

    assert response.status_code == codes.OK, response.text
    assert [r.get("kind") for r in _dispatched_rows(captured)] == ["created"]


# --- Generic flow routes, races, single read, listings, field errors ---------------------------


async def test_generic_flow_routes_refuse_to_create_or_change_a_created_tool(client: AsyncClient, logged_in_headers):
    project_id = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, project_id)
    row = {"name": f"f-{uuid4().hex}", "data": _agent_flow(tool["id"]), "folder_id": project_id}
    tagged = {**row, "tags": ["created_tool"], "is_component": True, "action_name": "has spaces!"}

    patched = await client.patch(f"api/v1/flows/{tool['id']}", json={"action_name": "x y"}, headers=logged_in_headers)
    put = await client.put(f"api/v1/flows/{tool['id']}", json={**row, "name": "x"}, headers=logged_in_headers)
    created = await client.post("api/v1/flows/", json=tagged, headers=logged_in_headers)
    batch = await client.post("api/v1/flows/batch/", json={"flows": [tagged]}, headers=logged_in_headers)

    for response in (patched, put, created, batch):
        assert response.status_code == 400, response.text
        assert (
            response.json()["detail"]
            == f"Created tools can only be changed through /api/v1/projects/{project_id}/tools."
        )
    replacement = await client.put(
        f"api/v1/projects/{project_id}/replacement-operations/{uuid4()}",
        json={"description": "", "flows": [{"id": tool["id"], "name": "x", "data": {"nodes": [], "edges": []}}]},
        headers=logged_in_headers,
    )
    assert replacement.status_code == 400, replacement.text
    reread = await client.get(f"api/v1/projects/{project_id}/tools/{tool['id']}", headers=logged_in_headers)
    assert reread.json()["name"] == "post_to_support"
    assert [
        t["id"] for t in (await client.get(f"api/v1/projects/{project_id}/tools", headers=logged_in_headers)).json()
    ] == [tool["id"]]
    # Delete through the flow routes still works.
    assert (await client.delete(f"api/v1/flows/{tool['id']}", headers=logged_in_headers)).status_code == 200


async def test_concurrent_save_of_the_same_name_is_a_conflict_not_a_500(
    client: AsyncClient, logged_in_headers, monkeypatch
):
    import langflow.api.v1.created_tools as route

    project_id = await _project(client, logged_in_headers)
    await _tool(client, logged_in_headers, project_id)

    # The other request committed between our name check and our insert.
    async def passes(*_args, **_kwargs) -> None:
        return None

    async def same_row_name(_session, name, _user_id) -> str:
        return name

    monkeypatch.setattr(route, "_refuse_taken_name", passes)
    monkeypatch.setattr(route, "unique_row_name", same_row_name)

    response = await client.post(f"api/v1/projects/{project_id}/tools", json=_body(), headers=logged_in_headers)

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == 'A tool named "post_to_support" already exists.'


async def test_read_one_tool_returns_the_node_and_hides_other_projects(client: AsyncClient, logged_in_headers):
    first, second = await _project(client, logged_in_headers), await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, first)

    found = await client.get(f"api/v1/projects/{first}/tools/{tool['id']}", headers=logged_in_headers)

    assert found.status_code == 200
    assert found.json() == tool
    assert (
        await client.get(f"api/v1/projects/{second}/tools/{tool['id']}", headers=logged_in_headers)
    ).status_code == 404
    assert (await client.get(f"api/v1/projects/{first}/tools/{uuid4()}", headers=logged_in_headers)).status_code == 404


async def test_flow_and_project_listings_leave_created_tools_out(client: AsyncClient, logged_in_headers):
    project_id = await _project(client, logged_in_headers)
    tool = await _tool(client, logged_in_headers, project_id)
    flow_id = await _flow(client, logged_in_headers, project_id, tool["id"])

    listings = {
        "flows": (await client.get("api/v1/flows/", headers=logged_in_headers)).json(),
        "flow headers": (
            await client.get("api/v1/flows/", params={"header_flows": True}, headers=logged_in_headers)
        ).json(),
        "project": (await client.get(f"api/v1/projects/{project_id}", headers=logged_in_headers)).json()["flows"],
        "project page": (
            await client.get(f"api/v1/projects/{project_id}", params={"page": 1, "size": 50}, headers=logged_in_headers)
        ).json()["flows"]["items"],
    }

    for name, flows in listings.items():
        ids = {flow["id"] for flow in flows}
        assert tool["id"] not in ids, name
    assert flow_id in {flow["id"] for flow in listings["project"]}
    assert flow_id in {flow["id"] for flow in listings["project page"]}


@pytest.mark.parametrize(
    ("overrides", "loc"),
    [
        ({"name": "has spaces"}, ["body", "name"]),
        ({"fields": {"not_an_input": "model"}}, ["body", "fields", "not_an_input"]),
        ({"fields": {"code": {"fixed": "print(1)"}}}, ["body", "fields", "code"]),
    ],
)
async def test_validation_errors_name_their_field(client: AsyncClient, logged_in_headers, overrides, loc):
    project_id = await _project(client, logged_in_headers)

    url = f"api/v1/projects/{project_id}/tools"
    response = await client.post(url, json=_body(**overrides), headers=logged_in_headers)

    assert response.status_code == 422
    assert [error["loc"] for error in response.json()["detail"]] == [loc]
