"""Field mappings during a run: the engine reads the mapped field from the live upstream value."""

from __future__ import annotations

import copy
import json
import re
import sys
from pathlib import Path

import pytest
from lfx.components.flow_controls.loop import LoopComponent
from lfx.components.input_output import ChatOutput, TextOutputComponent
from lfx.components.processing.parser import ParserComponent
from lfx.components.triggers.inbound_webhook_trigger import InboundWebhookTriggerComponent
from lfx.graph import Graph
from lfx.graph.edge.field_mapping import FieldMappingError
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame
from lfx.schema.message import Message
from lfx.services.cache.utils import CacheMiss

sys.path.insert(0, str(Path(__file__).parent / "edge"))
from _field_mapping_components import (
    EventSource,
    Recorder,
    connect,
    connect_loop_feedback,
    mapped_graph,
    mapping,
    run,
)

EVENT = {
    "payload": {
        "data": {"from": "+15551234", "count": "3", "ratio": 2, "flag": "true", "profile": {"name": "Ada"}},
        "items": [{"id": "first"}, {"id": "last"}],
    },
    "rows": [{"id": 1, "name": "one"}, {"id": 2, "name": "two"}],
}


async def test_each_input_kind_receives_its_converted_field():
    graph = mapped_graph(
        EVENT,
        [
            ("event_data", "text", mapping("payload", "data", "from")),
            ("event_data", "message_text", mapping("payload", "data", "profile")),
            ("event_data", "message", mapping("payload", "items", -1, "id")),
            ("event_data", "count", mapping("payload", "data", "count")),
            ("event_data", "ratio", mapping("payload", "data", "ratio")),
            ("event_data", "flag", mapping("payload", "data", "flag")),
            ("event_data", "data", mapping("payload", "data", "profile")),
            ("event_data", "table", mapping("rows")),
        ],
    )

    received = await run(graph)

    assert received["text"] == "+15551234"
    assert received["message_text"] == '{"name":"Ada"}'
    assert isinstance(received["message"], Message)
    assert received["message"].text == "last"
    assert received["count"] == 3
    assert received["ratio"] == 2.0
    assert received["flag"] is True
    assert isinstance(received["data"], Data)
    assert received["data"].data == {"name": "Ada"}
    assert isinstance(received["table"], DataFrame)
    assert received["table"].to_dict(orient="records") == EVENT["rows"]


async def test_a_table_output_is_read_by_row():
    graph = mapped_graph(EVENT, [("rows", "text", mapping(1, "name")), ("rows", "count", mapping(-1, "id"))])

    received = await run(graph)

    assert received["text"] == "two"
    assert received["count"] == 2


async def test_a_handle_that_takes_several_kinds_gets_the_kind_that_fits_the_value():
    """Parser takes JSON or a Table, and Chat Output also takes a Message; the value's shape picks one."""
    event = {"payload": {"text": "hello", "items": [{"n": "a"}, {"n": "b"}], "profile": {"n": "c"}}}
    graph = Graph()
    graph.add_component(EventSource(_id="source", event=json.dumps(event)), "source")
    graph.add_component(ParserComponent(_id="rows", pattern="{n}"), "rows")
    graph.add_component(ParserComponent(_id="profile", pattern="{n}"), "profile")
    graph.add_component(ChatOutput(_id="chat"), "chat")
    connect(graph, "source", "event_data", "rows", "input_data", mapping("payload", "items"))
    connect(graph, "source", "event_data", "profile", "input_data", mapping("payload", "profile"))
    connect(graph, "source", "event_data", "chat", "input_value", mapping("payload", "text"))
    graph.prepare()

    async for _ in graph.async_start():
        pass

    assert isinstance(graph.get_vertex("rows").params["input_data"], DataFrame)
    assert graph.get_vertex("rows").results["parsed_text"].text == "a\nb"
    assert graph.get_vertex("profile").results["parsed_text"].text == "c"
    assert graph.get_vertex("chat").results["message"].text == "hello"


async def test_mappings_into_and_out_of_a_loop_read_each_runs_value():
    """A mapped list feeds a Loop one row per item, and a mapped field reads the Loop's collected results."""
    event = {"payload": {"items": [{"n": "a"}, {"n": "b"}, {"n": "c"}]}}
    graph = Graph()
    graph.add_component(EventSource(_id="source", event=json.dumps(event)), "source")
    graph.add_component(LoopComponent(_id="loop"), "loop")
    graph.add_component(ParserComponent(_id="body", pattern="item {n}"), "body")
    graph.add_component(Recorder(_id="recorder"), "recorder")
    connect(graph, "source", "event_data", "loop", "data", mapping("payload", "items"))
    connect(graph, "loop", "item", "body", "input_data", None)
    connect_loop_feedback(graph, "body", "parsed_text", "loop")
    connect(graph, "loop", "done", "recorder", "text", mapping(-1, "text"))
    connect(graph, "loop", "done", "recorder", "table", None)
    graph.prepare()

    received = await run(graph)

    assert received["text"] == "item c"
    assert received["table"]["text"].tolist() == ["item a", "item b", "item c"]


async def test_whole_output_edges_still_pass_the_whole_value():
    graph = mapped_graph(
        EVENT,
        [("event_data", "data", None), ("event_data", "text", mapping("payload", "data", "from"))],
    )

    received = await run(graph)

    assert received["data"].data == EVENT
    assert received["text"] == "+15551234"


async def test_missing_field_stops_the_run_and_says_where_the_path_broke():
    graph = mapped_graph(EVENT, [("event_data", "text", mapping("payload", "data", "to"))])

    with pytest.raises(FieldMappingError) as excinfo:
        await run(graph)

    assert str(excinfo.value) == (
        "Could not map `payload.data.to` from Event Source into Text on Recorder. "
        "In this run, `payload.data` has no field `to`. Fields present: from, count, ratio, flag, profile."
    )


async def test_array_index_out_of_range_is_missing():
    graph = mapped_graph(EVENT, [("event_data", "text", mapping("payload", "items", 2, "id"))])

    with pytest.raises(FieldMappingError, match=re.escape("`payload.items` has 2 items, so there is no item [2].")):
        await run(graph)


async def test_incompatible_value_stops_the_run_with_expected_and_actual():
    graph = mapped_graph(EVENT, [("event_data", "count", mapping("payload", "items", 0, "id"))])

    with pytest.raises(FieldMappingError) as excinfo:
        await run(graph)

    assert str(excinfo.value) == (
        "Could not map `payload.items[0].id` from Event Source into Count on Recorder: "
        "expected a whole number, got text `first`."
    )


async def test_incompatible_value_message_masks_the_sources_secrets():
    """The quoted value comes from the raw output, so the source's tracked secrets are masked first."""
    secret = "sk-" + "s3cr3t" * 10  # pragma: allowlist secret
    graph = Graph()
    event = json.dumps({"payload": {"key": secret, "note": f"key {secret}"}})
    graph.add_component(EventSource(_id="source", event=event, token=secret), "source")
    graph.add_component(Recorder(_id="recorder"), "recorder")
    connect(graph, "source", "event_data", "recorder", "count", mapping("payload", "key"))
    connect(graph, "source", "event_data", "recorder", "ratio", mapping("payload", "note"))
    graph.prepare()

    with pytest.raises(FieldMappingError) as excinfo:
        await run(graph)

    message = str(excinfo.value)
    assert "s3cr3t" not in message
    assert message.endswith(("got text `**********`.", "got text `key **********`."))


async def test_missing_field_can_fall_back_to_the_saved_value():
    graph = mapped_graph(
        {"payload": {}},
        [("event_data", "count", mapping("payload", "count", on_missing="default"))],
    )

    received = await run(graph)

    assert received["count"] == 7
    logs = graph.get_vertex("recorder").logs["received"]
    assert [log.name for log in logs] == ["Field mapping"]
    assert "`payload.count` was not in the output of Event Source, so Count used its saved value." in str(
        logs[0].message
    )


async def test_present_field_ignores_the_fallback():
    graph = mapped_graph(
        EVENT,
        [("event_data", "count", mapping("payload", "data", "count", on_missing="default"))],
    )

    assert (await run(graph))["count"] == 3


async def test_present_but_incompatible_value_does_not_fall_back():
    graph = mapped_graph(
        EVENT,
        [("event_data", "count", mapping("payload", "data", "profile", on_missing="default"))],
    )

    with pytest.raises(FieldMappingError, match="expected a whole number"):
        await run(graph)


async def test_conditionally_excluded_source_yields_the_template_default_unmapped():
    graph = mapped_graph(EVENT, [("event_data", "count", mapping("payload", "data", "count"))])
    graph.conditionally_excluded_vertices.add("source")
    source = graph.get_vertex("source")
    recorder = graph.get_vertex("recorder")

    assert not source.built
    assert await source.get_result(recorder, target_handle_name="count") == 7


async def test_frozen_consumer_reuses_its_cached_mapped_value():
    """Freezing keeps its contract: a frozen consumer's cached result already holds the mapped value."""
    store: dict = {}

    async def get_cache(key):
        return store.get(key, CacheMiss())

    async def set_cache(key, data):
        store[key] = {"result": data}
        return True

    async def build(event: dict) -> dict:
        graph = mapped_graph(event, [("event_data", "text", mapping("payload", "data", "from"))])
        graph.flow_id = "frozen-flow"
        graph.get_vertex("recorder").frozen = True
        for vertex_id in ("source", "recorder"):
            await graph.build_vertex(vertex_id, get_cache=get_cache, set_cache=set_cache)
        return graph.get_vertex("recorder").results["received"].data

    first = await build(EVENT)
    second_event = copy.deepcopy(EVENT)
    second_event["payload"]["data"]["from"] = "+15559999"
    second = await build(second_event)

    assert first["text"] == "+15551234"
    assert second["text"] == "+15551234"


# --- Saved flows with a trigger ---------------------------------------------------------------


def _node(component) -> dict:
    frontend = component.to_frontend_node()
    return {"id": frontend["id"], "data": frontend["data"]}


def _trigger_flow(field_mapping: dict) -> dict:
    """A saved flow: an inbound webhook trigger whose event text feeds a Text Output through a mapping."""
    trigger = _node(InboundWebhookTriggerComponent(_id="trigger"))
    output = _node(TextOutputComponent(_id="output"))
    return {
        "nodes": [trigger, output],
        "edges": [
            {
                "id": "trigger-output",
                "source": "trigger",
                "target": "output",
                "data": {
                    "sourceHandle": {
                        "dataType": "InboundWebhookTrigger",
                        "id": "trigger",
                        "name": "trigger_event",
                        "output_types": ["JSON"],
                    },
                    "targetHandle": {
                        "fieldName": "input_value",
                        "id": "output",
                        "inputTypes": ["Message"],
                        "type": "str",
                    },
                    "fieldMapping": field_mapping,
                },
            }
        ],
    }


def _with_event(flow: dict, event: dict | None) -> dict:
    """Attach the firing event the way the dispatcher's tweak does."""
    flow = copy.deepcopy(flow)
    template = next(node for node in flow["nodes"] if node["id"] == "trigger")["data"]["node"]["template"]
    template["event_payload"]["value"] = json.dumps(event) if event is not None else ""
    return flow


async def _run_output_text(flow: dict) -> str:
    graph = Graph.from_payload(flow)
    async for _ in graph.async_start():
        pass
    return graph.get_vertex("output").results["text"].text


def _event(sender: str) -> dict:
    return {
        "trigger_id": "t-1",
        "event_id": f"e-{sender}",
        "kind": "inbound_webhook",
        "provider": None,
        "dedupe_key": sender,
        "attempt": 1,
        "payload": {"data": {"from": sender}},
    }


async def test_saved_flow_reads_each_runs_event():
    flow = _trigger_flow(mapping("payload", "data", "from"))
    saved = json.loads(json.dumps(flow))

    first = await _run_output_text(_with_event(saved, _event("+15550001")))
    second = await _run_output_text(_with_event(saved, _event("+15550002")))

    assert (first, second) == ("+15550001", "+15550002")
    # Only the path is stored; no sample value rides along with the flow.
    assert saved["edges"][0]["data"]["fieldMapping"] == mapping("payload", "data", "from")


async def test_run_without_a_trigger_event_says_so():
    flow = _with_event(_trigger_flow(mapping("payload", "data", "from")), None)

    with pytest.raises(FieldMappingError) as excinfo:
        await _run_output_text(flow)

    assert str(excinfo.value) == (
        "Could not map `payload.data.from` from Inbound Webhook into Inputs on Text Output. "
        "In this run, Inbound Webhook has no trigger event, because the run was not started by the trigger. "
        "Run the flow from its trigger, or with a captured event, to read this field."
    )


async def test_dumped_graph_keeps_the_mapping():
    flow = _with_event(_trigger_flow(mapping("payload", "data", "from")), _event("+15550003"))
    graph = Graph.from_payload(flow)

    dumped = graph.dump()

    assert dumped["data"]["edges"][0]["data"]["fieldMapping"] == mapping("payload", "data", "from")
    assert await _run_output_text(dumped["data"]) == "+15550003"
