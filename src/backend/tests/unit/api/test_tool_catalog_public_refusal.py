"""An Agent Tool Catalog row is refused on every anonymous path exactly where the same component as a node is.

A row builds a registry component in tool mode without a canvas node, so the public-flow validator checks each
row as the node it builds: code execution, flow invocation, MCP stdio, and model-chosen API Request destinations
are refused, aliases resolve to the code that would run, and a type this server doesn't have fails closed.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from httpx import codes
from langflow.api.v1 import a2a as a2a_module
from langflow.api.v1 import mcp_utils
from lfx.utils.flow_validation import PublicFlowValidationError

from tests.unit.build_utils import create_flow

REFUSED = "This flow cannot be executed."
STDIO_SERVER = {"name": "local", "config": {"command": "python", "args": ["-m", "some_module"]}}
# Each case: the row's component_type and settings.
BLOCKED_ROWS = {
    "code execution": ("PythonREPLComponent", {}),
    "flow invocation": ("RunFlow", {"flow_name_selected": "private flow"}),
    "flow invocation by display alias": ("Run Flow", {}),
    "MCP stdio server": ("MCPTools", {"mcp_server": STDIO_SERVER}),
    "API Request destination chosen by the model": ("APIRequest", {"url_input": "https://example.com"}),
    "type this server doesn't have": ("NoSuchComponent", {}),
}
SAFE_ROWS = {"URL": "URLComponent", "Calculator": "CalculatorComponent"}


def _row(component_type: str, settings: dict) -> dict:
    return {
        "id": "row-1",
        "component_type": component_type,
        "display_name": component_type,
        "label": component_type,
        "status": True,
        "settings": settings,
        "settings_load_from_db": [],
        "actions": [],
    }


def _agent_node(row: dict) -> dict:
    template = {"tool_catalog": {"type": "tool_catalog", "_input_type": "ToolCatalogInput", "value": [row]}}
    return {
        "id": "Agent-cat1",
        "type": "genericNode",
        "position": {"x": 0, "y": 0},
        "data": {"id": "Agent-cat1", "type": "Agent", "node": {"display_name": "Agent", "template": template}},
    }


def _flow_json(json_flow: str, row: dict) -> str:
    flow = json.loads(json_flow)
    flow["data"]["nodes"].append(_agent_node(row))
    return json.dumps(flow)


async def _public_flow(client, json_flow: str, headers: dict, row: dict):
    flow_id = await create_flow(client, _flow_json(json_flow, row), headers)
    response = await client.patch(f"api/v1/flows/{flow_id}", json={"access_type": "PUBLIC"}, headers=headers)
    assert response.status_code == codes.OK
    return flow_id


def _capture_start_flow_build(monkeypatch) -> dict:
    import langflow.api.v1.chat as chat_module

    captured: dict = {}

    async def _fake_start_flow_build(**kwargs):
        captured.update(kwargs)
        return "00000000-0000-0000-0000-00000000ffff"

    monkeypatch.setattr(chat_module, "start_flow_build", _fake_start_flow_build)
    return captured


def _dispatched_rows(captured: dict) -> list[dict]:
    nodes = captured["data"].model_dump()["nodes"]
    agent = next(node for node in nodes if node["id"] == "Agent-cat1")
    return agent["data"]["node"]["template"]["tool_catalog"]["value"]


@pytest.mark.security
@pytest.mark.parametrize("case", list(BLOCKED_ROWS))
async def test_should_refuse_anonymous_v1_build_when_agent_tool_catalog_row_is_blocked(
    client, json_memory_chatbot_no_llm, logged_in_headers, monkeypatch, case
):
    flow_id = await _public_flow(client, json_memory_chatbot_no_llm, logged_in_headers, _row(*BLOCKED_ROWS[case]))
    captured = _capture_start_flow_build(monkeypatch)
    client.cookies.clear()
    client.cookies.set("client_id", "catalog-refusal-client")

    response = await client.post(f"api/v1/build_public_tmp/{flow_id}/flow", json={})

    assert response.status_code == codes.BAD_REQUEST
    assert response.json()["detail"] == REFUSED
    assert not captured


@pytest.mark.parametrize("label", list(SAFE_ROWS))
async def test_should_run_anonymous_v1_build_when_agent_tool_catalog_row_is_safe(
    client, json_memory_chatbot_no_llm, logged_in_headers, monkeypatch, label
):
    row = _row(SAFE_ROWS[label], {})
    flow_id = await _public_flow(client, json_memory_chatbot_no_llm, logged_in_headers, row)
    captured = _capture_start_flow_build(monkeypatch)
    client.cookies.clear()
    client.cookies.set("client_id", "catalog-safe-client")

    response = await client.post(f"api/v1/build_public_tmp/{flow_id}/flow", json={})

    assert response.status_code == codes.OK
    assert [r["component_type"] for r in _dispatched_rows(captured)] == [SAFE_ROWS[label]]


async def _authenticated_build(client, json_flow: str, headers: dict, row: dict, monkeypatch):
    flow_id = await create_flow(client, _flow_json(json_flow, row), headers)
    captured = _capture_start_flow_build(monkeypatch)
    response = await client.post(f"api/v1/build/{flow_id}/flow", json={}, headers=headers)
    return response, captured


@pytest.mark.parametrize("case", [case for case in BLOCKED_ROWS if case != "code execution"])
async def test_should_not_apply_public_rules_to_authenticated_build_with_agent_tool_catalog_row(
    client, json_memory_chatbot_no_llm, logged_in_headers, monkeypatch, case
):
    row = _row(*BLOCKED_ROWS[case])

    response, captured = await _authenticated_build(
        client, json_memory_chatbot_no_llm, logged_in_headers, row, monkeypatch
    )

    assert response.status_code == codes.OK, response.text
    assert [r["component_type"] for r in _dispatched_rows(captured)] == [row["component_type"]]


async def test_should_run_authenticated_admin_build_when_agent_tool_catalog_row_executes_code(
    client, json_memory_chatbot_no_llm, logged_in_headers_super_user, monkeypatch
):
    row = _row("PythonREPLComponent", {})

    response, captured = await _authenticated_build(
        client, json_memory_chatbot_no_llm, logged_in_headers_super_user, row, monkeypatch
    )

    assert response.status_code == codes.OK, response.text
    assert captured["flow_id"]  # an admin build is queued from the stored flow


@pytest.mark.security
@pytest.mark.parametrize("component_type", ["PythonREPLComponent", "CSV Agent"])
async def test_should_refuse_non_admin_build_when_agent_tool_catalog_row_executes_code(
    client, json_memory_chatbot_no_llm, logged_in_headers, monkeypatch, component_type
):
    """custom_component_admin_only (the default) keeps interpreters from regular users, as for a node."""
    row = _row(component_type, {})

    response, captured = await _authenticated_build(
        client, json_memory_chatbot_no_llm, logged_in_headers, row, monkeypatch
    )

    assert response.status_code == codes.BAD_REQUEST
    assert "code-execution components are not allowed" in response.json()["detail"]
    assert not captured


@pytest.mark.security
async def test_should_refuse_anonymous_v2_public_run_when_agent_tool_catalog_row_executes_code(
    client, json_memory_chatbot_no_llm, logged_in_headers
):
    row = _row("PythonREPLComponent", {})
    flow_id = await _public_flow(client, json_memory_chatbot_no_llm, logged_in_headers, row)
    client.cookies.clear()
    client.cookies.set("client_id", "catalog-v2-client")

    response = await client.post("api/v2/workflows/public", json={"flow_id": str(flow_id), "input_value": "Hi"})

    assert response.status_code == codes.BAD_REQUEST
    assert response.json()["detail"] == REFUSED


def _stored_flow(json_flow: str, row: dict) -> SimpleNamespace:
    return SimpleNamespace(id=uuid4(), user_id=uuid4(), data=json.loads(_flow_json(json_flow, row))["data"])


@pytest.mark.security
async def test_should_refuse_public_a2a_run_when_agent_tool_catalog_row_executes_code(
    client,  # noqa: ARG001 - loads the component registry the validator reads
    json_memory_chatbot_no_llm,
    monkeypatch,
):
    async def _admit(**_kwargs) -> None:
        return None

    monkeypatch.setattr(a2a_module, "authorize_public_flow_access", _admit)
    flow = _stored_flow(json_memory_chatbot_no_llm, _row("PythonREPLComponent", {}))

    with pytest.raises(PublicFlowValidationError, match="code-execution components"):
        await a2a_module._prepare_a2a_execution_flow(flow)


@pytest.mark.security
async def test_should_refuse_public_mcp_call_when_agent_tool_catalog_row_executes_code(
    client,  # noqa: ARG001 - loads the component registry the validator reads
    json_memory_chatbot_no_llm,
):
    flow = _stored_flow(json_memory_chatbot_no_llm, _row("PythonREPLComponent", {}))

    with pytest.raises(PublicFlowValidationError, match="code-execution components"):
        await mcp_utils._prepare_public_mcp_execution_flow(flow)
