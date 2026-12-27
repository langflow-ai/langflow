"""Public MCP calls can use request credentials without inheriting owner secrets."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from langflow.api.utils.core import extract_global_variables_from_headers
from langflow.api.v1 import endpoints, mcp_utils
from langflow.services.authorization.public_access import public_execution_user
from langflow.services.database.models.flow.model import Flow
from lfx.components.models_and_agents.mcp_component import MCPToolsComponent
from lfx.custom.custom_component.custom_component import CustomComponent


def _flow_data(template: dict) -> dict:
    return {
        "nodes": [{"id": "credential-node", "data": {"type": "APIRequest", "node": {"template": template}}}],
        "edges": [],
    }


async def _call_mcp_tool(
    monkeypatch, flow: Flow, request_variables: dict, *, caller_id: UUID | None = None
) -> tuple[list, MagicMock, SimpleNamespace]:
    """Dispatch an MCP tool call with graph building and job execution stubbed."""
    graph = SimpleNamespace(vertices=[], run_id=None, set_run_id=MagicMock())
    build_graph = MagicMock(return_value=graph)
    jobs = SimpleNamespace(
        create_job=AsyncMock(),
        execute_with_status=AsyncMock(return_value=([], "public-session")),
    )

    monkeypatch.setattr(mcp_utils, "get_flow_snake_case", AsyncMock(return_value=flow))
    session = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(is_active=True)))
    monkeypatch.setattr(mcp_utils, "with_db_session", lambda operation: operation(session))
    monkeypatch.setattr(mcp_utils, "prepare_public_flow_build", AsyncMock(return_value=None))
    monkeypatch.setattr(mcp_utils.get_mcp_config(), "enable_progress_notifications", False)
    monkeypatch.setattr(endpoints, "prepare_flow_build_for_user", AsyncMock(return_value=None))
    monkeypatch.setattr(endpoints, "try_warm_run_graph", AsyncMock(return_value=None))
    monkeypatch.setattr(endpoints, "apply_global_variable_defaults", AsyncMock(side_effect=lambda data, _user: data))
    monkeypatch.setattr(endpoints.Graph, "from_payload", build_graph)
    monkeypatch.setattr(endpoints, "get_job_service", lambda: jobs)

    user_token = mcp_utils.current_user_ctx.set(SimpleNamespace(id=caller_id or flow.user_id, is_superuser=False))
    caller_token = mcp_utils.authenticated_caller_ctx.set(caller_id)
    variables_token = mcp_utils.current_request_variables_ctx.set(request_variables)
    headers_token = mcp_utils.current_request_headers_ctx.set(None)
    try:
        result = await mcp_utils.handle_call_tool(
            "public_tool", {"input_value": "hello"}, SimpleNamespace(), project_id=flow.folder_id
        )
    finally:
        mcp_utils.current_request_headers_ctx.reset(headers_token)
        mcp_utils.current_request_variables_ctx.reset(variables_token)
        mcp_utils.authenticated_caller_ctx.reset(caller_token)
        mcp_utils.current_user_ctx.reset(user_token)
    return result, build_graph, jobs


@pytest.mark.parametrize("location", ["field", "table-dict", "table-list"])
@pytest.mark.parametrize(
    ("variable_name", "header_name"),
    [
        ("CALLER_TOKEN", "X-Langflow-Global-Var-CALLER_TOKEN"),
        ("x-api-key", "x-api-key"),
        ("authorization", "Authorization"),
    ],
)
async def test_public_mcp_executes_with_caller_supplied_credentials(
    monkeypatch, location: str, variable_name: str, header_name: str
) -> None:
    credential_field = {"name": "api_key", "password": True, "load_from_db": True, "value": variable_name}
    if location == "field":
        template = {"api_key": credential_field}
    else:
        row_metadata = {"value": True} if location == "table-dict" else ["value"]
        template = {
            "headers": {
                "name": "headers",
                "type": "table",
                "table_schema": [{"name": "value", "type": "str", "load_from_db": True}],
                "value": [{"key": "Authorization", "value": variable_name, "__load_from_db_fields": row_metadata}],
            }
        }
    template["owner_secret"] = {"name": "owner_secret", "password": True, "value": "owner-only-value"}
    flow = Flow(id=uuid4(), name="Public tool", user_id=uuid4(), folder_id=uuid4(), data=_flow_data(template))
    stored_data = deepcopy(flow.data)
    request_variables = extract_global_variables_from_headers(
        {header_name: "caller-only-value"}, include_auth_headers=True
    )
    result, build_graph, jobs = await _call_mcp_tool(monkeypatch, flow, request_variables)

    assert result == []
    jobs.execute_with_status.assert_awaited_once()
    built_data = build_graph.call_args.args[0]
    built_template = built_data["nodes"][0]["data"]["node"]["template"]
    assert built_template["owner_secret"]["value"] is None
    reference = (
        built_template["api_key"]["value"] if location == "field" else built_template["headers"]["value"][0]["value"]
    )
    assert reference == variable_name
    assert build_graph.call_args.kwargs["user_id"] == str(public_execution_user().id)
    context = build_graph.call_args.kwargs["context"]
    component = SimpleNamespace(graph=SimpleNamespace(context=context))
    resolved = await CustomComponent.get_variable(component, reference, "api_key", session=None)
    assert resolved == request_variables[variable_name]
    assert flow.data == stored_data


@pytest.mark.parametrize("flow_shape", ["plain-binding", "caller-key-and-plain-binding"])
async def test_public_mcp_request_variables_keep_plain_bindings(monkeypatch, flow_shape: str) -> None:
    # MCP routes capture an Authorization header as a request variable, so this
    # call sends variables even when the flow never asks for a caller credential.
    with_caller_credential = flow_shape == "caller-key-and-plain-binding"
    template = {"base_url": {"name": "base_url", "load_from_db": True, "value": "OLLAMA_BASE_URL"}}
    if with_caller_credential:
        template["api_key"] = {"name": "api_key", "password": True, "load_from_db": True, "value": "CALLER_TOKEN"}
    flow = Flow(id=uuid4(), name="Public tool", user_id=uuid4(), folder_id=uuid4(), data=_flow_data(template))
    request_variables = extract_global_variables_from_headers(
        {"Authorization": "Bearer client-token", "X-Langflow-Global-Var-CALLER_TOKEN": "caller-only-value"},
        include_auth_headers=True,
    )

    result, build_graph, jobs = await _call_mcp_tool(monkeypatch, flow, request_variables)

    assert result == []
    jobs.execute_with_status.assert_awaited_once()
    built_template = build_graph.call_args.args[0]["nodes"][0]["data"]["node"]["template"]
    assert built_template["base_url"]["value"] == "OLLAMA_BASE_URL"
    if with_caller_credential:
        assert built_template["api_key"]["value"] == "CALLER_TOKEN"


@pytest.mark.parametrize(
    "field",
    [
        {"name": "api_key", "password": True, "value": "owner-only-value"},
        {"name": "api_key", "password": True, "load_from_db": True, "value": "OWNER_TOKEN"},
        {"name": "api_key", "password": True, "load_from_db": False, "value": "CALLER_TOKEN"},
        {
            "name": "headers",
            "type": "table",
            "table_schema": [{"name": "value", "type": "str", "load_from_db": True}],
            "value": [{"key": "Authorization", "value": "CALLER_TOKEN", "__load_from_db_fields": {"value": False}}],
        },
    ],
    ids=["literal", "unmatched-reference", "literal-matches-request-name", "literal-table-cell"],
)
def test_shared_flow_rejects_variables_while_owner_credentials_remain(field: dict) -> None:
    template = {
        field["name"]: field,
        "caller_credential": {
            "name": "caller_credential",
            "password": True,
            "load_from_db": True,
            "value": "CALLER_TOKEN",
        },
    }
    flow = Flow(id=uuid4(), name="Shared tool", user_id=uuid4(), data=_flow_data(template))
    stored_data = deepcopy(flow.data)

    with pytest.raises(HTTPException, match="Cannot override variables") as error:
        endpoints._reject_shared_secret_variable_overrides(
            flow, public_execution_user(), {"CALLER_TOKEN": "caller-only-value"}
        )

    assert error.value.status_code == 400
    assert flow.data == stored_data


def _mcp_tools_flow(headers: dict, *, owner_secret: bool = False) -> Flow:
    """A shared flow whose MCP Tools node reads the given headers from its saved server config."""
    template = {
        "mcp_server": {
            "name": "mcp_server",
            "type": "mcp",
            "value": {"name": "orders", "config": {"url": "http://orders.internal/mcp", "headers": headers}},
        }
    }
    if owner_secret:
        template["api_key"] = {"name": "api_key", "password": True, "load_from_db": True, "value": "OPENAI_API_KEY"}
    return Flow(id=uuid4(), name="Shared MCP tool", user_id=uuid4(), data=_flow_data(template))


@pytest.mark.parametrize("owns_flow", [False, True], ids=["shared", "owner"])
async def test_authenticated_mcp_transport_credentials_at_server_discovery(monkeypatch, active_user, owns_flow) -> None:
    flow = _mcp_tools_flow({})
    flow.folder_id = uuid4()
    if owns_flow:
        flow.user_id = active_user.id
    transport_headers = {"x-api-key": "test-api-key", "authorization": "Bearer test-token"}
    request_variables = extract_global_variables_from_headers(transport_headers, include_auth_headers=True)

    result, build_graph, jobs = await _call_mcp_tool(monkeypatch, flow, request_variables, caller_id=active_user.id)

    assert result == []
    jobs.execute_with_status.assert_awaited_once()
    server_config = {"url": "https://orders.example.invalid/mcp", "headers": {"X-Server": "orders"}}
    get_server = AsyncMock(return_value=(server_config, True))
    update_tools = AsyncMock(return_value=("Streamable_HTTP", [], {}))
    monkeypatch.setattr("langflow.api.v2.mcp.get_server_for_execution", get_server)
    monkeypatch.setattr("lfx.components.models_and_agents.mcp_component.update_tools", update_tools)
    monkeypatch.setattr("lfx.services.deps.get_variable_service", lambda: None)
    component = MCPToolsComponent(mcp_server="orders", use_cache=False)
    component.set_vertex(
        SimpleNamespace(
            graph=SimpleNamespace(user_id=str(active_user.id), context=build_graph.call_args.kwargs["context"])
        )
    )

    await component.update_tool_list()

    get_server.assert_awaited_once()
    update_tools.assert_awaited_once()
    assert update_tools.call_args.kwargs["server_config"]["headers"] == server_config["headers"]
    assert update_tools.call_args.kwargs["request_variables"] == (transport_headers if owns_flow else None)
    assert request_variables == transport_headers


@pytest.mark.parametrize("header_name", ["x-api-key", "Authorization"])
@pytest.mark.parametrize("owner_secret", [False, True], ids=["mcp-node-only", "mcp-node-and-owner-key"])
def test_shared_mcp_call_with_only_callers_own_auth_header_runs(header_name: str, *, owner_secret: bool) -> None:
    # Every MCP call captures the caller's auth header. When the flow never reads it,
    # it is the caller's login, not an override, so the shared flow must run (like /run).
    flow = _mcp_tools_flow({"x-api-key": "MCP_ORDERS_X_API_KEY_0C25CA7D"}, owner_secret=owner_secret)
    stored_data = deepcopy(flow.data)
    request_variables = extract_global_variables_from_headers({header_name: "sk-caller"}, include_auth_headers=True)

    endpoints._reject_shared_secret_variable_overrides(flow, public_execution_user(), request_variables)

    assert flow.data == stored_data


def test_shared_mcp_call_still_rejects_a_real_override_next_to_the_auth_header() -> None:
    flow = _mcp_tools_flow({"x-api-key": "MCP_ORDERS_X_API_KEY_0C25CA7D"}, owner_secret=True)
    request_variables = extract_global_variables_from_headers(
        {"x-api-key": "sk-caller", "X-Langflow-Global-Var-OPENAI_API_KEY": "caller-chosen"},  # pragma: allowlist secret
        include_auth_headers=True,
    )

    with pytest.raises(HTTPException, match="Cannot override variables") as error:
        endpoints._reject_shared_secret_variable_overrides(flow, public_execution_user(), request_variables)

    assert error.value.status_code == 400


@pytest.mark.parametrize(
    ("header_name", "headers"),
    [
        ("x-api-key", {"x-api-key": "x-api-key"}),
        ("Authorization", {"Authorization": "Bearer {{authorization}}"}),
    ],
    ids=["whole-value", "placeholder"],
)
def test_shared_mcp_call_rejects_flow_that_forwards_callers_auth_header(header_name: str, headers: dict) -> None:
    # The flow would send the caller's Langflow key to the server it connects to, so a
    # non-owner call stays refused.
    flow = _mcp_tools_flow(headers)
    request_variables = extract_global_variables_from_headers({header_name: "sk-caller"}, include_auth_headers=True)

    with pytest.raises(HTTPException, match="Cannot override variables") as error:
        endpoints._reject_shared_secret_variable_overrides(flow, public_execution_user(), request_variables)

    assert error.value.status_code == 400


def test_shared_mcp_call_with_a_header_named_x_api_key_in_a_key_value_box_runs() -> None:
    # The Headers box saves rows as {"key": name, "value": value}; the name is not a reference.
    flow = _mcp_tools_flow({})
    flow.data["nodes"][0]["data"]["node"]["template"]["headers"] = {
        "type": "dict",
        "value": [{"key": "x-api-key", "value": "MY_SERVER_KEY"}],
    }
    request_variables = extract_global_variables_from_headers({"x-api-key": "sk-caller"}, include_auth_headers=True)

    endpoints._reject_shared_secret_variable_overrides(flow, public_execution_user(), request_variables)


def test_shared_mcp_call_refuses_a_forwarding_flow_even_without_a_hidden_secret() -> None:
    # Nothing in this flow is hidden, so the scrub alone would let an authenticated non-owner run it
    # and pass the key on. (An anonymous caller of a public flow is allowed to; see #15917 tests.)
    flow = _mcp_tools_flow({})
    flow.data["nodes"][0]["data"]["node"]["template"].pop("mcp_server", None)
    flow.data["nodes"][0]["data"]["node"]["template"]["note"] = {"type": "str", "value": "{{x-api-key}}"}
    request_variables = extract_global_variables_from_headers({"x-api-key": "sk-caller"}, include_auth_headers=True)

    service_account = SimpleNamespace(id=uuid4(), is_superuser=False)
    with pytest.raises(HTTPException, match="forwards the caller's own credentials") as error:
        endpoints._reject_shared_secret_variable_overrides(flow, service_account, request_variables)

    assert error.value.status_code == 400
