"""Automatic conversion on an edge: validation when the graph is built, and the value each run delivers."""

from __future__ import annotations

import copy
import importlib.util
import json
import pickle
import sys
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from lfx.components.flow_controls.loop import LoopComponent
from lfx.components.processing.converter import TypeConverterComponent
from lfx.graph import Graph
from lfx.graph.edge.auto_convert import AutoConvert, AutoConvertError, convert_value
from lfx.graph.edge.base import Edge
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame
from lfx.schema.message import Message

sys.path.insert(0, str(Path(__file__).parent / "edge"))
from _field_mapping_components import EventSource, Recorder, connect, connect_loop_feedback, mapped_graph, run

EVENT = {"id": 7, "rows": [{"id": 1, "name": "one"}, {"id": 2, "name": "two"}]}

# A Table becomes Markdown through pandas, which needs tabulate. Bare lfx doesn't install it, so
# src/backend/tests/unit/graph/test_auto_convert.py also covers this conversion.
needs_tabulate = pytest.mark.skipif(importlib.util.find_spec("tabulate") is None, reason="tabulate is not installed")

# (source output, recorder input, type the input takes)
CONVERSIONS = [
    pytest.param("rows", "message", "Message", marks=needs_tabulate),
    pytest.param("rows", "message_text", "Message", marks=needs_tabulate),
    ("rows", "data", "JSON"),
    ("event_data", "message", "Message"),
    ("event_data", "table", "Table"),
    ("summary", "data", "JSON"),
    ("summary", "table", "Table"),
]


def _graph(output_name: str, input_name: str, auto_convert: Any, *, prepare: bool = True) -> Graph:
    graph = mapped_graph(EVENT, [], prepare=False)
    edge = connect(graph, "source", output_name, "recorder", input_name, None)
    if auto_convert is not None:
        edge["data"]["autoConvert"] = auto_convert
    if prepare:
        graph.prepare()
    return graph


def _to(type_name: str) -> dict[str, Any]:
    return {"version": 1, "to": type_name}


def _plain(value: Any) -> Any:
    if isinstance(value, DataFrame):
        return value.to_dict(orient="records")
    if isinstance(value, Message):
        return value.text
    return value.data if isinstance(value, Data) else value


@pytest.mark.parametrize(("output_name", "input_name", "to"), CONVERSIONS)
async def test_the_input_receives_what_a_type_convert_component_would_send(output_name, input_name, to):
    received = await run(_graph(output_name, input_name, _to(to)))

    explicit = mapped_graph(EVENT, [], prepare=False)
    explicit.add_component(TypeConverterComponent(_id="convert", output_type=to), "convert")
    connect(explicit, "source", output_name, "convert", "input_data", None)
    converter_output = {"Message": "message_output", "JSON": "data_output", "Table": "dataframe_output"}[to]
    connect(explicit, "convert", converter_output, "recorder", input_name, None)
    explicit.prepare()
    expected = await run(explicit)

    assert type(received[input_name]) is type(expected[input_name])
    assert _plain(received[input_name]) == _plain(expected[input_name])


@needs_tabulate
async def test_a_table_arrives_as_markdown():
    received = await run(_graph("rows", "message", _to("Message")))

    assert "|   id | name   |" in received["message"].text
    assert "two" in received["message"].text


async def test_json_arrives_as_json_text():
    received = await run(_graph("event_data", "message", _to("Message")))

    assert json.loads(received["message"].text) == EVENT


async def test_a_saved_flow_converts_without_any_other_setting():
    """An API or `lfx run` builds the graph from the payload alone."""
    payload = json.loads(json.dumps(_graph("rows", "data", _to("JSON")).dump()["data"]))
    assert payload["edges"][0]["data"]["autoConvert"] == _to("JSON")

    received = await run(Graph.from_payload(payload))

    assert received["data"].data == {"results": EVENT["rows"]}


def test_a_mismatched_edge_without_the_key_is_still_refused():
    with pytest.raises(ValueError, match="has invalid handles"):
        _graph("rows", "message", None)


@pytest.mark.parametrize(
    ("output_name", "input_name", "auto_convert", "reason"),
    [
        ("rows", "message", "Message", "it must be an object"),
        ("rows", "message", {"version": 2, "to": "Message"}, "version 2 is not supported"),
        ("rows", "message", {"to": "Tool"}, "it can't convert to 'Tool'"),
        ("rows", "message", {"to": ["Message"]}, "it can't convert to"),
        ("rows", "message", _to("JSON"), "the input doesn't accept JSON"),
    ],
)
def test_an_invalid_conversion_names_the_problem(output_name, input_name, auto_convert, reason):
    with pytest.raises(ValueError, match="Cannot automatically convert the value from Event Source") as excinfo:
        _graph(output_name, input_name, auto_convert)

    assert reason in str(excinfo.value)


def test_other_types_are_never_converted():
    graph = mapped_graph(EVENT, [], prepare=False)
    edge = copy.deepcopy(connect(graph, "source", "rows", "recorder", "message", None))
    edge["data"]["autoConvert"] = _to("Message")
    source = graph.get_vertex("source")
    next(o for o in source.outputs if o["name"] == "rows")["types"] = ["LanguageModel"]

    with pytest.raises(ValueError, match="its output is not a Message, JSON, or Table"):
        Edge(source, graph.get_vertex("recorder"), edge)


def test_historical_type_names_are_accepted():
    edge = _graph("rows", "data", _to("Data")).edges[0]

    assert edge.auto_convert == AutoConvert(to="JSON")


def test_a_pickled_edge_keeps_its_conversion():
    edge = _graph("rows", "message", _to("Message")).edges[0]
    state = pickle.loads(pickle.dumps(edge.auto_convert))  # noqa: S301
    restored = Edge.__new__(Edge)
    restored.__setstate__(edge.__dict__)

    assert state == restored.auto_convert == AutoConvert(to="Message")


def test_a_loops_own_connections_cannot_convert():
    graph = Graph()
    graph.add_component(EventSource(_id="source", event=json.dumps(EVENT)), "source")
    graph.add_component(LoopComponent(_id="loop"), "loop")
    graph.add_component(Recorder(_id="recorder"), "recorder")

    item = copy.deepcopy(connect(graph, "loop", "item", "recorder", "message", None))
    item["data"]["autoConvert"] = _to("Message")
    with pytest.raises(ValueError, match="a loop hands its items over directly"):
        Edge(graph.get_vertex("loop"), graph.get_vertex("recorder"), item)

    feedback = copy.deepcopy(connect_loop_feedback(graph, "source", "rows", "loop"))
    feedback["data"]["autoConvert"] = _to("Message")
    with pytest.raises(ValueError, match="a loop collects its results directly"):
        Edge(graph.get_vertex("source"), graph.get_vertex("loop"), feedback)


class TestConvertValue:
    def test_nothing_stays_nothing(self):
        assert convert_value(None, "Message") is None

    def test_text_is_treated_as_a_message(self):
        assert convert_value("hi", "JSON").data == {"text": "hi"}

    def test_a_pandas_frame_is_treated_as_a_table(self):
        assert convert_value(pd.DataFrame([{"a": 1}]), "JSON").data == {"results": [{"a": 1}]}

    def test_a_list_keeps_every_item(self):
        items = [Data(data={"text": "a"}), Data(data={"text": "b"})]

        assert convert_value(items, "Message").text == "a\nb"
        assert convert_value(items, "Table").to_dict(orient="records") == [{"text": "a"}, {"text": "b"}]
        assert [d.data for d in convert_value([Message(text="a")], "JSON")] == [{"text": "a"}]

    def test_an_unconvertible_value_is_an_error(self):
        with pytest.raises(AutoConvertError, match="got int"):
            convert_value(3, "Message")
