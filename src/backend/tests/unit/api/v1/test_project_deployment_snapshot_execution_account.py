"""A deployment snapshot of a project that a serving plane runs as another account than its owner."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import pytest
from fastapi import status
from langflow.services.deployment_artifacts import activation
from langflow.services.deps import get_settings_service
from langflow.services.variable.constants import CREDENTIAL_TYPE, GENERIC_TYPE

from .test_project_deployment_snapshot import _create_project, _mcp_flow_payload, _second_user_headers

if TYPE_CHECKING:
    from httpx import AsyncClient

MCP_NAME = "MCP_DEMO_MCP_AUTHORIZATION_ABCD1234"
FIELD_NAME = "EXECUTION_ACCOUNT_API_KEY"


async def _add_variable(client: AsyncClient, headers: dict, name: str, *, kind: str = CREDENTIAL_TYPE) -> None:
    response = await client.post(
        "api/v1/variables/",
        json={"name": name, "value": "does-not-matter", "type": kind, "default_fields": []},
        headers=headers,
    )
    assert response.status_code == status.HTTP_201_CREATED, response.text


async def _user_id(client: AsyncClient, headers: dict) -> UUID:
    response = await client.get("api/v1/users/whoami", headers=headers)
    assert response.status_code == status.HTTP_200_OK, response.text
    return UUID(response.json()["id"])


def _bound_field_payload(project_id: str, *, reference: str) -> dict:
    return {
        "name": "Bound Field Reference",
        "folder_id": project_id,
        "is_component": False,
        "data": {
            "nodes": [
                {
                    "id": "node-1",
                    "data": {
                        "node": {
                            "template": {
                                "api_key": {
                                    "name": "api_key",
                                    "password": True,
                                    "load_from_db": True,
                                    "value": reference,
                                },
                            }
                        }
                    },
                }
            ],
            "edges": [],
        },
    }


def _run_as(monkeypatch: pytest.MonkeyPatch, account_id: UUID | None, calls: list[dict] | None = None) -> None:
    """Register a resolver the way a serving-plane extension does, for this test only."""

    async def resolver(**context) -> UUID | None:
        if calls is not None:
            calls.append({key: value for key, value in context.items() if key != "session"})
        return account_id

    monkeypatch.setattr(activation, "_extensions_loaded", True)
    monkeypatch.setattr(activation, "_snapshot_execution_account_resolver", resolver)


async def _snapshot(client: AsyncClient, headers: dict, project_id: str):
    return await client.get(f"api/v1/projects/{project_id}/deployment-snapshot", headers=headers)


def _refused(response) -> bool:
    return (
        response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        and response.headers.get("X-Langflow-Error-Code") == "snapshot_unsafe"
    )


@pytest.mark.asyncio
async def test_snapshot_keeps_an_mcp_reference_to_a_variable_the_execution_account_holds(
    client: AsyncClient, logged_in_headers, monkeypatch
) -> None:
    """The project owner deployed it, another account runs it and holds what its MCP server reads."""
    execution_headers = await _second_user_headers(client, username="execution-account-mcp")
    await _add_variable(client, execution_headers, MCP_NAME)
    project_id = await _create_project(client, logged_in_headers, name="run-as-mcp-project")
    flow = await client.post(
        "api/v1/flows/", json=_mcp_flow_payload(project_id, reference=MCP_NAME), headers=logged_in_headers
    )
    assert flow.status_code == status.HTTP_201_CREATED, flow.text

    # With no extension the owner's variables are the only ones that count.
    monkeypatch.setattr(activation, "_extensions_loaded", True)
    monkeypatch.setattr(activation, "_snapshot_execution_account_resolver", None)
    assert _refused(await _snapshot(client, logged_in_headers, project_id))

    calls: list[dict] = []
    _run_as(monkeypatch, await _user_id(client, execution_headers), calls)
    captured = await _snapshot(client, logged_in_headers, project_id)

    assert captured.status_code == status.HTTP_200_OK, captured.text
    template = captured.json()["flows"][0]["data"]["nodes"][0]["data"]["node"]["template"]
    assert template["mcp_server"]["value"]["config"]["headers"] == {"Authorization": MCP_NAME}
    assert calls == [{"project_id": UUID(project_id), "project_user_id": await _user_id(client, logged_in_headers)}]


@pytest.mark.asyncio
async def test_snapshot_keeps_a_bound_field_reference_to_a_variable_the_execution_account_holds(
    client: AsyncClient, logged_in_headers, monkeypatch
) -> None:
    execution_headers = await _second_user_headers(client, username="execution-account-field")
    await _add_variable(client, execution_headers, FIELD_NAME)
    project_id = await _create_project(client, logged_in_headers, name="run-as-field-project")
    flow = await client.post(
        "api/v1/flows/", json=_bound_field_payload(project_id, reference=FIELD_NAME), headers=logged_in_headers
    )
    assert flow.status_code == status.HTTP_201_CREATED, flow.text
    _run_as(monkeypatch, await _user_id(client, execution_headers))

    captured = await _snapshot(client, logged_in_headers, project_id)

    assert captured.status_code == status.HTTP_200_OK, captured.text
    body = captured.json()
    assert body["required_variables"] == [FIELD_NAME]
    assert body["flows"][0]["data"]["nodes"][0]["data"]["node"]["template"]["api_key"]["value"] == FIELD_NAME


@pytest.mark.asyncio
async def test_snapshot_still_keeps_a_reference_to_the_owners_own_variable(
    client: AsyncClient, logged_in_headers, monkeypatch
) -> None:
    """Naming an execution account adds its variables. It does not take the owner's away."""
    execution_headers = await _second_user_headers(client, username="execution-account-owner-held")
    await _add_variable(client, logged_in_headers, MCP_NAME)
    project_id = await _create_project(client, logged_in_headers, name="run-as-owner-held-project")
    flow = await client.post(
        "api/v1/flows/", json=_mcp_flow_payload(project_id, reference=MCP_NAME), headers=logged_in_headers
    )
    assert flow.status_code == status.HTTP_201_CREATED, flow.text
    _run_as(monkeypatch, await _user_id(client, execution_headers))

    assert (await _snapshot(client, logged_in_headers, project_id)).status_code == status.HTTP_200_OK


@pytest.mark.asyncio
async def test_snapshot_refuses_a_reference_neither_account_holds(
    client: AsyncClient, logged_in_headers, monkeypatch
) -> None:
    """A name-shaped literal is still refused: an execution account widens whose variables count, not the rule."""
    execution_headers = await _second_user_headers(client, username="execution-account-without-it")
    await _add_variable(client, execution_headers, "SOME_OTHER_VARIABLE")
    project_id = await _create_project(client, logged_in_headers, name="run-as-unknown-project")
    flow = await client.post(
        "api/v1/flows/",
        json=_mcp_flow_payload(project_id, reference="MCP_RAW_LITERAL_SECRET"),
        headers=logged_in_headers,
    )
    assert flow.status_code == status.HTTP_201_CREATED, flow.text
    _run_as(monkeypatch, await _user_id(client, execution_headers))

    response = await _snapshot(client, logged_in_headers, project_id)

    assert _refused(response)
    assert "MCP_RAW_LITERAL_SECRET" not in response.text


@pytest.mark.asyncio
async def test_snapshot_fails_closed_when_the_execution_account_cannot_be_resolved(
    client: AsyncClient, logged_in_headers, monkeypatch
) -> None:
    """A broken extension refuses the capture, even one the owner's own variables would have allowed."""
    await _add_variable(client, logged_in_headers, MCP_NAME)
    project_id = await _create_project(client, logged_in_headers, name="run-as-broken-resolver-project")
    flow = await client.post(
        "api/v1/flows/", json=_mcp_flow_payload(project_id, reference=MCP_NAME), headers=logged_in_headers
    )
    assert flow.status_code == status.HTTP_201_CREATED, flow.text

    async def broken(**_context):
        msg = "binding table unavailable"
        raise RuntimeError(msg)

    monkeypatch.setattr(activation, "_extensions_loaded", True)
    monkeypatch.setattr(activation, "_snapshot_execution_account_resolver", broken)

    response = await _snapshot(client, logged_in_headers, project_id)

    assert _refused(response)
    assert "binding table unavailable" not in response.text


@pytest.mark.asyncio
async def test_snapshot_refuses_a_name_the_two_accounts_hold_with_different_kinds(
    client: AsyncClient, logged_in_headers, monkeypatch
) -> None:
    """With typed variables on, one name cannot be declared both secret and plain."""
    monkeypatch.setattr(get_settings_service().settings, "deployment_typed_variables_enabled", True)
    execution_headers = await _second_user_headers(client, username="execution-account-other-kind")
    await _add_variable(client, logged_in_headers, FIELD_NAME, kind=GENERIC_TYPE)
    await _add_variable(client, execution_headers, FIELD_NAME, kind=CREDENTIAL_TYPE)
    project_id = await _create_project(client, logged_in_headers, name="run-as-kind-conflict-project")
    flow = await client.post(
        "api/v1/flows/", json=_bound_field_payload(project_id, reference=FIELD_NAME), headers=logged_in_headers
    )
    assert flow.status_code == status.HTTP_201_CREATED, flow.text

    # The owner's plain variable alone is captured, so the refusal below is the conflict and nothing else.
    _run_as(monkeypatch, None)
    assert (await _snapshot(client, logged_in_headers, project_id)).status_code == status.HTTP_200_OK

    _run_as(monkeypatch, await _user_id(client, execution_headers))
    assert _refused(await _snapshot(client, logged_in_headers, project_id))


@pytest.mark.asyncio
async def test_registering_none_restores_the_owner_only_default(monkeypatch) -> None:
    monkeypatch.setattr(activation, "_extensions_loaded", True)
    monkeypatch.setattr(activation, "_snapshot_execution_account_resolver", None)

    async def resolver(**_context):
        return None

    activation.register_snapshot_execution_account_resolver(resolver)
    assert activation._snapshot_execution_account_resolver is resolver
    activation.register_snapshot_execution_account_resolver(None)
    assert activation._snapshot_execution_account_resolver is None
    assert await activation.snapshot_execution_account(session=None, project_id=None, project_user_id=None) is None


async def test_an_extension_that_loads_after_a_reset_registers_its_resolver_again(monkeypatch) -> None:
    account_id = uuid4()

    async def resolver(**_context) -> UUID | None:
        return account_id

    class _Extension:
        def load(self):
            return lambda: activation.register_snapshot_execution_account_resolver(resolver)

    monkeypatch.setattr(activation, "_extensions_loaded", False)
    monkeypatch.setattr(activation, "_snapshot_execution_account_resolver", None)
    monkeypatch.setattr(activation, "entry_points", lambda **_kwargs: [_Extension()])

    activation.register_snapshot_execution_account_resolver(None)

    assert (
        await activation.snapshot_execution_account(session=None, project_id=None, project_user_id=None) == account_id
    )
