"""AG-UI translator.

Converts Langflow ``EventManager`` events into AG-UI protocol events. The
``EventManager`` queue is Langflow's internal event seam; this translator is the
one place that maps that vocabulary onto AG-UI, so the v2 workflows endpoint can
stream a standard AG-UI event stream.

One Langflow event may map to several AG-UI events, so ``translate`` returns a
list. The translator is stateful: one instance per run.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

from lfx.events.event_manager import is_non_fatal_error
from lfx.utils.constants import MESSAGE_SENDER_USER

# Langflow content-block types with no standard AG-UI primitive. They ride as
# CUSTOM events namespaced ``langflow.*``; generic AG-UI clients ignore them.
_CUSTOM_CONTENT_TYPES = frozenset({"json", "code", "media", "error"})


@dataclass
class _BufferedMessage:
    """A text message waiting for the wire while another message is open.

    AG-UI allows one open text message at a time, but parallel components
    stream tokens for different message ids interleaved. Tokens for a message
    that cannot open yet accumulate here; ``final_text`` is set when its
    ``add_message`` finalizer arrives before it ever reached the wire.
    """

    chunks: list[str] = field(default_factory=list)
    final_text: str | None = None

    @property
    def complete(self) -> bool:
        return self.final_text is not None

    @property
    def text(self) -> str:
        return self.final_text if self.final_text is not None else "".join(self.chunks)


def _vertex_error(build_data: dict) -> tuple[str, str | None]:
    """The error and integration code a failed vertex reports, already filtered by the run's error policy.

    Never falls back to ``params``: it can hold the raw exception, which a sanitized stream must not carry.
    """
    outputs = (build_data.get("data") or {}).get("outputs") or {}
    for output in outputs.values() if isinstance(outputs, dict) else ():
        message = output.get("message") if isinstance(output, dict) else None
        error = message.get("errorMessage") if isinstance(message, dict) else None
        if isinstance(error, str) and error.strip():
            integration = message.get("integrationError")
            code = integration.get("error_code") if isinstance(integration, dict) else None
            return error.strip(), code if isinstance(code, str) else None
    return "Workflow execution failed.", None


class AGUITranslator:
    """Translates Langflow ``EventManager`` events into AG-UI protocol events.

    Use one instance per run. Call :meth:`start` once to open the run, then
    :meth:`translate` for each ``EventManager`` event.
    """

    def __init__(
        self,
        run_id: str,
        thread_id: str,
        *,
        expose_graph_state: bool = True,
        fail_run_on_component_error: bool = False,
    ) -> None:
        self.run_id = run_id
        self.thread_id = thread_id
        # When False, the graph-state vocabulary is never emitted: the node
        # STATE_SNAPSHOT/STATE_DELTA (which carry every node id and each
        # vertex's own output), the per-node STEP_STARTED/STEP_FINISHED, and
        # ``langflow.log``. What remains is the conversation: RUN_*,
        # TEXT_MESSAGE_*, TOOL_CALL_* and the message-lifecycle CUSTOMs.
        # Defaults True so the canvas, which renders from those deltas, is
        # unchanged.
        self.expose_graph_state = expose_graph_state
        # Id of the text message currently open on the wire, or ``None``.
        self._open_message_id: str | None = None
        # Ended or retracted message ids must not reopen on late text.
        self._emitted_text_message_ids: set[str] = set()
        # Messages from parallel components waiting for the wire, in arrival
        # order (dict preserves insertion order). Invariant: non-empty only
        # while another message holds the wire — closing the open message
        # immediately promotes the next buffered one.
        self._buffered_messages: dict[str, _BufferedMessage] = {}
        # Tool-call ids already emitted as TOOL_CALL_START / already resolved
        # with a TOOL_CALL_RESULT. ``add_message`` can re-fire for the same
        # message as its content grows (or is reindexed — see
        # ``_translate_tool_use``), so emissions must be deduplicated.
        self._started_tool_calls: set[str] = set()
        self._resulted_tool_calls: set[str] = set()
        # Custom content blocks already emitted as CUSTOM events, mapped to a
        # fingerprint of their last-emitted payload so in-place updates re-emit.
        self._emitted_content_state: dict[str, str] = {}
        # Nodes already emitted as ``inactive``. ``build.py`` keeps reporting a
        # conditionally-excluded vertex in ``inactivated_vertices`` on every
        # subsequent ``end_vertex`` (the excluded set persists until the router
        # clears it), so without this the same inactive delta goes out once per
        # remaining vertex. A node is dropped from this set when it actually runs
        # again (``build_start``/``end_vertex`` for it), so a re-activation in a
        # loop can re-emit ``inactive`` later.
        self._inactivated_nodes: set[str] = set()
        # Node ids with an open STEP_STARTED awaiting its STEP_FINISHED. AG-UI's
        # verifier rejects a STEP_FINISHED whose step was never started, so when a
        # node reaches ``end_vertex`` without a preceding per-node ``build_start``
        # (which does not always fire on the v2 workflow path) we synthesize the
        # STEP_STARTED here to keep every STEP_FINISHED paired.
        self._open_steps: set[str] = set()
        # RUN_ERROR is terminal in AG-UI: once emitted, later events (the build
        # loop's trailing ``end``, a cancel, a second error) are dropped. A pause
        # still passes, because the runners detect a suspend from that frame.
        self._errored = False
        # The shared playground has no node status to show a failed component, so
        # its run closes with RUN_ERROR instead. Other callers keep RUN_FINISHED:
        # background runs record their outcome from the terminal event.
        self.fail_run_on_component_error = fail_run_on_component_error
        self._failed_vertex_error: tuple[str, str | None] | None = None

    def start(self) -> list[BaseEvent]:
        """Open the run.

        Emits ``RUN_STARTED`` and an empty node-graph ``STATE_SNAPSHOT``. The
        snapshot establishes ``/nodes`` so every later node ``STATE_DELTA`` has a
        parent to patch, regardless of which execution path drives the run.
        """
        started: list[BaseEvent] = [RunStartedEvent(run_id=self.run_id, thread_id=self.thread_id)]
        if self.expose_graph_state:
            started.append(StateSnapshotEvent(snapshot={"nodes": {}}))
        return started

    def translate(self, event_type: str, data: dict) -> list[BaseEvent]:
        """Map one ``EventManager`` event to zero or more AG-UI events."""
        if self._errored and event_type != "human_input_required":
            return []
        if event_type == "token":
            return self._translate_token(data)
        if event_type == "vertices_sorted":
            return self._translate_vertices_sorted(data)
        if event_type == "build_start":
            return self._translate_build_start(data)
        if event_type == "end_vertex":
            return self._translate_end_vertex(data)
        if event_type == "add_message":
            return self._translate_add_message(data)
        if event_type == "log":
            # Component log output is the flow's own internals, not the
            # conversation, so it rides with the rest of the graph state.
            return [CustomEvent(name="langflow.log", value=data)] if self.expose_graph_state else []
        if event_type == "warning":
            return [CustomEvent(name="langflow.warning", value=data)]
        if event_type == "remove_message":
            removed_id = str(data.get("id") or "")
            removal = CustomEvent(name="langflow.message.removed", value={"message_id": removed_id})
            if removed_id == self._open_message_id:
                return self._close_open_message(removal=removal)
            if removed_id:
                # A partial message can be retracted before its first token arrives.
                self._buffered_messages.pop(removed_id, None)
                self._emitted_text_message_ids.add(removed_id)
            return [removal]
        if event_type == "human_input_required":
            # Non-terminal: the run suspends for human input. Must precede the end/error
            # branches so it never closes the open message or emits RUN_FINISHED/RUN_ERROR.
            return [CustomEvent(name="langflow.human_input_required", value=data)]

        # Only terminal events drain all messages. Non-terminal events
        # (build_start, end_vertex, log, ...) interleave with tokens of the same
        # streamed message and must stay transparent, or the message would be
        # split into multiple START/END pairs reusing an already-ended id.
        if event_type == "end":
            events = self._drain_messages()
            if self._failed_vertex_error is not None and self.fail_run_on_component_error:
                message, code = self._failed_vertex_error
                events.append(RunErrorEvent(message=message, code=code))
                self._errored = True
                return events
            events.append(RunFinishedEvent(run_id=self.run_id, thread_id=self.thread_id))
            return events
        if event_type == "error":
            if is_non_fatal_error(data):
                message = data.get("text") or "Workflow warning"
                return [CustomEvent(name="langflow.warning", value={"message": str(message)})]
            events = self._drain_messages()
            # The ``error`` payload varies by emission path: a full ErrorMessage
            # dump carries the reason in ``text``; the minimal path sends
            # ``{"error": str}``.
            message = data.get("text") or data.get("error") or "Unknown error"
            # The terminal event drives the canvas alert. Preserve curated
            # solutions from ErrorMessage, but never include its traceback.
            parts = [str(message).strip()]
            code = None
            for block in data.get("content_blocks") or []:
                if not isinstance(block, dict):
                    continue
                for content in [block, *(block.get("contents") or [])]:
                    if not isinstance(content, dict) or content.get("type") != "error":
                        continue
                    solution = content.get("solution")
                    if isinstance(solution, str) and solution.strip() and solution.strip() not in parts:
                        parts.append(solution.strip())
                    if code is None and isinstance(content.get("code"), str):
                        code = content["code"]
            events.append(RunErrorEvent(message="\n\n".join(parts), code=code))
            self._errored = True
            return events
        return []

    def cancel(self, reason: str) -> list[BaseEvent]:
        """Close any open text lifecycle, mark the run cancelled, then finish.

        AG-UI has no cancel primitive, so a deliberate stop is surfaced as a
        namespaced CUSTOM marker (generic clients ignore it) followed by a clean
        ``RUN_FINISHED`` rather than ``RUN_ERROR``, which clients read as a
        genuine failure. After ``RUN_ERROR`` the run is already closed, so a
        cancel emits nothing.
        """
        if self._errored:
            return []
        events = self._drain_messages()
        events.append(CustomEvent(name="langflow.run.cancelled", value={"reason": reason}))
        events.append(RunFinishedEvent(run_id=self.run_id, thread_id=self.thread_id))
        return events

    def _translate_token(self, data: dict) -> list[BaseEvent]:
        """Map a ``token`` event to text-message events.

        The first token of a message opens it with ``TEXT_MESSAGE_START``.
        While a message holds the wire, tokens for other message ids (parallel
        components stream interleaved) buffer instead of closing it; the
        buffered message flushes when the open one genuinely ends. A token
        whose id was already ended via ``add_message`` is dropped: re-opening
        it would emit a second ``TEXT_MESSAGE_START`` for an id the protocol
        considers closed.
        """
        message_id = str(data.get("id") or "")
        if not message_id:
            # Without a stable id the AG-UI lifecycle (START/CONTENT/END) cannot
            # be correlated. Dropping the event is preferable to emitting a
            # malformed stream with empty message_ids.
            return []
        if message_id in self._emitted_text_message_ids:
            return []
        chunk = data.get("chunk", "")
        if self._open_message_id == message_id:
            return [TextMessageContentEvent(message_id=message_id, delta=chunk)]
        if self._open_message_id is None:
            self._open_message_id = message_id
            return [
                TextMessageStartEvent(message_id=message_id, role="assistant"),
                TextMessageContentEvent(message_id=message_id, delta=chunk),
            ]
        # Another message holds the wire: buffer this one until it is free.
        buffered = self._buffered_messages.setdefault(message_id, _BufferedMessage())
        if not buffered.complete:
            buffered.chunks.append(chunk)
        return []

    def _translate_vertices_sorted(self, data: dict) -> list[BaseEvent]:
        """Map ``vertices_sorted`` to a ``STATE_SNAPSHOT`` of the node graph.

        Seeds every node that will run with ``pending`` status so the canvas can
        render the graph before execution begins. ``to_run`` is the full run set;
        ``ids`` (the first layer only) is the fallback.
        """
        if not self.expose_graph_state:
            return []
        node_ids = data.get("to_run") or data.get("ids") or []
        snapshot = {"nodes": {node_id: {"status": "pending", "output": None} for node_id in node_ids}}
        return [StateSnapshotEvent(snapshot=snapshot)]

    def _translate_build_start(self, data: dict) -> list[BaseEvent]:
        """Map a per-node ``build_start`` to a ``STEP_STARTED`` + a running ``STATE_DELTA``.

        The graph-level ``build_start`` (the ``/build`` path) carries no ``id`` and
        is a no-op here: ``RUN_STARTED`` already signals the run beginning.
        """
        if not self.expose_graph_state:
            return []
        node_id = data.get("id")
        if not node_id:
            return []
        # The node is running again, so a later exclusion may re-emit ``inactive``.
        self._inactivated_nodes.discard(node_id)
        self._open_steps.add(node_id)
        return [
            StepStartedEvent(step_name=node_id),
            StateDeltaEvent(delta=[self._set_node(node_id, "running", None)]),
        ]

    def _translate_end_vertex(self, data: dict) -> list[BaseEvent]:
        """Map ``end_vertex`` to a ``STEP_FINISHED`` + a ``STATE_DELTA`` for status and output."""
        build_data = data.get("build_data") or {}
        if build_data.get("valid") is False and self._failed_vertex_error is None:
            self._failed_vertex_error = _vertex_error(build_data)
        if not self.expose_graph_state:
            return []
        node_id = build_data.get("id")
        if not node_id:
            return []
        status = "success" if build_data.get("valid") else "error"
        # This node just ran, so a later exclusion may re-emit ``inactive``.
        self._inactivated_nodes.discard(node_id)
        delta = [self._set_node(node_id, status, build_data.get("data"))]
        # A branch component (If-Else, Conditional Router) reports the vertices on
        # the not-taken branch in ``inactivated_vertices`` (already unioned with the
        # transitively excluded set in ``build.py``). The canvas seeds those nodes as
        # ``pending`` from ``vertices_sorted`` and never builds them, so without this
        # they stay stuck on ``pending`` instead of rendering as inactive. Mark each
        # one ``inactive`` so the frontend maps it to ``BuildStatus.INACTIVE``, but
        # only once: ``build.py`` re-reports the persisted excluded set on every
        # later ``end_vertex``, so dedupe to avoid sending the same delta repeatedly.
        # A router-excluded node also carries the router and the outputs it took,
        # so the canvas can explain the skip without inferring it from the graph.
        branch_skips = build_data.get("branch_skips") or {}
        for inactive_id in build_data.get("inactivated_vertices") or []:
            if inactive_id in self._inactivated_nodes:
                continue
            self._inactivated_nodes.add(inactive_id)
            op = self._set_node(inactive_id, "inactive", None)
            skip = branch_skips.get(inactive_id)
            if skip:
                op["value"]["skipped_by"] = skip["skipped_by"]
                op["value"]["taken_outputs"] = skip["taken_outputs"]
            delta.append(op)
        # Pair every STEP_FINISHED with a STEP_STARTED. A per-node ``build_start``
        # does not always precede ``end_vertex`` on the v2 workflow path, so without
        # this the AG-UI verifier aborts on "STEP_FINISHED for a step that was not
        # started". Synthesize the missing STEP_STARTED; otherwise consume the open one.
        events: list[BaseEvent] = []
        if node_id in self._open_steps:
            self._open_steps.discard(node_id)
        else:
            events.append(StepStartedEvent(step_name=node_id))
        events.append(StepFinishedEvent(step_name=node_id))
        events.append(StateDeltaEvent(delta=delta))
        return events

    def _translate_add_message(self, data: dict) -> list[BaseEvent]:
        """Map an ``add_message`` to text-message and tool-call events.

        ``add_message`` can fire repeatedly for one message as its content grows;
        emissions are deduplicated by message id and tool-call id.
        """
        # Why: the user's echoed input must not become an assistant TEXT_MESSAGE (renders a stray empty bubble).
        if data.get("sender") == MESSAGE_SENDER_USER:
            return []

        message_id = str(data.get("id") or "")
        events: list[BaseEvent] = []

        # Content blocks: tool_use becomes tool-call events, the Langflow-specific
        # content types become namespaced CUSTOM events. They arrive in two shapes:
        # the legacy/grouped shape nests leaves inside a group's ``contents``, while
        # the agent's flat log (the content-blocks-as-source-of-truth design) carries
        # ``tool_use`` / custom leaves at the TOP level with empty ``contents``. Handle
        # both: translate a top-level leaf by its own type, and still walk a group's
        # nested contents. ``text`` leaves are skipped here (text rides ``data["text"]``
        # below); a block is either a leaf or a group, so a leaf's empty ``contents``
        # makes the nested loop a no-op and the two paths cannot double-emit.
        #
        # ``tool_ordinal`` and ``custom_ordinal`` count only the leaves they key,
        # in traversal order, instead of reusing a leaf's raw list index — see
        # ``_translate_tool_use`` for why the raw index is unsound.
        tool_ordinal = 0
        custom_ordinal = 0
        for block in data.get("content_blocks") or []:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            if block_type == "tool_use":
                events.extend(self._translate_tool_use(message_id, tool_ordinal, block))
                tool_ordinal += 1
            elif block_type in _CUSTOM_CONTENT_TYPES:
                events.extend(self._translate_custom_content(message_id, block, custom_ordinal, block))
                custom_ordinal += 1
            for content in block.get("contents") or []:
                if not isinstance(content, dict):
                    continue
                content_type = content.get("type")
                if content_type == "tool_use":
                    events.extend(self._translate_tool_use(message_id, tool_ordinal, content))
                    tool_ordinal += 1
                elif content_type in _CUSTOM_CONTENT_TYPES:
                    events.extend(self._translate_custom_content(message_id, block, custom_ordinal, content))
                    custom_ordinal += 1

        # Message text. The agent path re-fires ``add_message`` with
        # ``properties.state == "partial"`` mid-run (tool start/end updates)
        # for a message it is still streaming; only a non-partial add_message
        # is a finalizer. ``state`` defaults to "complete", so payloads
        # without properties finalize as before.
        is_partial = (data.get("properties") or {}).get("state") == "partial"
        if message_id and message_id == self._open_message_id:
            # Finalizer of the wire-open streamed message: close it. The text
            # was already streamed token by token, so it must not be re-emitted
            # now or by any later add_message that re-fires for the same id.
            if not is_partial:
                events.extend(self._close_open_message())
        elif message_id and message_id in self._buffered_messages:
            # Finalizer for a message still waiting for the wire: record the
            # authoritative full text; the trio is emitted on promotion.
            if not is_partial:
                self._buffered_messages[message_id].final_text = (
                    data.get("text") or self._buffered_messages[message_id].text
                )
        else:
            text = data.get("text") or ""
            # Skip text-message lifecycle emission without a stable message_id;
            # tool-call events above are namespaced by block/content index so
            # they can still ride a missing id, but TEXT_MESSAGE_* cannot.
            if text and message_id and not is_partial and message_id not in self._emitted_text_message_ids:
                if self._open_message_id is None:
                    self._emitted_text_message_ids.add(message_id)
                    events.append(TextMessageStartEvent(message_id=message_id, role="assistant"))
                    events.append(TextMessageContentEvent(message_id=message_id, delta=text))
                    events.append(TextMessageEndEvent(message_id=message_id))
                else:
                    # A parallel component finished while another message holds
                    # the wire: buffer the complete message instead of opening
                    # a second text message mid-stream.
                    self._buffered_messages[message_id] = _BufferedMessage(final_text=text)
        return events

    def _translate_tool_use(self, message_id: str, tool_ordinal: int, content: dict) -> list[BaseEvent]:
        """Map one ``tool_use`` content block to tool-call lifecycle events.

        The tool-call id prefers ``content["id"]`` — a producer-stamped stable id
        (e.g. a LangChain ``tool_call_id``) — when present. Otherwise it falls back
        to ``tool_ordinal``: this call's rank among tool_use leaves encountered so
        far in the current ``content_blocks`` traversal, not its raw list index.

        The two live in separate ``:id:`` / ``:ord:`` namespaces because a message
        can mix stamped and unstamped leaves: with a shared namespace,
        ``[tool(id="1"), tool(id=None)]`` collapses onto one key and the second
        call's whole lifecycle is dropped.

        Raw list index was tried first and is unsound: ``Message.text``'s setter
        drops every ``TextContent`` block and appends one consolidated block at the
        end, which shifts every later block's absolute index whenever ``add_message``
        re-fires for a message with text ahead of its tool calls (e.g. Chat Output
        re-emitting an Agent message that already finished streaming). A shifted
        index looks like a brand-new tool call to the dedup sets below, so the whole
        START/ARGS/END/RESULT quartet re-emits with a fresh id and ~zero duration.
        The ordinal is immune to that reindexing: only ``TextContent`` blocks move,
        so tool_use leaves keep the same relative rank across re-fires.
        """
        content_id = content.get("id")
        tool_call_id = f"{message_id}:tool:id:{content_id}" if content_id else f"{message_id}:tool:ord:{tool_ordinal}"
        events: list[BaseEvent] = []

        if tool_call_id not in self._started_tool_calls:
            self._started_tool_calls.add(tool_call_id)
            tool_input = content.get("tool_input")
            if tool_input is None:
                tool_input = content.get("input")
            events.append(
                ToolCallStartEvent(
                    tool_call_id=tool_call_id,
                    tool_call_name=content.get("name") or "tool",
                    parent_message_id=message_id,
                )
            )
            events.append(ToolCallArgsEvent(tool_call_id=tool_call_id, delta=json.dumps(tool_input)))
            events.append(ToolCallEndEvent(tool_call_id=tool_call_id))

        if tool_call_id not in self._resulted_tool_calls:
            error = content.get("error")
            result = error if error is not None else content.get("output")
            if result is not None:
                self._resulted_tool_calls.add(tool_call_id)
                events.append(
                    ToolCallResultEvent(
                        message_id=message_id,
                        tool_call_id=tool_call_id,
                        content=result if isinstance(result, str) else json.dumps(result),
                    )
                )
        return events

    def _translate_custom_content(
        self, message_id: str, block: dict, custom_ordinal: int, content: dict
    ) -> list[BaseEvent]:
        """Map a Langflow-specific content block to a namespaced CUSTOM event.

        Deduplicated by content state: a re-fired ``add_message`` whose block is
        unchanged emits nothing, but an in-place update to the block re-emits.

        The key prefers ``content["id"]`` and otherwise falls back to
        ``custom_ordinal`` — this block's rank among custom-content leaves in the
        current traversal — for the same reason ``_translate_tool_use`` avoids raw
        list indices: ``Message.text``'s setter reindexes ``content_blocks``, and a
        shifted index reads as an unseen block, re-emitting a CUSTOM event that
        consumers already have. The ``:id:`` / ``:ord:`` namespaces are kept apart
        for the same reason as there: a stamped and an unstamped block sharing one
        key would overwrite each other's fingerprint and re-emit on every re-fire.
        """
        content_id = content.get("id")
        key = f"{message_id}:content:id:{content_id}" if content_id else f"{message_id}:content:ord:{custom_ordinal}"
        fingerprint = json.dumps(content, sort_keys=True, default=str)
        if self._emitted_content_state.get(key) == fingerprint:
            return []
        self._emitted_content_state[key] = fingerprint
        return [
            CustomEvent(
                name=f"langflow.content.{content['type']}",
                value={"message_id": message_id, "block_title": block.get("title"), "content": content},
            )
        ]

    @staticmethod
    def _set_node(node_id: str, status: str, output: object) -> dict:
        """Build the RFC 6902 op that writes a node's state.

        ``add`` on ``/nodes/{id}`` is create-or-replace: it applies whether or not
        the node was pre-seeded by a ``vertices_sorted`` snapshot, so the
        translator does not depend on event ordering across execution paths.
        """
        return {"op": "add", "path": f"/nodes/{node_id}", "value": {"status": status, "output": output}}

    def _close_open_message(self, *, removal: CustomEvent | None = None) -> list[BaseEvent]:
        """Emit ``TEXT_MESSAGE_END`` for the open message and free the wire.

        The closed id is recorded in ``_emitted_text_message_ids`` so a later
        token cannot re-open it and emit a second ``TEXT_MESSAGE_START`` for
        an id the protocol already considers closed. With the wire free, the
        next buffered parallel message (if any) is promoted onto it.
        """
        if self._open_message_id is None:
            return []
        closed_id = self._open_message_id
        self._emitted_text_message_ids.add(closed_id)
        self._open_message_id = None
        events: list[BaseEvent] = [TextMessageEndEvent(message_id=closed_id)]
        if removal is not None:
            events.append(removal)
        events.extend(self._promote_next_buffered())
        return events

    def _promote_next_buffered(self) -> list[BaseEvent]:
        """Move buffered parallel messages onto the freed wire, in arrival order.

        Already-complete messages emit their full START/CONTENT/END trio and the
        promotion continues; the first still-streaming message replays its
        buffered chunks, takes the wire, and stays open for its live tokens.
        """
        events: list[BaseEvent] = []
        while self._buffered_messages and self._open_message_id is None:
            message_id, buffered = next(iter(self._buffered_messages.items()))
            del self._buffered_messages[message_id]
            if message_id in self._emitted_text_message_ids:
                continue
            text = buffered.text
            if buffered.complete:
                self._emitted_text_message_ids.add(message_id)
                if text:
                    events.append(TextMessageStartEvent(message_id=message_id, role="assistant"))
                    events.append(TextMessageContentEvent(message_id=message_id, delta=text))
                    events.append(TextMessageEndEvent(message_id=message_id))
                continue
            self._open_message_id = message_id
            events.append(TextMessageStartEvent(message_id=message_id, role="assistant"))
            if text:
                events.append(TextMessageContentEvent(message_id=message_id, delta=text))
        return events

    def _drain_messages(self) -> list[BaseEvent]:
        """Close the open message and flush every buffered one (run boundary).

        At ``end``/``error`` nothing else will free the wire, so buffered
        parallel messages flush now — each promoted, emitted, and closed —
        rather than being silently lost.
        """
        events = self._close_open_message()
        while self._open_message_id is not None:
            events.extend(self._close_open_message())
        return events
