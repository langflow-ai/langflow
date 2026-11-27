"""Resume around loop vertices: finished loops stay finished, answered ones run again, chained ones wait.

A loop that finished before a pause does not run its body again, a loop vertex a decision answers runs again,
and a loop that reads another loop's result still waits for it.

Real graphs paused through ``process`` with checkpointing. A resume puts the checkpoint onto a fresh graph from the
same payload and injects the decision, as a nested run's restore does (``apply_checkpoint`` and ``inject_decision``).
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import pytest
from lfx.components.flow_controls.loop import LoopComponent
from lfx.custom import Component
from lfx.graph import Graph
from lfx.graph.checkpoint.resume import apply_checkpoint, inject_decision
from lfx.graph.checkpoint.store import InMemoryCheckpointStore
from lfx.graph.exceptions import GraphPausedException
from lfx.io import HandleInput, Output
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame
from lfx.schema.message import Message

sys.path.insert(0, str(Path(__file__).parent))
from _static_pauser import HUMAN_INPUT_REQUIRED, StaticPauser


class Rows(Component):
    display_name = "Rows"
    outputs = [Output(display_name="Rows", name="rows", method="make")]

    def make(self) -> DataFrame:
        return DataFrame([Data(text="only")])


class Body(Component):
    """The loop body. Counts its runs, which in an agent loop are model and tool calls."""

    display_name = "Body"
    inputs = [HandleInput(name="item", display_name="Item", input_types=["Data"])]
    outputs = [Output(display_name="Out", name="out", method="work")]

    def work(self) -> Data:
        self.ctx["count"]["body"] += 1
        return Data(text=f"done {self.item.text}")


class ToText(Component):
    display_name = "To Text"
    inputs = [HandleInput(name="rows", display_name="Rows", input_types=["DataFrame"])]
    outputs = [Output(display_name="Text", name="text", method="to_text")]

    def to_text(self) -> Message:
        return Message(text=f"{len(self.rows)} rows")


class Sink(Component):
    """Reads the decision and the loop's result, so the loop's result is still needed after the pause."""

    display_name = "Sink"
    inputs = [
        HandleInput(name="decided", display_name="Decided", input_types=["Message"]),
        HandleInput(name="rows", display_name="Rows", input_types=["DataFrame"], required=False),
    ]
    outputs = [Output(display_name="Out", name="out", method="keep")]

    def keep(self) -> Message:
        self.ctx["count"]["sink"] += 1
        return self.decided


class Start(Component):
    """A predecessor whose output restores from the checkpoint, so it does not run again on resume."""

    display_name = "Start"
    outputs = [Output(display_name="Message", name="message", method="make")]

    def make(self) -> Message:
        return Message(text="go")


class RowsAfter(Component):
    """Two rows, once the decision reached it."""

    display_name = "Rows After"
    inputs = [HandleInput(name="decided", display_name="Decided", input_types=["Message"])]
    outputs = [Output(display_name="Rows", name="rows", method="make")]

    def make(self) -> DataFrame:
        return DataFrame([Data(text="a"), Data(text="b")])


class AsksLoop(Component):
    """A loop vertex in miniature: it stops its `loop` branch, whose body feeds back to it, and asks once."""

    display_name = "Asks Loop"
    inputs = [HandleInput(name="state", display_name="State", input_types=["Message"])]
    outputs = [
        Output(display_name="Loop", name="loop", method="loop_output", allows_loop=True, group_outputs=True),
        Output(display_name="Done", name="done", method="done_output", group_outputs=True),
    ]

    def loop_output(self) -> Data:
        self.stop("loop")
        return Data(text="")

    def done_output(self) -> Message:
        self.ctx["count"]["loop"] += 1
        request_id = f"{self._id}:{self.graph.run_id}"
        decision = getattr(self.graph, "human_input_decisions", {}).get(request_id)
        if decision is None:
            self.graph.request_pause(reason=HUMAN_INPUT_REQUIRED, data={"request_id": request_id})
            return Message(text="")
        return Message(text=decision["action_id"])


class Reader(Component):
    display_name = "Reader"
    inputs = [HandleInput(name="message", display_name="Message", input_types=["Message"])]
    outputs = [Output(display_name="Out", name="out", method="keep")]

    def keep(self) -> Message:
        self.ctx["count"]["reader"] += 1
        return self.message


def loop_then_pause() -> Graph:
    """Rows -> Loop <-> Body, Loop.done -> To Text -> a pause -> Sink, which also reads Loop.done."""
    rows = Rows(_id="rows")
    loop = LoopComponent(_id="loop")
    loop.set(data=rows.make)
    body = Body(_id="body")
    body.set(item=loop.item_output)
    loop.set(item=body.work)
    to_text = ToText(_id="to_text")
    to_text.set(rows=loop.done_output)
    pauser = StaticPauser(_id="pauser")
    pauser.set(input_value=to_text.to_text)
    sink = Sink(_id="sink")
    sink.set(decided=pauser.run_it, rows=loop.done_output)
    return Graph(rows, sink)


def a_loop_that_asks() -> Graph:
    """Start -> the asking loop <-> Body, and the loop's Done -> Reader."""
    start = Start(_id="start")
    loop = AsksLoop(_id="asks")
    loop.set(state=start.make)
    body = Body(_id="body")
    body.set(item=loop.loop_output)
    loop.set(loop=body.work)
    reader = Reader(_id="reader")
    reader.set(message=loop.done_output)
    return Graph(start, reader)


def two_loops_after_a_pause() -> Graph:
    """Start -> a pause -> Rows After -> Loop B <-> Body, Loop B.done -> Loop A <-> Body, Loop A.done -> To Text."""
    start = Start(_id="start")
    pauser = StaticPauser(_id="pauser")
    pauser.set(input_value=start.make)
    rows = RowsAfter(_id="rows")
    rows.set(decided=pauser.run_it)
    loop_b = LoopComponent(_id="loop_b")
    loop_b.set(data=rows.make)
    body_b = Body(_id="body_b")
    body_b.set(item=loop_b.item_output)
    loop_b.set(item=body_b.work)
    loop_a = LoopComponent(_id="loop_a")
    loop_a.set(data=loop_b.done_output)
    body_a = Body(_id="body_a")
    body_a.set(item=loop_a.item_output)
    loop_a.set(item=body_a.work)
    to_text = ToText(_id="to_text")
    to_text.set(rows=loop_a.done_output)
    return Graph(start, to_text)


async def pause_then_resume(build) -> tuple[Graph, Counter]:
    """Run until the pause, then resume a fresh graph from the same payload with "approve". Counts the resume only."""
    payload, store, count = build().dump()["data"], InMemoryCheckpointStore(), Counter()
    graph = Graph.from_payload(payload, flow_id="flow", context={"count": count})
    graph.checkpointing_enabled, graph.checkpoint_store = True, store
    graph.prepare()
    graph.set_run_id("run-1")
    with pytest.raises(GraphPausedException) as paused:
        await graph.process(fallback_to_env_vars=False)
    checkpoint = await store.load(paused.value.checkpoint_id)
    count.clear()

    resumed = Graph.from_payload(payload, flow_id="flow", context={"count": count})
    apply_checkpoint(resumed, checkpoint, store=store)
    inject_decision(resumed, paused.value.data["request_id"], {"action_id": "approve"})
    await resumed.process(fallback_to_env_vars=False)
    return resumed, count


async def test_a_loop_that_finished_before_a_pause_does_not_run_its_body_again():
    graph, count = await pause_then_resume(loop_then_pause)

    assert count == Counter({"sink": 1})
    assert graph.get_vertex("sink").results["out"].text == "approve"


async def test_a_loop_vertex_a_decision_answers_runs_again_without_waiting_for_its_body():
    graph, count = await pause_then_resume(a_loop_that_asks)

    # The loop asked, stopping its own body, so its body never fed back. The decision still runs it once more.
    assert count == Counter({"loop": 1, "reader": 1})
    assert graph.get_vertex("reader").results["out"].text == "approve"


async def test_a_loop_after_another_loop_waits_for_it_on_resume():
    graph, count = await pause_then_resume(two_loops_after_a_pause)

    # Loop A's data is Loop B's result, which is not in its own body, so Loop A runs only after Loop B.
    assert count == Counter({"body": 4})
    rows = graph.get_vertex("loop_a").results["done"].to_dict(orient="records")
    assert [row["text"] for row in rows] == ["done done a", "done done b"]
    assert graph.get_vertex("to_text").results["text"].text == "2 rows"
