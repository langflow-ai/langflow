"""Assistant workspace tools: read-only calls through the requesting user's REST client."""

from __future__ import annotations

import pytest
from lfx.mcp.flow_builder_tools import (
    GetFlowTrace,
    GetKnowledgeBase,
    ListFiles,
    ListFlowVersions,
    ListModels,
    init_working_flow,
    reset_working_flow,
)
from lfx.mcp.server import client_scope

from tests.unit.mcp.fake_langflow import FakeLangflow

FLOW = "11111111-1111-4111-8111-111111111111"
TRACE = "44444444-4444-4444-8444-444444444444"


@pytest.fixture(autouse=True)
def _open_flow():
    init_working_flow({"data": {"nodes": [], "edges": []}}, flow_id=FLOW)
    yield
    reset_working_flow()


async def test_trace_reads_the_open_flows_latest_run() -> None:
    fake = FakeLangflow()
    fake.on("GET", "/monitor/traces", {"traces": [{"id": TRACE, "name": f"Echo - {FLOW}"}]})
    fake.on("GET", f"/monitor/traces/{TRACE}", {"id": TRACE, "flowId": FLOW, "status": "ok", "spans": []})
    async with client_scope(fake):
        result = await GetFlowTrace(detail="concise").get_flow_trace()

    assert result.data["trace_id"] == TRACE
    assert fake.sent("GET", "/monitor/traces")[0].params["flow_id"] == FLOW


async def test_a_flow_without_runs_returns_an_error_instead_of_raising() -> None:
    fake = FakeLangflow().on("GET", "/monitor/traces", {"traces": []})
    fake.on("GET", f"/flows/{FLOW}", {"id": FLOW, "name": "Report"})
    async with client_scope(fake):
        result = await GetFlowTrace().get_flow_trace()

    assert "no recorded runs" in result.data["error"]


async def test_an_unsaved_flow_has_no_versions_to_list() -> None:
    reset_working_flow()
    async with client_scope(FakeLangflow()):
        result = await ListFlowVersions().list_flow_versions()

    assert "Save the flow first" in result.data["error"]


async def test_tools_refuse_to_run_without_a_request_client() -> None:
    result = await ListModels(model_type="llm").list_models()

    assert "not available in this context" in result.data["error"]


async def test_list_models_passes_the_model_type() -> None:
    fake = FakeLangflow().on("GET", "/models", [])
    async with client_scope(fake):
        await ListModels(model_type="embeddings").list_models()

    assert fake.sent("GET", "/models")[0].params == {"model_type": "embeddings"}


async def test_list_files_and_knowledge_base_report_api_errors_as_data() -> None:
    fake = FakeLangflow()
    async with client_scope(fake):
        files = await ListFiles(query="report").list_files()
        knowledge = await GetKnowledgeBase(kb_name="../x").get_knowledge_base()

    assert "Not found" in files.data["error"]
    assert "A knowledge base name has" in knowledge.data["error"]
