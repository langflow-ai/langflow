"""Merge Flows runs inside a real graph and counts the values connected to it.

The input used to be named ``inputs``, which Component reserves for its input definitions, so the
build failed with "reserved word" as soon as anything was connected.
"""

from __future__ import annotations

import pytest
from lfx.components.files_ingestion.merge_flows import MergeFlowsComponent
from lfx.components.input_output import ChatInput, TextInputComponent
from lfx.graph import Graph


async def _merge_text(*upstream_outputs) -> str:
    merge = MergeFlowsComponent(_id="merge")
    merge.set(merge_inputs=list(upstream_outputs))
    graph = Graph(upstream_outputs[0].__self__, merge)
    [_ async for _ in graph.async_start()]
    return graph.get_vertex("merge").built_object["done"].text


@pytest.mark.asyncio
async def test_should_report_one_flow_when_one_component_is_connected():
    assert await _merge_text(ChatInput(_id="chat_in").message_response) == "Merged 1 flows"


@pytest.mark.asyncio
async def test_should_report_each_connected_flow_when_several_components_are_connected():
    text = await _merge_text(
        ChatInput(_id="chat_in").message_response,
        TextInputComponent(_id="text_in", input_value="x").text_response,
    )

    assert text == "Merged 2 flows"


def test_should_report_zero_flows_when_nothing_is_connected():
    assert MergeFlowsComponent().run().text == "Merged 0 flows"


def test_should_not_name_an_input_after_a_reserved_component_attribute():
    assert [i.name for i in MergeFlowsComponent.inputs] == ["merge_inputs"]
