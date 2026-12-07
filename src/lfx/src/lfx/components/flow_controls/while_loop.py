"""While Loop component: runs a loop body on a state until the body returns an answer.

The state is a DataFrame of message rows (`lfx.base.agents.loop_rows`). Each iteration hands the state to the body
through the `loop` output, and the rows the body feeds back to the `loop` input are the new state. The body runs
through the same single-iteration runner as Loop (`run_loop_iteration`).

Flow pattern (an Agent's loop flow):
Agent Context (the Agent's turn: history, files and the current input) -> WhileLoop.input_value
WhileLoop.loop -> Agent Step (the history plus the model's message)
               -> Execute Tool (that history plus the tool results) -> WhileLoop.loop (feedback)
WhileLoop.last_message -> the answer
Outside a harness, a Chat Input can feed input_value instead.

When the graph While Loop runs in can pause, the vertex that feeds back may ask for a decision (Execute Tool, for a
tool approval). Its iteration stops there, and While Loop pauses its own graph with that request, under its own
request prefix and the iteration's number, keeping the paused iteration in the graph's `child_checkpoints` under the
same prefix: what the feedback vertex fed back when it asked, the state it resumes from. On resume the same iteration
runs again on that state with the decision. A decision any other body vertex asks for is refused, as in every loop.
"""

from __future__ import annotations

import json
import math
from typing import Any

from langchain_core.messages import message_to_dict

from lfx.base.agents.loop_rows import (
    HARNESS_LOOP_KEY,
    LC_MESSAGE,
    is_answer,
    messages_to_rows,
    row_to_message,
)
from lfx.base.agents.loop_runtime import RETURN_DIRECT
from lfx.base.flow_controls.loop_utils import (
    LoopIterationPaused,
    get_loop_body_start_edge,
    get_loop_body_vertices,
    resolve_item_injections,
    run_loop_iteration,
)
from lfx.custom.custom_component.component import Component
from lfx.graph.checkpoint.nested import decisions_under, lift_pause
from lfx.graph.checkpoint.request_ids import nested_request_prefix
from lfx.graph.checkpoint.schema import GraphCheckpoint, VertexCheckpointData, deserialize_value, serialize_value
from lfx.inputs.inputs import HandleInput, IntInput
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame
from lfx.schema.message import Message
from lfx.template.field.base import Output


def _json_rows(df: DataFrame) -> list[dict]:
    """The rows of `df` as plain JSON values, floats unchanged, so the body's node data can be checkpointed.

    A missing cell (NaN) becomes None.
    """
    rows = [
        {key: None if isinstance(value, float) and math.isnan(value) else value for key, value in row.items()}
        for row in df.to_dict(orient="records")
    ]
    return json.loads(json.dumps(rows, default=str))


class WhileLoopComponent(Component):
    """Runs the loop body on the state until it ends, and returns the final state.

    The rows the body feeds back to `loop` replace the state. The loop ends when they end in an answer (an AI
    message that asks for no tools) or in the results of a tool batch that ended the run (`return_direct`), when the
    harness runtime in the graph context has stopped (a middleware ended the run), or when the body feeds nothing back
    (its branch to `loop` stopped).

    `max_iterations` is a safety cap of at least 1, and reaching it raises, with or without a harness, instead of
    returning a state that holds no answer, so a consumer never takes an earlier turn's answer for this one. Its
    default is well above the Agent's default Max Iterations, so in an Agent's loop flow the Agent's own limit ends the
    run first, with its own message.
    """

    display_name = "While Loop"
    description = "Executes loop body repeatedly with state accumulation until termination."
    icon = "repeat"

    inputs = [
        HandleInput(
            name="initial_state",
            display_name="Initial State",
            info=(
                "Optional rows (DataFrame) to put before input_value, such as earlier messages. "
                "In an Agent's loop flow, Agent Context on Input brings the whole turn, so leave this empty."
            ),
            input_types=["DataFrame"],
            required=False,
        ),
        HandleInput(
            name="input_value",
            display_name="Input",
            info="The input for the first iteration, after initial_state. A blank message adds no row.",
            input_types=["DataFrame", "Data", "Message"],
        ),
        IntInput(
            name="max_iterations",
            display_name="Max Iterations",
            info=(
                "A safety cap: reaching it raises an error. In an Agent's loop flow, keep it above the Agent's "
                "Max Iterations, so the Agent's limit ends the run with its own message."
            ),
            value=50,
            required=True,
        ),
    ]

    outputs = [
        Output(
            display_name="Loop",
            name="loop",
            method="loop_output",
            allows_loop=True,
            loop_types=["DataFrame"],
            info="Connect to the loop body. Receives the new state from the end of the body.",
            group_outputs=True,
        ),
        Output(
            display_name="Done",
            name="done",
            method="done_output",
            info="Outputs the final state when the loop ends.",
            group_outputs=True,
        ),
        Output(
            display_name="Last Message",
            name="last_message",
            method="last_message_output",
            info="The last row of the final state as a Message. Uses the same run as Done.",
            group_outputs=True,
        ),
    ]

    def _to_dataframe(self, value: Any) -> DataFrame:
        """The rows of an input or of what the body fed back.

        A Message is one message row, its files included. A Data, or each Data of a list (a Data output may return
        several), is the chat row it holds.
        """
        if value is None:
            return DataFrame([])
        if isinstance(value, list):
            return DataFrame(value)
        if isinstance(value, Message):
            blank = not (value.text or "").strip() and not value.files
            return DataFrame([] if blank else messages_to_rows([value.to_lc_message()]))
        if isinstance(value, Data):
            return DataFrame([value])
        return value

    def get_loop_body_vertices(self) -> set[str]:
        """Vertices between this loop's `loop` output and the vertex that feeds back into `loop`."""
        if self._vertex is None:
            return set()
        return get_loop_body_vertices(
            vertex=self._vertex,
            graph=self.graph,
            get_incoming_edge_by_target_param_fn=self.get_incoming_edge_by_target_param,
            loop_output_name="loop",
            feedback_input_name="loop",
        )

    def _build_initial_state(self) -> DataFrame:
        """The `initial_state` rows (history), then the `input_value` rows (current input)."""
        input_df = self._to_dataframe(self.input_value)
        if isinstance(self.initial_state, DataFrame) and not self.initial_state.empty:
            return self.initial_state.add_rows(input_df.to_dict(orient="records"))
        return input_df

    def _feedback_edge(self):
        if self._vertex is None:
            msg = "Vertex not found. Please build the graph first."
            raise ValueError(msg)
        return next(edge for edge in self._vertex.incoming_edges if edge.target_param == "loop")

    def _fed_back(self, results: list) -> DataFrame | None:
        """The value of the output wired to the `loop` input, or None when the body did not build it."""
        edge = self._feedback_edge()
        for result in results:
            vertex = getattr(result, "vertex", None)  # the stream ends with a marker that has none
            if vertex is not None and vertex.id == edge.source_id:
                value = vertex.results.get(edge.source_handle.name)
                return None if value is None else self._to_dataframe(value)
        return None

    def _ended(self, rows: list[dict]) -> bool:
        runtime = self.ctx.get(HARNESS_LOOP_KEY)
        if runtime is not None and runtime.stopped:
            return True
        last = row_to_message(rows[-1]) if rows else None
        return last is not None and (is_answer(last) or bool(last.response_metadata.get(RETURN_DIRECT)))

    def _pre_run_setup(self):
        super()._pre_run_setup()
        self._final_state = None

    async def _iterate(self) -> DataFrame:
        """Run the loop to its end once. Every output of this build reads that run."""
        if self._final_state is None:
            self._final_state = DataFrame(await self._run_iterations())
        return self._final_state

    async def _run_iterations(self) -> list[dict]:
        rows = _json_rows(self._build_initial_state())
        body_ids = self.get_loop_body_vertices()
        if self._vertex is None or not body_ids:
            return rows
        start_edge = get_loop_body_start_edge(self._vertex, loop_output_name="loop")
        injections, list_sources = resolve_item_injections(self.graph, body_ids, start_edge.target_id, start_edge)
        limit = max(1, int(self.max_iterations))
        slot = nested_request_prefix(self._id, self.graph.run_id)
        first, decisions = 0, {}
        # A paused iteration waits under its prefix: this loop's prefix and the iteration's number.
        waiting = next((key for key in self.graph.child_checkpoints if key.startswith(slot)), None)
        if waiting is not None:
            first, rows = int(waiting[len(slot) : -1]), self._resumed_state(self.graph.child_checkpoints.pop(waiting))
            decisions = decisions_under(self.graph, waiting)
        # Only when this graph can carry the pause to whoever runs it. A loop that feeds back gets none: the iteration
        # builds its body, not the output that feeds this loop back, so it would keep no state to resume from.
        feedback = self.graph.get_vertex(self._feedback_edge().source_id)
        pausing = feedback.id if self.graph.can_pause(self._id) and not feedback.is_loop else None
        for iteration in range(first, limit):
            prefix = f"{slot}{iteration}:"
            try:
                results = await run_loop_iteration(
                    self.graph,
                    DataFrame(rows),
                    body_ids,
                    injections,
                    list_sources,
                    self._event_manager,
                    user_id=self.user_id,
                    pausing_vertex=pausing,
                    decisions=decisions if iteration == first else None,
                )
            except LoopIterationPaused as paused:
                return self._pause(prefix, paused)
            fed_back = self._fed_back(results)
            if fed_back is None:
                return rows
            rows = _json_rows(fed_back)
            if self._ended(rows):
                return rows
        msg = (
            f"While Loop reached its Max Iterations ({limit}) while the loop body was still feeding back. "
            "Raise the While Loop's Max Iterations, or check why the body does not stop."
        )
        raise RuntimeError(msg)

    def _pause(self, prefix: str, paused: LoopIterationPaused) -> list[dict]:
        """Pause this graph with the iteration's request under ``prefix``, and keep the paused iteration there.

        The paused iteration is kept in the shape child_checkpoints holds, a checkpoint of the iteration graph: its
        request, and what the feedback vertex fed back when it asked (Execute Tool: the history that ends in the tool
        calls), the state the iteration resumes from.
        """
        edge = self._feedback_edge()
        state = _json_rows(self._fed_back(paused.results))  # ty: ignore[invalid-argument-type]  # the paused results end with the feedback vertex
        feedback = VertexCheckpointData(
            vertex_id=edge.source_id, results={edge.source_handle.name: serialize_value(state)}
        )
        saved = GraphCheckpoint(
            run_id=str(self.graph.run_id), pause_context=paused.pause, vertex_results={edge.source_id: feedback}
        )
        lift_pause(self.graph, prefix, saved)
        return state

    def _resumed_state(self, saved: GraphCheckpoint) -> list[dict]:
        """The state the paused iteration resumes from."""
        edge = self._feedback_edge()
        return deserialize_value(saved.vertex_results[edge.source_id].results[edge.source_handle.name])

    async def loop_output(self) -> DataFrame:
        """Stop the `loop` branch, because the body runs inside `_iterate`, not in the outer graph.

        Like Loop's `item`, this also runs the iteration, so it runs when nothing reads the other outputs.
        """
        self.stop("loop")
        await self._iterate()
        return self._build_initial_state()

    async def done_output(self) -> DataFrame:
        """Run the loop (once) and return the final state."""
        return await self._iterate()

    async def last_message_output(self) -> Message:
        """The last row of the final state: its text, and the whole LangChain message in `data`."""
        rows = (await self._iterate()).to_dict(orient="records")
        if not rows:
            return Message(text="")  # ty: ignore[pydantic-discarded-extra-argument]  # Data's before-validator stores text in data
        last = row_to_message(rows[-1])
        message = Message(text=last.text)  # ty: ignore[pydantic-discarded-extra-argument]  # Data's before-validator stores text in data
        message.data[LC_MESSAGE] = message_to_dict(last)
        return message
