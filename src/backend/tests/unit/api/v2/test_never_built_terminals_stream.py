"""The streamed run (editor, AG-UI) must not report success for a component it never built.

The sync response already fails such a run; the stream ended in RUN_FINISHED and the editor said
"Flow built successfully". A branch an If-Else skipped is not such a component and must still
finish cleanly.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from langflow.services.database.models.flow.model import Flow
from lfx.components.flow_controls.conditional_router import ConditionalRouterComponent
from lfx.components.flow_controls.data_conditional_router import DataConditionalRouterComponent
from lfx.components.input_output import TextOutputComponent
from lfx.components.input_output.text import TextInputComponent
from lfx.components.processing.message_to_data import MessageToDataComponent
from lfx.components.processing.parser import ParserComponent
from lfx.graph.graph.base import Graph
from lfx.services.deps import session_scope

if TYPE_CHECKING:
    from httpx import AsyncClient


def _merge(*graphs: Graph, rename: dict[str, str] | None = None) -> dict:
    """One JSON flow from one Python-API graph per branch; *rename* maps a target to its source output."""
    nodes, edges = {}, {}
    for graph in graphs:
        data = graph.dump()["data"]
        nodes.update({node["id"]: node for node in data["nodes"]})
        for edge in data["edges"]:
            if rename and edge["target"] in rename:
                edge["data"]["sourceHandle"]["name"] = rename[edge["target"]]
            edge_id = f"{edge['source']}-{edge['target']}-{edge['data']['targetHandle']['fieldName']}"
            edges[edge_id] = {**edge, "id": edge_id}
    return {"nodes": list(nodes.values()), "edges": list(edges.values())}


def _if_else_flow(text: str) -> dict:
    text_input = TextInputComponent(_id="TextInput-in000", input_value=text)
    router = ConditionalRouterComponent(_id="ConditionalRouter-ifel0").set(
        input_text=text_input.text_response, match_text="yes", operator="equals", true_case_message="T"
    )
    yes = TextOutputComponent(_id="TextOutput-yes00")
    yes.set(input_value=router.true_response)
    no = TextOutputComponent(_id="TextOutput-no000")
    no.set(input_value=router.false_response)
    return _merge(Graph(text_input, yes), Graph(text_input, no))


def _data_router_flow(text: str) -> dict:
    """A branch cut with ``stop()``, as Guardrails, the LLM Router and many bundles do."""
    text_input = TextInputComponent(_id="TextInput-src00", input_value=text)
    to_data = MessageToDataComponent(_id="MessageToData-m0000")
    to_data.set(message=text_input.text_response)
    router = DataConditionalRouterComponent(_id="DataConditionalRouter-dr000").set(
        data_input=to_data.convert_message_to_data, key_name="text", operator="equals", compare_value="match"
    )
    taken = ParserComponent(_id="Parser-true0", mode="Stringify")
    taken.set(input_data=router.process_data)
    skipped = ParserComponent(_id="Parser-false", mode="Stringify")
    skipped.set(input_data=router.process_data)
    return _merge(Graph(text_input, taken), Graph(text_input, skipped), rename={"Parser-false": "false_output"})


async def _stream(client: AsyncClient, created_api_key, text: str, flow=_if_else_flow) -> str:
    flow_id = uuid4()
    async with session_scope() as session:
        session.add(Flow(id=flow_id, name=f"flow-{text}", data=flow(text), user_id=created_api_key.user_id))
    response = await client.post(
        "api/v2/workflows",
        json={"flow_id": str(flow_id), "input_value": text, "mode": "stream", "stream_protocol": "agui"},
        headers={"x-api-key": created_api_key.api_key},
    )
    assert response.status_code == 200, response.text
    return response.text


def _types(body: str) -> list[str]:
    return [json.loads(line[5:]).get("type") for line in body.splitlines() if line.startswith("data:")]


@pytest.mark.parametrize("text", ["yes", "no"])
async def test_a_skipped_if_else_branch_still_finishes_the_stream(client: AsyncClient, created_api_key, text):
    body = await _stream(client, created_api_key, text)

    assert _types(body)[-1] == "RUN_FINISHED", body


@pytest.mark.parametrize("text", ["match", "other"])
async def test_a_branch_a_stop_call_skipped_still_finishes_the_stream(client: AsyncClient, created_api_key, text):
    body = await _stream(client, created_api_key, text, flow=_data_router_flow)

    assert _types(body)[-1] == "RUN_FINISHED", body


async def test_a_component_the_stream_never_built_fails_the_run(client: AsyncClient, created_api_key, monkeypatch):
    # Stands in for an engine scheduling fault: the run ends with a terminal it never built.
    monkeypatch.setattr(
        "langflow.api.build.never_built_terminal_ids", lambda _graph: ["TextOutput-no000"], raising=False
    )

    body = await _stream(client, created_api_key, "yes")

    assert _types(body)[-1] == "RUN_ERROR", body
    assert "TextOutput-no000" in body


async def test_a_run_that_fails_for_a_never_built_component_closes_its_traces_with_the_error(
    client: AsyncClient, created_api_key, monkeypatch
):
    monkeypatch.setattr(
        "langflow.api.build.never_built_terminal_ids", lambda _graph: ["TextOutput-no000"], raising=False
    )
    closed_with: list[Exception | None] = []

    async def record(_graph, _outputs=None, error=None):
        closed_with.append(error)

    monkeypatch.setattr(Graph, "end_all_traces", record)

    body = await _stream(client, created_api_key, "yes")

    assert _types(body)[-1] == "RUN_ERROR", body
    assert [str(error) for error in closed_with] == [
        "The run finished without building these components: Text Output (TextOutput-no000)."
    ]
