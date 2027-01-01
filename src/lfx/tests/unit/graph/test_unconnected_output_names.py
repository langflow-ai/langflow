"""A component must not run an unconnected output that shares its name with a connected upstream output.

Regression for https://github.com/langflow-ai/langflow/issues/17526: the source names of incoming
edges were counted as connected outputs of the component that receives them.
"""

import pytest
from lfx.custom.custom_component.component import Component
from lfx.graph import Graph
from lfx.io import HandleInput, Output
from lfx.schema.message import Message


class Upstream(Component):
    outputs = [Output(display_name="Response", name="response", method="respond")]

    def respond(self) -> Message:
        return Message(text="note")


class TwoOutputs(Component):
    """Records which outputs ran. ``response`` has the same name as the output of ``Upstream``."""

    inputs = [HandleInput(name="note", display_name="Note", input_types=["Message"])]
    outputs = [
        Output(display_name="Save", name="response", method="save"),
        Output(display_name="Preview", name="preview", method="preview"),
    ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.ran: list[str] = []

    def save(self) -> Message:
        self.ran.append("save")
        return Message(text=f"saved {self.note.text}")

    def preview(self) -> Message:
        self.ran.append("preview")
        return Message(text=f"preview of {self.note.text}")


class Sink(Component):
    inputs = [HandleInput(name="value", display_name="Value", input_types=["Message"])]
    outputs = [Output(display_name="Out", name="out", method="show")]

    def show(self) -> Message:
        return self.value


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("connected", "ran"),
    [
        (["preview"], ["preview"]),
        (["save"], ["save"]),
        (["save", "preview"], ["save", "preview"]),
        # With nothing downstream, every output runs.
        ([], ["save", "preview"]),
    ],
)
async def test_only_connected_outputs_run(connected, ran):
    upstream = Upstream(_id="upstream")
    middle = TwoOutputs(_id="middle").set(note=upstream.respond)
    sinks = [Sink(_id=f"sink-{name}").set(value=getattr(middle, name)) for name in connected]

    graph = Graph()
    for component in (upstream, middle, *sinks):
        graph.add_component(component)
    graph.prepare()
    [result async for result in graph.async_start()]

    assert middle.ran == ran
    texts = {"save": "saved note", "preview": "preview of note"}
    assert [sink.get_output("out").value.text for sink in sinks] == [texts[name] for name in connected]
