"""Table to Message conversion on an edge, which needs tabulate and so can't run in the bare lfx suite."""

import json

from lfx.components.input_output import ChatInput, TextOutputComponent
from lfx.components.processing.converter import TypeConverterComponent
from lfx.graph import Graph


async def test_a_saved_table_to_message_edge_delivers_markdown():
    graph = Graph()
    graph.add_component(ChatInput(_id="chat", input_value="hello", should_store_message=False), "chat")
    graph.add_component(TypeConverterComponent(_id="table", output_type="Table"), "table")
    graph.add_component(TextOutputComponent(_id="text"), "text")
    graph.add_component_edge("chat", ("message", "input_data"), "table")
    graph.add_component_edge("table", ("dataframe_output", "input_value"), "text")
    graph._edges[-1]["data"]["autoConvert"] = {"version": 1, "to": "Message"}
    graph.prepare()

    saved = json.loads(json.dumps(graph.dump()["data"]))
    restored = Graph.from_payload(saved)
    async for _ in restored.async_start():
        pass

    text = restored.get_vertex("text").results["text"].text
    assert text.splitlines()[0].strip("| ") == "text"
    assert "| hello" in text
