"""A run that leaves a terminal component unbuilt must not report it as completed.

A branch an If-Else or a ``stop()`` skipped is on record for the run, so only a component the run
was meant to build and never did is reported.
"""

from __future__ import annotations

import json

import pytest
from lfx.components.flow_controls.conditional_router import ConditionalRouterComponent
from lfx.components.flow_controls.data_conditional_router import DataConditionalRouterComponent
from lfx.components.input_output import TextOutputComponent
from lfx.components.input_output.text import TextInputComponent
from lfx.custom.custom_component.component import Component
from lfx.graph.graph.base import Graph
from lfx.graph.graph.unbuilt_terminals import never_built_terminal_ids
from lfx.io import HandleInput, Output
from lfx.schema.data import Data
from lfx.schema.message import Message


class OneData(Component):
    display_name = "OneData"
    name = "OneData"
    inputs = []
    outputs = [Output(display_name="Item", name="item", method="item")]

    def item(self) -> Data:
        return Data(data={"k": "match"})


class DataSink(Component):
    display_name = "DataSink"
    name = "DataSink"
    inputs = [HandleInput(name="value", display_name="Value", input_types=["Data"])]
    outputs = [Output(display_name="Out", name="out", method="take")]

    def take(self) -> Message:
        return Message(text=str(self.value))


def _flow(*graphs: Graph) -> Graph:
    """Merge one Python-API graph per branch into the JSON flow the server loads."""
    nodes, edges = {}, {}
    for graph in graphs:
        data = graph.dump()["data"]
        nodes.update({node["id"]: node for node in data["nodes"]})
        for edge in data["edges"]:
            edges[(edge["source"], edge["target"], json.dumps(edge["data"]["targetHandle"], sort_keys=True))] = edge
    return Graph.from_payload({"nodes": list(nodes.values()), "edges": list(edges.values())})


def _if_else(text: str) -> Graph:
    text_input = TextInputComponent(_id="text_in", input_value=text)
    router = ConditionalRouterComponent(_id="if_else").set(
        input_text=text_input.text_response, match_text="yes", operator="equals", true_case_message="T"
    )
    yes = TextOutputComponent(_id="yes_out")
    yes.set(input_value=router.true_response)
    no = TextOutputComponent(_id="no_out")
    no.set(input_value=router.false_response)
    return _flow(Graph(text_input, yes), Graph(text_input, no))


def _data_router() -> Graph:
    source = OneData(_id="one_data")
    router = DataConditionalRouterComponent(_id="data_router").set(
        data_input=source.item, key_name="k", operator="equals", compare_value="match"
    )
    taken = DataSink(_id="true_out")
    taken.set(value=router.process_data)
    skipped = DataSink(_id="false_out")
    skipped.set(value=router.process_data)
    skipped_graph = Graph(source, skipped)
    data = skipped_graph.dump()["data"]
    for edge in data["edges"]:
        if edge["target"] == "false_out":
            edge["data"]["sourceHandle"]["name"] = "false_output"
    skipped_graph.raw_graph_data = data
    return _flow(Graph(source, taken), skipped_graph)


async def _run(graph: Graph) -> Graph:
    await graph.arun(inputs=[{}], outputs=[], session_id="s")
    return graph


@pytest.mark.parametrize("text", ["yes", "no"])
async def test_a_branch_the_if_else_skipped_is_not_reported(text):
    graph = await _run(_if_else(text))

    assert never_built_terminal_ids(graph) == []


async def test_a_branch_a_stop_call_skipped_is_not_reported():
    graph = await _run(_data_router())

    assert never_built_terminal_ids(graph) == []


async def test_a_terminal_the_run_never_built_is_reported():
    graph = await _run(_if_else("yes"))
    # What an engine scheduling fault leaves behind: still active, in this run, never built.
    graph.get_vertex("yes_out").built = False

    assert never_built_terminal_ids(graph) == ["yes_out"]


async def test_a_sync_run_that_leaves_a_terminal_unbuilt_fails(monkeypatch):
    graph = _if_else("yes")
    # Stands in for a scheduling fault, which a real flow no longer reaches once cycles are checked.
    monkeypatch.setattr("lfx.graph.graph.base.never_built_terminal_ids", lambda _graph: ["yes_out"])

    with pytest.raises(ValueError, match="without building these components: Text Output \\(yes_out\\)"):
        await _run(graph)
