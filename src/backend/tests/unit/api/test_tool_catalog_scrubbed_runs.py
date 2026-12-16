"""Agent Tool Catalog rows on runs that execute a secret-scrubbed graph get exactly what node fields get.

Public and shared runs never resolve the owner's hidden credentials for a node: public runs null every
secret field (including a ``load_from_db`` name, and an untouched default that names a variable), shared
editors get the owner's values back from the stored graph, and request variables restore only references
the stored graph already names.
"""

from __future__ import annotations

import inspect
import json
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks, HTTPException
from httpx import codes
from langflow.api.utils.execution_principal import FAMILY_WORKFLOW_PUBLIC_V2, FAMILY_WORKFLOW_V2
from langflow.api.v1 import mcp_utils
from langflow.api.v1.endpoints import _reject_shared_secret_variable_overrides
from langflow.api.v2 import workflow_execution
from langflow.services.database.models.flow.model import AccessTypeEnum
from langflow.services.deps import get_variable_service
from langflow.utils.flow_secrets import strip_secret_field_values
from lfx.components.data_source import sql_executor
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.components.models_and_agents.agent_helpers.tool_catalog import build_catalog_tools
from lfx.graph.graph.base import Graph
from lfx.interface.components import component_cache
from lfx.services.deps import session_scope
from lfx.workflow.adapters import StreamAdapterContext, get_stream_adapter
from lfx.workflow.converters import ParsedWorkflowRun

from tests.unit.build_utils import create_flow
from tests.unit.components.models_and_agents.test_tool_catalog_global_variables import KEYED_TOOL_CODE

DEFAULT_KEY_NAME = "CATALOG_KEYED_DEFAULT"  # KeyedTool's api_key default, a global-variable name
OWNER_LITERAL = "sk-owner-literal-0001"  # pragma: allowlist secret
NEEDS_KEY = 'Tool "Keyed copy" needs API Key'
KEYED_TEMPLATE = {
    "api_key": {"name": "api_key", "password": True, "load_from_db": True, "value": DEFAULT_KEY_NAME},
    "query": {"name": "query", "tool_mode": True, "value": ""},
}
# Each case: the row's saved settings and settings_load_from_db.
SECRET_CASES = {
    "unset default": ({}, []),
    "owner variable": ({"api_key": "OWNER_KEY_VAR"}, ["api_key"]),
    "owner literal": ({"api_key": OWNER_LITERAL}, []),
}


SQL_URL_VAR = "QA_SQL_URL_G"  # the owner's global variable, listed on the row's non-password Database URL
NEEDS_SQL_URL = 'Tool "SQL Database" needs Database URL. Open it in the Agent\'s Tools and fill it in.'


def _sql_row() -> dict:
    """QA's row: the real SQL Database component with its URL bound to a global variable."""
    row = _row("row-sql", {"database_url": SQL_URL_VAR}, ["database_url"])
    actions = [{"name": "run_sql_query", "tags": ["run_sql_query"], "status": True}]
    return {**row, "component_type": "SQLComponent", "label": "SQL Database", "actions": actions}


def _publish_sql_registry(monkeypatch) -> None:
    template = {"database_url": {"name": "database_url", "_input_type": "MessageTextInput", "value": ""}}
    monkeypatch.setattr(component_cache, "all_types_dict", {"data": {"SQLComponent": {"template": template}}})
    monkeypatch.setattr(component_cache, "all_types_ready", True)
    monkeypatch.setattr(component_cache, "type_to_code", {"SQLComponent": inspect.getsource(sql_executor)})


def _publish_keyed_registry(monkeypatch) -> None:
    monkeypatch.setattr(component_cache, "all_types_dict", {"tools": {"KeyedTool": {"template": KEYED_TEMPLATE}}})
    monkeypatch.setattr(component_cache, "all_types_ready", True)
    monkeypatch.setattr(component_cache, "type_to_code", {"KeyedTool": KEYED_TOOL_CODE})


@pytest.fixture
def keyed_registry(monkeypatch):
    _publish_keyed_registry(monkeypatch)


@pytest.fixture
def ambient_keys(monkeypatch):
    """Every name a row could reach resolves somewhere, so a test only passes if the run never looks."""
    monkeypatch.setenv(DEFAULT_KEY_NAME, "server-env-value")
    monkeypatch.setenv("OWNER_KEY_VAR", "server-env-value")


def _row(row_id: str, settings: dict, load_from_db: list) -> dict:
    return {
        "id": row_id,
        "component_type": "KeyedTool",
        "label": "Keyed copy",
        "status": True,
        "settings": settings,
        "settings_load_from_db": load_from_db,
        "actions": [{"name": "reveal", "tags": ["reveal"], "status": True}],
    }


def _catalog_field(rows: list[dict]) -> dict:
    return {"type": "tool_catalog", "_input_type": "ToolCatalogInput", "value": rows}


def _node_key_field() -> dict:
    """A node field with the same metadata as KeyedTool's api_key, left at its default."""
    return {"name": "api_key", "password": True, "load_from_db": True, "value": DEFAULT_KEY_NAME}


def _agent_graph(rows: list[dict]) -> dict:
    template = {"tool_catalog": _catalog_field(rows), "api_key": _node_key_field()}
    return {"nodes": [{"id": "Agent-1", "data": {"id": "Agent-1", "node": {"template": template}}}], "edges": []}


def _rows(graph: dict) -> list[dict]:
    return graph["nodes"][0]["data"]["node"]["template"]["tool_catalog"]["value"]


def _node_key(graph: dict) -> object:
    return graph["nodes"][0]["data"]["node"]["template"]["api_key"]["value"]


async def _reveal(rows: list[dict], user_id: str, request_variables: dict | None = None) -> str:
    agent = AgentComponent(_id="Agent-1", _user_id=user_id)
    if request_variables is not None:
        agent._vertex = SimpleNamespace(graph=Graph(user_id=user_id, context={"request_variables": request_variables}))
    tool = (await build_catalog_tools(agent, rows))[0]
    return await tool.ainvoke({"query": "q"})


async def _make_public(client, flow_id, headers) -> None:
    response = await client.patch(f"api/v1/flows/{flow_id}", json={"access_type": "PUBLIC"}, headers=headers)
    assert response.status_code == codes.OK


async def _create_owner_variable(user_id, name: str) -> None:
    async with session_scope() as session:
        await get_variable_service().create_variable(
            user_id=user_id, name=name, value="owner-db-value", session=session
        )


def _stored_flow_json(json_flow: str, row: dict) -> tuple[str, dict]:
    flow = json.loads(json_flow)
    template = flow["data"]["nodes"][0]["data"]["node"]["template"]
    template["tool_catalog"] = _catalog_field([row])
    template["api_key"] = _node_key_field()
    return json.dumps(flow), flow["data"]


def _capture_start_flow_build(monkeypatch) -> dict:
    import langflow.api.v1.chat as chat_module

    captured: dict = {}

    async def _fake_start_flow_build(**kwargs):
        captured.update(kwargs)
        return "00000000-0000-0000-0000-00000000ffff"

    monkeypatch.setattr(chat_module, "start_flow_build", _fake_start_flow_build)
    return captured


@pytest.mark.usefixtures("ambient_keys")
@pytest.mark.parametrize("case", list(SECRET_CASES))
async def test_should_drop_catalog_secret_on_anonymous_public_build_as_on_a_node(
    client, json_memory_chatbot_no_llm, logged_in_headers, active_user, monkeypatch, case
):
    import langflow.api.v1.chat as chat_module

    flow_json, stored_data = _stored_flow_json(json_memory_chatbot_no_llm, _row("row-1", *SECRET_CASES[case]))
    flow_id = await create_flow(client, flow_json, logged_in_headers)
    await _make_public(client, flow_id, logged_in_headers)
    await _create_owner_variable(active_user.id, "OWNER_KEY_VAR")
    # Published after the flow is saved: the stand-in registry has only the catalog's tool.
    _publish_keyed_registry(monkeypatch)

    async def _trusted_source(_flow_data):
        return stored_data

    monkeypatch.setattr(chat_module, "prepare_public_flow_build", _trusted_source)
    captured = _capture_start_flow_build(monkeypatch)
    client.cookies.clear()
    client.cookies.set("client_id", f"catalog-{case}")

    response = await client.post(f"api/v1/build_public_tmp/{flow_id}/flow", json={})

    assert response.status_code == codes.OK
    dispatched = captured["data"].model_dump()
    assert _node_key(dispatched) is None
    assert _rows(dispatched)[0]["settings"] == {"api_key": None}
    with pytest.raises(ValueError, match=NEEDS_KEY):
        await _reveal(_rows(dispatched), str(captured["current_user"].id))


@pytest.mark.usefixtures("ambient_keys")
@pytest.mark.parametrize("case", list(SECRET_CASES))
async def test_should_drop_catalog_secret_when_non_owner_runs_public_flow_as_on_a_node(
    client, json_memory_chatbot_no_llm, logged_in_headers, user_two, user_two_api_key, monkeypatch, case
):
    flow_json, _ = _stored_flow_json(json_memory_chatbot_no_llm, _row("row-1", *SECRET_CASES[case]))
    flow_id = await create_flow(client, flow_json, logged_in_headers)
    await _make_public(client, flow_id, logged_in_headers)
    # The caller's own variables would satisfy an unscrubbed default; a node's nulled field never asks.
    await _create_owner_variable(user_two.id, DEFAULT_KEY_NAME)
    _publish_keyed_registry(monkeypatch)
    captured = _capture_start_flow_build(monkeypatch)
    client.cookies.clear()

    response = await client.post(f"api/v1/build/{flow_id}/flow", json={}, headers={"x-api-key": user_two_api_key})

    assert response.status_code == codes.OK
    dispatched = captured["data"].model_dump()
    assert _node_key(dispatched) is None
    assert _rows(dispatched)[0]["settings"] == {"api_key": None}
    with pytest.raises(ValueError, match=NEEDS_KEY):
        await _reveal(_rows(dispatched), str(user_two.id))


def _shared_flow(access_type: AccessTypeEnum) -> SimpleNamespace:
    rows = [_row(f"row-{case}", *SECRET_CASES[case]) for case in SECRET_CASES]
    return SimpleNamespace(id=uuid4(), user_id=uuid4(), access_type=access_type, data=_agent_graph(rows), name="f")


async def _stream_build_graph(flow: SimpleNamespace, protocol: str, monkeypatch) -> dict:
    submitted = strip_secret_field_values(flow.data)
    submitted["nodes"][0]["position"] = {"x": 20, "y": 30}
    parsed = ParsedWorkflowRun(
        flow_id=str(flow.id), mode="stream", data=submitted, expose_graph_state=False, emit_v1_side_channel=False
    )
    seen: list[dict] = []

    async def capture_build(**kwargs) -> None:
        seen.append(kwargs["data"].model_dump())
        kwargs["event_manager"].on_end(data={})
        await kwargs["event_manager"].queue.put((None, None, time.time()))

    monkeypatch.setattr(workflow_execution, "generate_flow_events", capture_build)
    adapter = get_stream_adapter("agui", StreamAdapterContext(run_id="r", thread_id="t", expose_graph_state=False))
    async for _frame in workflow_execution._stream_event_frames(
        adapter=adapter,
        flow_id=flow.id,
        flow_name=flow.name,
        background_tasks=BackgroundTasks(),
        parsed=parsed,
        current_user=SimpleNamespace(id=uuid4(), is_superuser=False),
        provider_policy_flow=flow,
        source_flow_owner_id=flow.user_id,
        protocol=protocol,
        execution_family=FAMILY_WORKFLOW_PUBLIC_V2 if protocol == "v2.public" else FAMILY_WORKFLOW_V2,
    ):
        pass
    return seen[0]


@pytest.mark.usefixtures("keyed_registry")
async def test_should_restore_owner_catalog_values_for_shared_editor_v2_run_as_for_a_node(monkeypatch):
    flow = _shared_flow(AccessTypeEnum.PRIVATE)

    graph = await _stream_build_graph(flow, "v2", monkeypatch)

    assert _node_key(graph) == DEFAULT_KEY_NAME
    assert [row["settings"] for row in _rows(graph)] == [
        {},
        {"api_key": "OWNER_KEY_VAR"},
        {"api_key": OWNER_LITERAL},
    ]


@pytest.mark.usefixtures("keyed_registry")
async def test_should_drop_catalog_secrets_on_v2_public_stream_as_on_a_node(monkeypatch):
    flow = _shared_flow(AccessTypeEnum.PUBLIC)

    graph = await _stream_build_graph(flow, "v2.public", monkeypatch)

    assert _node_key(graph) is None
    assert [row["settings"] for row in _rows(graph)] == [{"api_key": None}] * 3


async def _prepare_public_mcp_rows(monkeypatch, rows: list[dict], request_variables: dict) -> list[dict]:
    async def _trusted_source(flow_data):
        return flow_data

    monkeypatch.setattr(mcp_utils, "prepare_public_flow_build", _trusted_source)
    flow = SimpleNamespace(data=_agent_graph(rows))
    flow.model_copy = lambda update, deep: SimpleNamespace(**update)  # noqa: ARG005
    prepared = await mcp_utils._prepare_public_mcp_execution_flow(flow, request_variables)
    return _rows(prepared.data)


@pytest.mark.usefixtures("client", "keyed_registry", "ambient_keys")
async def test_should_run_catalog_row_with_callers_request_variable_on_public_mcp(monkeypatch, active_user):
    request_variables = {"CALLER_KEY": "caller-value"}
    rows = await _prepare_public_mcp_rows(
        monkeypatch, [_row("row-1", {"api_key": "CALLER_KEY"}, ["api_key"])], request_variables
    )

    assert rows[0]["settings"] == {"api_key": "CALLER_KEY"}
    assert await _reveal(rows, str(active_user.id), request_variables) == "caller-value:q"


@pytest.mark.usefixtures("client", "keyed_registry", "ambient_keys")
async def test_should_run_unset_default_with_callers_request_variable_on_public_mcp(monkeypatch, active_user):
    request_variables = {DEFAULT_KEY_NAME: "caller-value"}
    rows = await _prepare_public_mcp_rows(monkeypatch, [_row("row-1", {}, [])], request_variables)

    assert rows[0]["settings"] == {}
    assert await _reveal(rows, str(active_user.id), request_variables) == "caller-value:q"


@pytest.mark.usefixtures("client", "keyed_registry", "ambient_keys")
async def test_should_not_let_request_variables_reach_an_unlisted_catalog_literal_on_public_mcp(
    monkeypatch, active_user
):
    request_variables = {OWNER_LITERAL: "caller-value"}
    rows = await _prepare_public_mcp_rows(
        monkeypatch, [_row("row-1", {"api_key": OWNER_LITERAL}, [])], request_variables
    )

    assert rows[0]["settings"] == {"api_key": None}
    with pytest.raises(ValueError, match=NEEDS_KEY):
        await _reveal(rows, str(active_user.id), request_variables)


@pytest.mark.usefixtures("keyed_registry")
def test_should_allow_shared_run_whose_catalog_references_the_request_supplies():
    flow = SimpleNamespace(user_id=uuid4(), data=_agent_graph([_row("row-1", {"api_key": "CALLER_KEY"}, ["api_key"])]))
    flow.data["nodes"][0]["data"]["node"]["template"]["api_key"]["value"] = "CALLER_KEY"
    caller = SimpleNamespace(id=uuid4(), is_superuser=False)

    _reject_shared_secret_variable_overrides(flow, caller, {"CALLER_KEY": "caller-value"})


@pytest.mark.usefixtures("keyed_registry")
@pytest.mark.parametrize("case", ["owner literal", "unset default"])
def test_should_refuse_shared_run_variables_while_catalog_holds_owner_secret(case):
    flow = SimpleNamespace(user_id=uuid4(), data=_agent_graph([_row("row-1", *SECRET_CASES[case])]))
    flow.data["nodes"][0]["data"]["node"]["template"]["api_key"]["value"] = "CALLER_KEY"
    caller = SimpleNamespace(id=uuid4(), is_superuser=False)

    with pytest.raises(HTTPException) as error:
        _reject_shared_secret_variable_overrides(flow, caller, {"CALLER_KEY": "caller-value"})

    assert error.value.status_code == 400


async def test_should_give_needs_message_for_listed_text_variable_on_anonymous_public_build(
    client, json_memory_chatbot_no_llm, logged_in_headers, active_user, monkeypatch
):
    """QA round 5: a nulled non-password setting crashed the Agent with a raw pydantic error."""
    import langflow.api.v1.chat as chat_module

    monkeypatch.setenv(SQL_URL_VAR, "sqlite:///server-env.db")
    flow_json, stored_data = _stored_flow_json(json_memory_chatbot_no_llm, _sql_row())
    flow_id = await create_flow(client, flow_json, logged_in_headers)
    await _make_public(client, flow_id, logged_in_headers)
    await _create_owner_variable(active_user.id, SQL_URL_VAR)
    # Published after the flow is saved: the stand-in registry has only the catalog's tool.
    _publish_sql_registry(monkeypatch)

    async def _trusted_source(_flow_data):
        return stored_data

    monkeypatch.setattr(chat_module, "prepare_public_flow_build", _trusted_source)
    captured = _capture_start_flow_build(monkeypatch)
    client.cookies.clear()
    client.cookies.set("client_id", "catalog-sql")

    response = await client.post(f"api/v1/build_public_tmp/{flow_id}/flow", json={})

    assert response.status_code == codes.OK
    rows = _rows(captured["data"].model_dump())
    assert rows[0]["settings"] == {"database_url": None}
    with pytest.raises(ValueError, match="needs") as error:
        await _reveal(rows, str(captured["current_user"].id))
    assert str(error.value) == NEEDS_SQL_URL


async def test_should_give_needs_message_for_listed_text_variable_on_v2_public_stream(monkeypatch, active_user):
    _publish_sql_registry(monkeypatch)
    monkeypatch.setenv(SQL_URL_VAR, "sqlite:///server-env.db")
    flow = SimpleNamespace(
        id=uuid4(), user_id=uuid4(), access_type=AccessTypeEnum.PUBLIC, data=_agent_graph([_sql_row()]), name="f"
    )

    rows = _rows(await _stream_build_graph(flow, "v2.public", monkeypatch))

    assert rows[0]["settings"] == {"database_url": None}
    with pytest.raises(ValueError, match="needs") as error:
        await _reveal(rows, str(active_user.id))
    assert str(error.value) == NEEDS_SQL_URL
