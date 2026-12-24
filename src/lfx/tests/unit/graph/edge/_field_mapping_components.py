"""Components and a graph builder for field mapping tests.

These live in their own module because a graph rebuilt from a payload (for
example on checkpoint resume) compiles each component from its module source.
"""

from __future__ import annotations

import json
from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.graph import Graph
from lfx.io import (
    BoolInput,
    DataFrameInput,
    DataInput,
    DropdownInput,
    FloatInput,
    IntInput,
    MessageInput,
    MessageTextInput,
    MultilineInput,
    Output,
    SecretStrInput,
    StrInput,
)
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame
from lfx.schema.message import Message

RECORDED_FIELDS = ("text", "message_text", "message", "count", "ratio", "flag", "data", "table")


class EventSource(Component):
    """Emits the JSON in its ``event`` input as JSON, as Table rows, and as a message."""

    display_name = "Event Source"
    name = "EventSource"

    inputs = [
        MultilineInput(name="event", display_name="Event"),
        SecretStrInput(name="token", display_name="Token", load_from_db=False),
    ]
    outputs = [
        Output(display_name="Event", name="event_data", method="build_event"),
        Output(display_name="Rows", name="rows", method="build_rows"),
        Output(display_name="Summary", name="summary", method="build_summary"),
    ]

    def _event(self) -> dict:
        return json.loads(self.event) if self.event else {}

    def build_event(self) -> Data:
        return Data(data=self._event())

    def build_rows(self) -> DataFrame:
        return DataFrame(self._event().get("rows", []))

    def build_summary(self) -> Message:
        return Message(text=json.dumps(self._event()))


class Recorder(Component):
    """Reports the value each input received, so a test can see what a mapping delivered."""

    display_name = "Recorder"
    name = "Recorder"

    inputs = [
        StrInput(name="text", display_name="Text"),
        MessageTextInput(name="message_text", display_name="Message Text"),
        MessageInput(name="message", display_name="Message"),
        IntInput(name="count", display_name="Count", value=7),
        FloatInput(name="ratio", display_name="Ratio"),
        BoolInput(name="flag", display_name="Flag"),
        DataInput(name="data", display_name="Data"),
        DataFrameInput(name="table", display_name="Table"),
        SecretStrInput(name="secret", display_name="Secret", load_from_db=False),
        DropdownInput(name="choice", display_name="Choice", options=["a", "b"], value="a"),
        StrInput(name="many", display_name="Many", is_list=True),
        StrInput(name="tuning", display_name="Tuning", advanced=True),
    ]
    outputs = [Output(display_name="Received", name="received", method="receive")]

    def receive(self) -> Data:
        return Data(data={name: getattr(self, name) for name in RECORDED_FIELDS})


def mapping(*path: str | int, on_missing: str = "error") -> dict[str, Any]:
    return {"version": 1, "path": list(path), "onMissing": on_missing}


def mapped_graph(
    event: dict | None,
    connections: list[tuple[str, str, dict[str, Any] | None]],
    *,
    prepare: bool = True,
) -> Graph:
    """A graph of ``source`` (EventSource) feeding ``recorder`` (Recorder).

    Each connection is ``(source output, recorder input, fieldMapping or None)``.
    """
    graph = Graph()
    graph.add_component(EventSource(_id="source", event=json.dumps(event) if event is not None else ""), "source")
    graph.add_component(Recorder(_id="recorder"), "recorder")
    for output_name, input_name, field_mapping in connections:
        connect(graph, "source", output_name, "recorder", input_name, field_mapping)
    if prepare:
        graph.prepare()
    return graph


def connect(
    graph: Graph,
    source_id: str,
    output_name: str,
    target_id: str,
    input_name: str,
    field_mapping: dict[str, Any] | None,
) -> dict[str, Any]:
    """Add an edge built the way the canvas builds it, with an optional field mapping."""
    graph.add_component_edge(source_id, (output_name, input_name), target_id)
    edge = graph._edges[-1]
    if field_mapping is not None:
        edge["data"]["fieldMapping"] = field_mapping
    return edge


def connect_loop_feedback(graph: Graph, source_id: str, output_name: str, loop_id: str) -> dict[str, Any]:
    """Feed a loop body's result back into the Loop's ``item`` output, the way the canvas stores it."""
    source = graph.get_vertex(source_id)
    component = source.custom_component
    edge: dict[str, Any] = {
        "source": source_id,
        "target": loop_id,
        "data": {
            "sourceHandle": {
                "dataType": component.name or type(component).__name__,
                "id": source_id,
                "name": output_name,
                "output_types": source.get_output(output_name).types,
            },
            "targetHandle": {"name": "item", "id": loop_id, "output_types": ["Data", "Message"], "type": "other"},
        },
    }
    graph._edges.append(edge)
    return edge


async def run(graph: Graph) -> dict[str, Any]:
    """Run the graph and return what the recorder received."""
    async for _ in graph.async_start():
        pass
    return graph.get_vertex("recorder").results["received"].data
