"""Unit tests for the AG-UI translator.

The translator consumes Langflow ``EventManager`` events and emits AG-UI
protocol events. These tests feed real ``EventManager`` event payloads and
assert on the emitted AG-UI event objects. No mocks: the translator is a pure,
stateful transformation with no I/O.
"""

from __future__ import annotations

import pytest
from ag_ui.core import (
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
from lfx.schema.content_types import ContentBlock, JSONContent, TextContent, ToolContent
from lfx.schema.message import Message
from lfx.workflow.agui_translator import AGUITranslator


def _fire_add_message(translator: AGUITranslator, message: Message, message_id: str) -> list:
    """Feed a real ``Message`` the way ``_send_message_event`` does."""
    data = message.model_dump()
    data["id"] = message_id
    return translator.translate("add_message", data)


def test_run_lifecycle_emits_started_and_finished():
    t = AGUITranslator(run_id="r1", thread_id="t1")

    started = t.start()
    ended = t.translate("end", {})

    assert isinstance(started[0], RunStartedEvent)
    assert started[0].run_id == "r1"
    assert started[0].thread_id == "t1"
    assert isinstance(ended[0], RunFinishedEvent)
    assert ended[0].run_id == "r1"
    assert ended[0].thread_id == "t1"


def test_error_emits_run_error():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate("error", {"error": "boom"})

    assert isinstance(out[0], RunErrorEvent)
    assert "boom" in out[0].message


def test_error_reads_text_from_error_message_payload():
    """``error`` can carry a full ErrorMessage dump whose reason is in ``text``."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate("error", {"text": "component blew up", "category": "error"})

    assert isinstance(out[0], RunErrorEvent)
    assert "component blew up" in out[0].message


@pytest.mark.parametrize("flat_error", [False, True], ids=["nested", "flat"])
def test_integration_error_preserves_hint_and_code_without_traceback(flat_error):
    """Both supported content-block shapes preserve safe guidance in RUN_ERROR."""
    from lfx.integrations import AuthExpiredError
    from lfx.schema.message import ErrorMessage

    error = AuthExpiredError(provider="google")
    message = ErrorMessage(exception=error)
    payload = message.model_dump()
    payload["content_blocks"][1]["contents"][0]["traceback"] = "private traceback"
    if flat_error:
        payload["content_blocks"] = [payload["content_blocks"][1]["contents"][0]]

    event = AGUITranslator(run_id="r1", thread_id="t1").translate("error", payload)[0]

    assert isinstance(event, RunErrorEvent)
    assert error.safe_message in event.message
    assert error.hint in event.message
    assert event.code == error.code
    assert "private traceback" not in event.message


def test_error_deduplicates_solutions_and_ignores_other_content():
    payload = {
        "text": "Failure",
        "content_blocks": [
            None,
            "not a content block",
            {"type": "text", "solution": "Not an error hint"},
            {"type": "error", "solution": " Retry later. "},
            {
                "contents": [
                    {"type": "error", "solution": "Retry later."},
                    {"type": "error", "solution": "Retry later."},
                    {"type": "text", "solution": "Not an error hint"},
                ]
            },
        ],
    }
    event = AGUITranslator(run_id="r1", thread_id="t1").translate("error", payload)[0]
    assert event.message == "Failure\n\nRetry later."
    assert event.code is None


def test_token_sequence_emits_start_contents_then_end_on_boundary():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    first = t.translate("token", {"chunk": "Hel", "id": "m1"})
    second = t.translate("token", {"chunk": "lo", "id": "m1"})
    ended = t.translate("end", {})

    # First token opens the message and carries its delta.
    assert isinstance(first[0], TextMessageStartEvent)
    assert first[0].message_id == "m1"
    assert isinstance(first[1], TextMessageContentEvent)
    assert first[1].message_id == "m1"
    assert first[1].delta == "Hel"

    # Subsequent tokens are content only, same message id.
    assert len(second) == 1
    assert isinstance(second[0], TextMessageContentEvent)
    assert second[0].message_id == "m1"
    assert second[0].delta == "lo"

    # The end boundary closes the open message before finishing the run.
    assert isinstance(ended[0], TextMessageEndEvent)
    assert ended[0].message_id == "m1"
    assert isinstance(ended[1], RunFinishedEvent)


def test_token_for_second_message_is_buffered_until_first_closes():
    """A token for a different message id must not close the streaming one.

    Parallel components stream tokens for different message ids interleaved.
    Closing the open message on the first foreign token burned its id, so all
    its later tokens were dropped. Instead the foreign message buffers until
    the open one genuinely ends (its ``add_message`` finalizer), then flushes.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    t.translate("token", {"chunk": "a", "id": "m1"})
    buffered = t.translate("token", {"chunk": "b", "id": "m2"})

    # m2 buffers silently; m1 stays open.
    assert buffered == []

    # m1 keeps streaming: its tokens still flow.
    more = t.translate("token", {"chunk": "a2", "id": "m1"})
    assert len(more) == 1
    assert isinstance(more[0], TextMessageContentEvent)
    assert more[0].message_id == "m1"

    # m1's finalizer closes it and promotes m2 with its buffered content.
    out = t.translate("add_message", {"id": "m1", "text": "aa2"})
    assert isinstance(out[0], TextMessageEndEvent)
    assert out[0].message_id == "m1"
    assert isinstance(out[1], TextMessageStartEvent)
    assert out[1].message_id == "m2"
    assert isinstance(out[2], TextMessageContentEvent)
    assert out[2].message_id == "m2"
    assert out[2].delta == "b"


def test_error_boundary_closes_open_text_message():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    t.translate("token", {"chunk": "partial", "id": "m1"})
    out = t.translate("error", {"error": "boom"})

    assert isinstance(out[0], TextMessageEndEvent)
    assert out[0].message_id == "m1"
    assert isinstance(out[1], RunErrorEvent)


def test_interleaved_non_terminal_event_does_not_split_open_message():
    """A non-terminal event between tokens must not close the streamed message.

    Langflow's agent streams one message id for its whole response while other
    events (build_start, add_message for other messages, log) interleave. Closing
    the message on those would split it into two START/END pairs reusing an
    already-ended id, which is malformed AG-UI.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    t.translate("token", {"chunk": "Hel", "id": "m1"})
    interleaved = t.translate("build_start", {"id": "node-x"})
    more = t.translate("token", {"chunk": "lo", "id": "m1"})

    # The interleaved non-terminal event must not close the open message.
    assert all(not isinstance(e, TextMessageEndEvent) for e in interleaved)
    # The continuing token must not re-open an already-open message.
    assert all(not isinstance(e, TextMessageStartEvent) for e in more)
    assert isinstance(more[0], TextMessageContentEvent)
    assert more[0].message_id == "m1"
    assert more[0].delta == "lo"


def test_token_for_already_ended_message_id_is_dropped():
    """A ``token`` arriving after ``add_message`` ended that id must not re-open it.

    Some Langflow agents fire ``add_message`` with the final text first, which
    emits START/CONTENT/END for the id and records it in
    ``_emitted_text_message_ids``. Late tokens for the same id used to emit a
    fresh ``TextMessageStartEvent`` for an already-ended message id, which is
    malformed AG-UI. The translator must drop those tokens silently.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    # add_message emits START/CONTENT/END for m1 and records m1 as emitted.
    add_message_events = t.translate("add_message", {"id": "m1", "text": "hello", "sender": "AI"})
    assert any(isinstance(e, TextMessageEndEvent) for e in add_message_events)

    # A late token for the same id must not re-open the ended message.
    late = t.translate("token", {"chunk": "x", "id": "m1"})

    assert all(not isinstance(e, TextMessageStartEvent) for e in late), (
        f"Late token re-opened an already-ended message id; emitted: {late}"
    )


def test_parallel_interleaved_tokens_preserve_all_content():
    """Two components streaming in parallel must not lose either stream.

    Reproduces the reported parallel-components drop: with a single-slot
    tracker, START(m2), CONTENT(m2), START(m3) burned m2, so CONTENT(m2)
    was dropped and m2's remaining text never reached the client. With
    buffering, m2 holds the wire until it genuinely ends; m3's tokens
    buffer and flush afterwards. Nothing is dropped, and the wire carries
    at most one open text message at a time.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    sequence = [
        ("token", {"chunk": "Result ", "id": "m2"}),
        ("token", {"chunk": "Side ", "id": "m3"}),
        ("token", {"chunk": "for X", "id": "m2"}),
        ("token", {"chunk": "for Y", "id": "m3"}),
        ("add_message", {"id": "m2", "text": "Result for X"}),
        ("add_message", {"id": "m3", "text": "Side for Y"}),
        ("end", {}),
    ]

    out = _run_sequence(t, sequence)

    _assert_well_formed(out)
    text_by_message: dict[str, str] = {}
    for event in out:
        if isinstance(event, TextMessageContentEvent):
            text_by_message[event.message_id] = text_by_message.get(event.message_id, "") + event.delta
    assert text_by_message["m2"] == "Result for X"
    assert text_by_message["m3"] == "Side for Y"


def test_add_message_for_other_message_while_streaming_is_buffered():
    """A complete message landing mid-stream must not interleave its trio.

    A parallel non-streaming component can finish (add_message with full
    text) while another component holds the wire with an open streamed
    message. Emitting START/CONTENT/END for the finished one immediately
    would open a second text message mid-stream; instead it buffers and
    flushes when the open message closes.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    t.translate("token", {"chunk": "streaming...", "id": "m1"})
    parallel_done = t.translate("add_message", {"id": "m9", "text": "finished early"})
    assert all(
        not isinstance(e, (TextMessageStartEvent, TextMessageContentEvent, TextMessageEndEvent)) for e in parallel_done
    ), f"buffered message leaked text events mid-stream: {parallel_done}"

    out = t.translate("add_message", {"id": "m1", "text": "streaming..."})
    assert [type(e) for e in out] == [
        TextMessageEndEvent,
        TextMessageStartEvent,
        TextMessageContentEvent,
        TextMessageEndEvent,
    ]
    assert out[0].message_id == "m1"
    assert out[1].message_id == "m9"
    assert out[2].delta == "finished early"


def test_end_drains_buffered_messages_before_run_finished():
    """A run ending while messages are still buffered must flush them all."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    t.translate("token", {"chunk": "open", "id": "m1"})
    t.translate("token", {"chunk": "waiting", "id": "m2"})
    out = t.translate("end", {})

    assert isinstance(out[-1], RunFinishedEvent)
    m2_content = [e for e in out if isinstance(e, TextMessageContentEvent) and e.message_id == "m2"]
    assert len(m2_content) == 1
    assert m2_content[0].delta == "waiting"
    ends = [e.message_id for e in out if isinstance(e, TextMessageEndEvent)]
    assert ends == ["m1", "m2"]


def test_error_drains_buffered_messages_before_run_error():
    """A run erroring while messages are still buffered must flush them all."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    sequence = [
        ("token", {"chunk": "open", "id": "m1"}),
        ("token", {"chunk": "first waiting", "id": "m2"}),
        ("token", {"chunk": "second waiting", "id": "m3"}),
        ("error", {"error": "boom"}),
    ]

    out = _run_sequence(t, sequence)

    _assert_well_formed(out)
    assert isinstance(out[-1], RunErrorEvent)
    ends = [e.message_id for e in out if isinstance(e, TextMessageEndEvent)]
    assert ends == ["m1", "m2", "m3"]
    deltas = {e.message_id: e.delta for e in out if isinstance(e, TextMessageContentEvent)}
    assert deltas["m2"] == "first waiting"
    assert deltas["m3"] == "second waiting"


def test_partial_add_message_before_token_does_not_burn_streamed_text_id():
    """A partial snapshot before token streaming must not complete the id."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    partial = t.translate("add_message", {"id": "m1", "text": "Hel", "properties": {"state": "partial"}})
    first = t.translate("token", {"id": "m1", "chunk": "Hel"})
    second = t.translate("token", {"id": "m1", "chunk": "lo"})
    finalizer = t.translate("add_message", {"id": "m1", "text": "Hello", "properties": {"state": "complete"}})

    text_lifecycle_types = (TextMessageStartEvent, TextMessageContentEvent, TextMessageEndEvent)
    assert all(not isinstance(e, text_lifecycle_types) for e in partial)
    assert [type(e) for e in first] == [TextMessageStartEvent, TextMessageContentEvent]
    assert first[1].delta == "Hel"
    assert len(second) == 1
    assert isinstance(second[0], TextMessageContentEvent)
    assert second[0].delta == "lo"
    assert [type(e) for e in finalizer] == [TextMessageEndEvent]


def test_partial_add_message_does_not_finalize_open_message():
    """A partial ``add_message`` re-fire must not close the streaming message.

    The agent path re-fires ``add_message`` with ``properties.state ==
    "partial"`` mid-run (tool start/end updates) for the message it is still
    streaming. Treating that as the finalizer closed and tombstoned the id,
    so the post-tool answer tokens were dropped.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    t.translate("token", {"chunk": "pre-tool ", "id": "m1"})
    partial = t.translate("add_message", {"id": "m1", "text": "pre-tool ", "properties": {"state": "partial"}})
    assert all(not isinstance(e, TextMessageEndEvent) for e in partial), (
        f"partial add_message closed the open message: {partial}"
    )

    post_tool = t.translate("token", {"chunk": "answer", "id": "m1"})
    assert len(post_tool) == 1
    assert isinstance(post_tool[0], TextMessageContentEvent)
    assert post_tool[0].delta == "answer"

    out = t.translate("add_message", {"id": "m1", "text": "pre-tool answer", "properties": {"state": "complete"}})
    assert any(isinstance(e, TextMessageEndEvent) and e.message_id == "m1" for e in out)


def test_partial_add_message_does_not_finalize_buffered_message():
    """A partial re-fire for a buffered parallel message must not complete it.

    A parallel tool-using agent streams pre-tool text (buffered while another
    message holds the wire), then re-fires a partial ``add_message`` at the
    tool boundary. Finalizing the buffer there froze it: the post-tool tokens
    were ignored and the promoted message lost everything after the tool call.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    t.translate("token", {"chunk": "wire-holder", "id": "m1"})
    t.translate("token", {"chunk": "pre-tool ", "id": "m2"})
    t.translate("add_message", {"id": "m2", "text": "pre-tool ", "properties": {"state": "partial"}})
    t.translate("token", {"chunk": "post-tool", "id": "m2"})
    t.translate("add_message", {"id": "m1", "text": "wire-holder", "properties": {"state": "complete"}})
    t.translate("add_message", {"id": "m2", "text": "pre-tool post-tool", "properties": {"state": "complete"}})
    out = t.translate("end", {})

    events: list = []
    t2 = AGUITranslator(run_id="r2", thread_id="t2")
    # Re-run the same sequence through _run_sequence for a full-stream check.
    events = _run_sequence(
        t2,
        [
            ("token", {"chunk": "wire-holder", "id": "m1"}),
            ("token", {"chunk": "pre-tool ", "id": "m2"}),
            ("add_message", {"id": "m2", "text": "pre-tool ", "properties": {"state": "partial"}}),
            ("token", {"chunk": "post-tool", "id": "m2"}),
            ("add_message", {"id": "m1", "text": "wire-holder", "properties": {"state": "complete"}}),
            ("add_message", {"id": "m2", "text": "pre-tool post-tool", "properties": {"state": "complete"}}),
            ("end", {}),
        ],
    )
    _assert_well_formed(events)
    m2_text = "".join(e.delta for e in events if isinstance(e, TextMessageContentEvent) and e.message_id == "m2")
    assert m2_text == "pre-tool post-tool"
    assert isinstance(out[-1], RunFinishedEvent)


def test_remove_message_purges_buffered_message():
    """A removed message must not flush its buffered text later.

    The agent error path fires ``remove_message`` for its partial message.
    If that message was buffered (a parallel component held the wire), the
    buffer must be discarded — flushing it later would deliver text the
    backend explicitly retracted.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    t.translate("token", {"chunk": "wire-holder", "id": "m1"})
    t.translate("token", {"chunk": "doomed text", "id": "m2"})
    removed = t.translate("remove_message", {"id": "m2"})
    assert any(isinstance(e, CustomEvent) and e.name == "langflow.message.removed" for e in removed)

    out = t.translate("add_message", {"id": "m1", "text": "wire-holder"})
    out.extend(t.translate("end", {}))

    m2_events = [
        e
        for e in out
        if isinstance(e, (TextMessageStartEvent, TextMessageContentEvent, TextMessageEndEvent)) and e.message_id == "m2"
    ]
    assert m2_events == [], f"removed message's buffered text leaked: {m2_events}"


def test_remove_open_message_closes_it_and_releases_parallel_text():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    out = t.start()
    out.extend(t.translate("token", {"id": "m1", "chunk": "partial"}))
    assert t.translate("token", {"id": "m2", "chunk": "kept"}) == []

    removed = t.translate("remove_message", {"id": "m1"})
    assert removed == [
        TextMessageEndEvent(message_id="m1"),
        CustomEvent(name="langflow.message.removed", value={"message_id": "m1"}),
        TextMessageStartEvent(message_id="m2", role="assistant"),
        TextMessageContentEvent(message_id="m2", delta="kept"),
    ]
    assert t.translate("token", {"id": "m1", "chunk": "late"}) == []
    assert t.translate("add_message", {"id": "m1", "text": "partial late"}) == []
    out.extend(removed)
    out.extend(t.translate("token", {"id": "m2", "chunk": " streaming"}))
    out.extend(t.translate("end", {}))
    _assert_well_formed(out)


def test_remove_message_before_first_token_suppresses_late_text():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()
    t.translate("remove_message", {"id": "m1"})

    assert t.translate("token", {"id": "m1", "chunk": "late"}) == []
    assert t.translate("add_message", {"id": "m1", "text": "late"}) == []


def test_vertices_sorted_emits_state_snapshot_of_all_nodes():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate("vertices_sorted", {"ids": ["a"], "to_run": ["a", "b", "c"]})

    assert len(out) == 1
    assert isinstance(out[0], StateSnapshotEvent)
    nodes = out[0].snapshot["nodes"]
    # The snapshot covers the full run set (to_run), not just the first layer.
    assert set(nodes) == {"a", "b", "c"}
    for node in nodes.values():
        assert node["status"] == "pending"
        assert node["output"] is None


def test_vertices_sorted_falls_back_to_ids_when_to_run_absent():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate("vertices_sorted", {"ids": ["a", "b"]})

    assert isinstance(out[0], StateSnapshotEvent)
    assert set(out[0].snapshot["nodes"]) == {"a", "b"}


def test_start_establishes_empty_node_state():
    """start() must seed the state container so later node deltas always apply."""
    t = AGUITranslator(run_id="r1", thread_id="t1")

    started = t.start()

    assert isinstance(started[0], RunStartedEvent)
    snapshots = [e for e in started if isinstance(e, StateSnapshotEvent)]
    assert snapshots
    assert snapshots[0].snapshot == {"nodes": {}}


def test_build_start_for_node_emits_step_started_and_running_delta():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate("build_start", {"id": "node-x"})

    assert isinstance(out[0], StepStartedEvent)
    assert out[0].step_name == "node-x"
    assert isinstance(out[1], StateDeltaEvent)
    op = out[1].delta[0]
    assert op["op"] == "add"
    assert op["path"] == "/nodes/node-x"
    assert op["value"] == {"status": "running", "output": None}


def test_graph_level_build_start_with_no_id_is_noop():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    # The graph-level build_start (the /build path) carries no node id;
    # RUN_STARTED already signals the run beginning.
    assert t.translate("build_start", {}) == []


def test_end_vertex_success_emits_step_finished_and_state_delta():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate(
        "end_vertex",
        {"build_data": {"id": "node-x", "valid": True, "data": {"outputs": {"out": "hello"}}}},
    )

    finished = [e for e in out if isinstance(e, StepFinishedEvent)]
    assert finished
    assert finished[0].step_name == "node-x"
    assert isinstance(out[-1], StateDeltaEvent)
    op = out[-1].delta[0]
    assert op["op"] == "add"
    assert op["path"] == "/nodes/node-x"
    assert op["value"] == {"status": "success", "output": {"outputs": {"out": "hello"}}}


def test_end_vertex_failure_sets_error_status():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate("end_vertex", {"build_data": {"id": "node-x", "valid": False, "data": None}})

    op = out[-1].delta[0]
    assert op["value"]["status"] == "error"


def test_end_vertex_marks_inactivated_vertices_inactive():
    """A branch component's not-taken vertices must be marked ``inactive``.

    Without this the canvas leaves them on the ``pending`` status seeded by
    ``vertices_sorted`` (they are skipped, so no build_start/end_vertex follows),
    and the frontend never renders the inactive/skipped state for conditional
    routing (If-Else, Conditional Router).
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate(
        "end_vertex",
        {
            "build_data": {
                "id": "branch",
                "valid": True,
                "data": None,
                "inactivated_vertices": ["node-a", "node-b"],
            }
        },
    )

    ops = out[-1].delta
    assert ops[0]["path"] == "/nodes/branch"
    assert ops[0]["value"]["status"] == "success"
    inactive = {op["path"]: op["value"]["status"] for op in ops[1:]}
    assert inactive == {
        "/nodes/node-a": "inactive",
        "/nodes/node-b": "inactive",
    }


def test_inactivated_vertex_is_emitted_once_across_end_vertices():
    """``build.py`` keeps reporting the persisted excluded set on later end_vertex.

    The translator must emit each node's ``inactive`` delta only once so the first
    run of the feature doesn't put the same redundant op on the wire repeatedly.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    first = t.translate(
        "end_vertex",
        {"build_data": {"id": "router", "valid": True, "data": None, "inactivated_vertices": ["node-b"]}},
    )
    # The next vertex still carries node-b in the persisted excluded set.
    second = t.translate(
        "end_vertex",
        {"build_data": {"id": "node-a", "valid": True, "data": None, "inactivated_vertices": ["node-b"]}},
    )

    def inactive_paths(out):
        return [op["path"] for op in out[-1].delta if op["value"]["status"] == "inactive"]

    assert inactive_paths(first) == ["/nodes/node-b"]
    assert inactive_paths(second) == []  # already emitted, not repeated


def test_reactivated_vertex_can_emit_inactive_again():
    """A vertex that runs after being excluded (loop re-activation) may go inactive again."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    excluded = t.translate(
        "end_vertex",
        {"build_data": {"id": "router", "valid": True, "data": None, "inactivated_vertices": ["node-b"]}},
    )
    assert [op["path"] for op in excluded[-1].delta if op["value"]["status"] == "inactive"] == ["/nodes/node-b"]

    # node-b actually runs on a later pass, then gets excluded again.
    t.translate("build_start", {"id": "node-b"})
    again = t.translate(
        "end_vertex",
        {"build_data": {"id": "router", "valid": True, "data": None, "inactivated_vertices": ["node-b"]}},
    )
    assert [op["path"] for op in again[-1].delta if op["value"]["status"] == "inactive"] == ["/nodes/node-b"]


def test_node_state_deltas_use_add_so_they_apply_without_vertices_sorted():
    """build_start/end_vertex must not depend on vertices_sorted seeding the node.

    Per-node build events and vertices_sorted come from different Langflow
    execution paths that do not co-occur. start() establishes ``/nodes`` and node
    deltas use ``add`` on ``/nodes/{id}`` (create-or-replace), so the JSON Patch
    applies cleanly whether or not a STATE_SNAPSHOT seeded the node first.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()  # no vertices_sorted in this path

    build = t.translate("build_start", {"id": "node-x"})
    end = t.translate("end_vertex", {"build_data": {"id": "node-x", "valid": True, "data": "ok"}})

    for events in (build, end):
        delta = next(e for e in events if isinstance(e, StateDeltaEvent))
        op = delta.delta[0]
        assert op["op"] == "add"
        assert op["path"] == "/nodes/node-x"


def test_end_vertex_does_not_close_open_text_message():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    t.translate("token", {"chunk": "Hel", "id": "m1"})
    t.translate("end_vertex", {"build_data": {"id": "node-x", "valid": True, "data": {}}})
    more = t.translate("token", {"chunk": "lo", "id": "m1"})

    assert all(not isinstance(e, TextMessageStartEvent) for e in more)
    assert isinstance(more[0], TextMessageContentEvent)
    assert more[0].message_id == "m1"


def test_token_without_message_id_is_dropped():
    """Token events with missing ``id`` cannot drive the AG-UI lifecycle.

    A TextMessageStart/Content/End triple requires a stable id to correlate
    chunks. Emitting events with ``message_id=""`` produces malformed
    streams that some AG-UI clients reject; drop the event instead.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    no_id = t.translate("token", {"chunk": "hello"})
    none_id = t.translate("token", {"chunk": "hello", "id": None})
    empty_id = t.translate("token", {"chunk": "hello", "id": ""})

    assert no_id == []
    assert none_id == []
    assert empty_id == []


def test_add_message_without_message_id_skips_text_lifecycle():
    """``add_message`` without an id must not emit TextMessage* events.

    Tool-call sub-events can still ride a missing id (they namespace by
    block/content index), but the text lifecycle needs a stable id.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate("add_message", {"text": "hello"})

    assert all(not isinstance(e, TextMessageStartEvent) for e in out)
    assert all(not isinstance(e, TextMessageContentEvent) for e in out)
    assert all(not isinstance(e, TextMessageEndEvent) for e in out)


def test_add_message_plain_text_emits_a_text_message():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate("add_message", {"id": "m1", "text": "The weather is sunny."})

    assert isinstance(out[0], TextMessageStartEvent)
    assert out[0].message_id == "m1"
    assert isinstance(out[1], TextMessageContentEvent)
    assert out[1].delta == "The weather is sunny."
    assert isinstance(out[2], TextMessageEndEvent)
    assert out[2].message_id == "m1"


def test_add_message_finalizing_a_streamed_message_does_not_duplicate_text():
    """A streamed message's add_message finalizer only closes it, never re-emits text."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    t.translate("token", {"chunk": "The weather ", "id": "m1"})
    t.translate("token", {"chunk": "is sunny.", "id": "m1"})
    out = t.translate("add_message", {"id": "m1", "text": "The weather is sunny."})

    assert all(not isinstance(e, TextMessageStartEvent) for e in out)
    assert all(not isinstance(e, TextMessageContentEvent) for e in out)
    assert isinstance(out[0], TextMessageEndEvent)
    assert out[0].message_id == "m1"


def test_add_message_tool_use_emits_tool_call_lifecycle():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate(
        "add_message",
        {
            "id": "m1",
            "text": "",
            "content_blocks": [
                {
                    "title": "Agent Steps",
                    "contents": [
                        {
                            "type": "tool_use",
                            "name": "search",
                            "tool_input": {"query": "weather"},
                            "output": "sunny",
                            "error": None,
                        }
                    ],
                }
            ],
        },
    )

    starts = [e for e in out if isinstance(e, ToolCallStartEvent)]
    args = [e for e in out if isinstance(e, ToolCallArgsEvent)]
    ends = [e for e in out if isinstance(e, ToolCallEndEvent)]
    results = [e for e in out if isinstance(e, ToolCallResultEvent)]
    assert len(starts) == 1
    assert starts[0].tool_call_name == "search"
    assert starts[0].parent_message_id == "m1"
    assert len(args) == 1
    assert "weather" in args[0].delta
    assert len(ends) == 1
    assert len(results) == 1
    assert "sunny" in results[0].content
    # The four events share one tool_call_id.
    assert {starts[0].tool_call_id, args[0].tool_call_id, ends[0].tool_call_id, results[0].tool_call_id} == {
        starts[0].tool_call_id
    }


def test_add_message_flat_tool_use_emits_tool_call_lifecycle():
    """The agent's flat content_blocks log carries tool_use at the TOP level.

    The content-blocks-as-source-of-truth agent emits an interleaved flat log
    (top-level TextContent + ToolContent, no wrapping "Agent Steps" group). The
    translator must surface those top-level tool_use leaves as tool-call events,
    not only ones nested inside a group's ``contents``.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate(
        "add_message",
        {
            "id": "m1",
            "text": "",
            "content_blocks": [
                {"type": "text", "contents": [], "text": "let me search"},
                {
                    "type": "tool_use",
                    "contents": [],
                    "name": "search",
                    "tool_input": {"query": "weather"},
                    "output": "sunny",
                    "error": None,
                },
            ],
        },
    )

    starts = [e for e in out if isinstance(e, ToolCallStartEvent)]
    args = [e for e in out if isinstance(e, ToolCallArgsEvent)]
    ends = [e for e in out if isinstance(e, ToolCallEndEvent)]
    results = [e for e in out if isinstance(e, ToolCallResultEvent)]
    assert len(starts) == 1
    assert starts[0].tool_call_name == "search"
    assert starts[0].parent_message_id == "m1"
    assert len(args) == 1
    assert "weather" in args[0].delta
    assert len(ends) == 1
    assert len(results) == 1
    assert "sunny" in results[0].content


def test_repeated_add_message_does_not_re_emit_flat_tool_call():
    """A re-fired add_message for the same flat message must not double-emit.

    ``add_message`` re-fires as the append-only content_blocks grow; the
    top-level tool_use leaf keeps its index, so its tool-call id is stable and
    must be emitted exactly once.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()
    data = {
        "id": "m1",
        "text": "",
        "content_blocks": [
            {
                "type": "tool_use",
                "contents": [],
                "name": "search",
                "tool_input": {"q": "x"},
                "output": "done",
                "error": None,
            }
        ],
    }
    first = t.translate("add_message", data)
    second = t.translate("add_message", data)
    assert len([e for e in first if isinstance(e, ToolCallStartEvent)]) == 1
    assert len([e for e in second if isinstance(e, ToolCallStartEvent)]) == 0


def test_repeated_add_message_after_text_consolidation_does_not_duplicate_tool_call():
    """A tool call must not re-emit under a new id when a later add_message reindexes content_blocks.

    Reproduces the reported AG-UI duplication bug: ``ChatOutput.message_response()``
    sets ``message.text`` on an already-streamed Agent message, and ``Message.text``'s
    setter drops the message's ``TextContent`` blocks and appends one consolidated
    block at the end. When narration text precedes a tool call, that shifts the
    tool_use block's absolute list index between the two ``add_message`` firings. A
    position-derived tool-call id treated the shifted block as a brand-new call and
    re-emitted its whole START/ARGS/END/RESULT quartet under a fresh id, with the
    same tool name/input/output and near-zero duration.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    # First firing: narration text precedes the tool call, so the tool_use leaf
    # sits at absolute index 1.
    first = t.translate(
        "add_message",
        {
            "id": "m1",
            "text": "",
            "properties": {"state": "partial"},
            "content_blocks": [
                {"type": "text", "contents": [], "text": "Let me check that..."},
                {
                    "type": "tool_use",
                    "contents": [],
                    "name": "search",
                    "tool_input": {"q": "weather"},
                    "output": "sunny",
                    "error": None,
                },
            ],
        },
    )

    # Second firing simulates ``Message.text``'s setter: the TextContent block is
    # dropped and a consolidated one appended at the end, shifting the tool_use
    # leaf's absolute index from 1 to 0. Same message id, same tool call.
    second = t.translate(
        "add_message",
        {
            "id": "m1",
            "text": "Let me check that...",
            "properties": {"state": "complete"},
            "content_blocks": [
                {
                    "type": "tool_use",
                    "contents": [],
                    "name": "search",
                    "tool_input": {"q": "weather"},
                    "output": "sunny",
                    "error": None,
                },
                {"type": "text", "contents": [], "text": "Let me check that..."},
            ],
        },
    )

    def _tool_events(events):
        return {
            event_type: [e for e in events if isinstance(e, event_type)]
            for event_type in (ToolCallStartEvent, ToolCallArgsEvent, ToolCallEndEvent, ToolCallResultEvent)
        }

    first_tool_events = _tool_events(first)
    second_tool_events = _tool_events(second)

    # The first firing emits exactly one full START/ARGS/END/RESULT quartet.
    for event_type, events in first_tool_events.items():
        assert len(events) == 1, f"expected exactly one {event_type.__name__} on first firing, got {events}"

    # The second firing must re-emit nothing: same tool call, same id, already
    # started and resolved — not a new quartet under a shifted id.
    for event_type, events in second_tool_events.items():
        assert events == [], f"tool call re-emitted {event_type.__name__} after content_blocks reindexing: {events}"


def test_tool_use_error_is_reported_via_tool_call_result():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate(
        "add_message",
        {
            "id": "m1",
            "content_blocks": [
                {
                    "title": "Agent Steps",
                    "contents": [
                        {
                            "type": "tool_use",
                            "name": "search",
                            "tool_input": {},
                            "output": None,
                            "error": "rate limited",
                        }
                    ],
                }
            ],
        },
    )

    results = [e for e in out if isinstance(e, ToolCallResultEvent)]
    assert len(results) == 1
    assert "rate limited" in results[0].content


def test_repeated_add_message_does_not_re_emit_the_same_tool_call():
    """A tool call already emitted is not re-emitted when add_message re-fires."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    payload = {
        "id": "m1",
        "content_blocks": [
            {
                "title": "Agent Steps",
                "contents": [
                    {"type": "tool_use", "name": "search", "tool_input": {"q": "x"}, "output": "done", "error": None}
                ],
            }
        ],
    }
    first = t.translate("add_message", payload)
    second = t.translate("add_message", payload)

    assert len([e for e in first if isinstance(e, ToolCallStartEvent)]) == 1
    assert second == []


def test_repeated_add_message_after_streamed_finalizer_does_not_duplicate_text():
    """A streamed message finalized once must not re-emit text on a later add_message."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    t.translate("token", {"chunk": "Hello", "id": "m1"})
    t.translate("add_message", {"id": "m1", "text": "Hello"})  # finalizes the streamed message
    again = t.translate("add_message", {"id": "m1", "text": "Hello"})  # re-fire

    assert again == []


def test_malformed_content_block_is_skipped_not_crashed():
    """A null or non-dict entry in content_blocks is skipped, not fatal."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate("add_message", {"id": "m1", "text": "hi", "content_blocks": [None, "garbage"]})

    assert any(isinstance(e, TextMessageStartEvent) for e in out)


def test_custom_content_types_emit_langflow_custom_events():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate(
        "add_message",
        {
            "id": "m1",
            "content_blocks": [
                {
                    "title": "Steps",
                    "contents": [
                        {"type": "json", "data": {"k": "v"}},
                        {"type": "code", "code": "print(1)", "language": "python"},
                        {"type": "media", "urls": ["http://x/img.png"], "caption": "pic"},
                        {"type": "error", "reason": "boom", "traceback": "trace"},
                    ],
                }
            ],
        },
    )

    customs = {e.name: e for e in out if isinstance(e, CustomEvent)}
    assert set(customs) == {
        "langflow.content.json",
        "langflow.content.code",
        "langflow.content.media",
        "langflow.content.error",
    }
    assert customs["langflow.content.json"].value["message_id"] == "m1"
    assert customs["langflow.content.json"].value["block_title"] == "Steps"
    assert customs["langflow.content.code"].value["content"]["code"] == "print(1)"


def test_log_event_emits_langflow_log_custom_event():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate("log", {"message": "hi", "type": "text", "name": "Log 1", "component_id": "c1"})

    assert len(out) == 1
    assert isinstance(out[0], CustomEvent)
    assert out[0].name == "langflow.log"
    assert out[0].value["component_id"] == "c1"


def test_remove_message_emits_langflow_removed_custom_event():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate("remove_message", {"id": "m9"})

    assert len(out) == 1
    assert isinstance(out[0], CustomEvent)
    assert out[0].name == "langflow.message.removed"
    assert out[0].value["message_id"] == "m9"


def test_repeated_custom_content_block_is_not_re_emitted():
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()
    payload = {
        "id": "m1",
        "content_blocks": [{"title": "Steps", "contents": [{"type": "json", "data": {"k": "v"}}]}],
    }

    first = t.translate("add_message", payload)
    second = t.translate("add_message", payload)

    assert len([e for e in first if isinstance(e, CustomEvent)]) == 1
    assert second == []


def test_updated_custom_content_block_is_re_emitted():
    """If a content block's payload changes on a later add_message, the update is emitted."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    t.translate(
        "add_message",
        {"id": "m1", "content_blocks": [{"title": "S", "contents": [{"type": "json", "data": {}}]}]},
    )
    out = t.translate(
        "add_message",
        {"id": "m1", "content_blocks": [{"title": "S", "contents": [{"type": "json", "data": {"k": "v"}}]}]},
    )

    customs = [e for e in out if isinstance(e, CustomEvent)]
    assert len(customs) == 1
    assert customs[0].value["content"]["data"] == {"k": "v"}


# --- Full-sequence integration coverage ---------------------------------------


def _run_sequence(translator: AGUITranslator, events: list[tuple[str, dict]]) -> list:
    """Feed start() then a list of (event_type, data) pairs, collecting all output."""
    out = list(translator.start())
    for event_type, data in events:
        out.extend(translator.translate(event_type, data))
    return out


def _assert_well_formed(events: list) -> None:
    """Assert an emitted AG-UI stream is structurally valid."""
    assert events, "expected a non-empty event stream"
    assert isinstance(events[0], RunStartedEvent)
    assert isinstance(events[-1], (RunFinishedEvent, RunErrorEvent))

    open_message: str | None = None
    seen_messages: set[str] = set()
    for event in events:
        if isinstance(event, TextMessageStartEvent):
            # AG-UI's reference verifier allows at most one open text message;
            # interleaved STARTs are rejected by conforming clients.
            assert open_message is None, f"text message {event.message_id} started while {open_message} is open"
            assert event.message_id not in seen_messages, "text message id reused after it ended"
            open_message = event.message_id
            seen_messages.add(event.message_id)
        elif isinstance(event, TextMessageContentEvent):
            assert event.message_id == open_message, "text content for a message that is not open"
        elif isinstance(event, TextMessageEndEvent):
            assert event.message_id == open_message, "text message ended without being open"
            open_message = None
    assert open_message is None, "text message left unclosed"

    started_tools: set[str] = set()
    ended_tools: set[str] = set()
    for event in events:
        if isinstance(event, ToolCallStartEvent):
            assert event.tool_call_id not in started_tools, "tool call started twice"
            started_tools.add(event.tool_call_id)
        elif isinstance(event, ToolCallArgsEvent):
            assert event.tool_call_id in started_tools, "tool args before tool start"
        elif isinstance(event, ToolCallEndEvent):
            ended_tools.add(event.tool_call_id)
    assert started_tools == ended_tools, "every tool call needs a matching START and END"


_AGENT_STEPS = [
    {
        "title": "Agent Steps",
        "contents": [
            {"type": "tool_use", "name": "search", "tool_input": {"q": "weather"}, "output": "sunny", "error": None}
        ],
    }
]


def test_full_agent_flow_sequence_is_well_formed():
    """A realistic ChatInput -> Agent -> ChatOutput run yields a well-formed stream."""
    t = AGUITranslator(run_id="run-1", thread_id="sess-1")
    sequence = [
        ("vertices_sorted", {"ids": ["ChatInput-a"], "to_run": ["ChatInput-a", "Agent-b", "ChatOutput-c"]}),
        ("build_start", {}),
        ("end_vertex", {"build_data": {"id": "ChatInput-a", "valid": True, "data": {"outputs": {}}}}),
        # The agent surfaces its tool step on a partial message update.
        ("add_message", {"id": "m1", "text": "", "properties": {"state": "partial"}, "content_blocks": _AGENT_STEPS}),
        # The agent streams its final answer token by token.
        ("token", {"chunk": "It is ", "id": "m1"}),
        ("token", {"chunk": "sunny.", "id": "m1"}),
        # The complete message finalizes the streamed answer.
        (
            "add_message",
            {"id": "m1", "text": "It is sunny.", "properties": {"state": "complete"}, "content_blocks": _AGENT_STEPS},
        ),
        ("end_vertex", {"build_data": {"id": "Agent-b", "valid": True, "data": {"outputs": {}}}}),
        ("end_vertex", {"build_data": {"id": "ChatOutput-c", "valid": True, "data": {"outputs": {}}}}),
        ("end", {"build_duration": 1.23}),
    ]

    out = _run_sequence(t, sequence)

    _assert_well_formed(out)
    assert isinstance(out[-1], RunFinishedEvent)
    # The tool call appears in two add_message events but is emitted exactly once.
    assert len([e for e in out if isinstance(e, ToolCallStartEvent)]) == 1
    assert len([e for e in out if isinstance(e, ToolCallResultEvent)]) == 1
    # The streamed message has exactly one START/END pair.
    assert len([e for e in out if isinstance(e, TextMessageStartEvent)]) == 1
    assert len([e for e in out if isinstance(e, TextMessageEndEvent)]) == 1
    # Every node ran: three STEP_FINISHED events.
    assert len([e for e in out if isinstance(e, StepFinishedEvent)]) == 3


def test_full_sequence_ending_in_error_is_well_formed():
    """A run that errors mid-stream still closes the open message and ends in RUN_ERROR."""
    t = AGUITranslator(run_id="run-2", thread_id="sess-2")
    sequence = [
        ("vertices_sorted", {"ids": ["ChatInput-a"], "to_run": ["ChatInput-a", "Agent-b"]}),
        ("token", {"chunk": "partial answer", "id": "m1"}),
        ("error", {"text": "the agent crashed"}),
    ]

    out = _run_sequence(t, sequence)

    _assert_well_formed(out)
    assert isinstance(out[-1], RunErrorEvent)
    assert "the agent crashed" in out[-1].message


def test_end_after_error_emits_no_run_finished():
    """RUN_ERROR is terminal: the build loop's trailing ``end`` must not add RUN_FINISHED."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    errored = t.translate("error", {"error": "qa forced failure"})
    after = t.translate("end", {})

    assert isinstance(errored[-1], RunErrorEvent)
    assert after == []


def test_events_after_error_are_dropped():
    """No event may follow RUN_ERROR, including a cancel or a second error."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()
    t.translate("error", {"error": "qa forced failure"})

    assert t.translate("error", {"error": "again"}) == []
    assert t.translate("warning", {"message": "late"}) == []
    assert t.translate("token", {"id": "m1", "chunk": "late"}) == []
    assert t.cancel("Workflow run cancelled.") == []


def test_pause_after_error_still_emits_human_input_marker():
    """A sibling branch can pause after another failed; the runners detect a suspend from this frame."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()
    t.translate("error", {"error": "qa forced failure"})

    out = t.translate("human_input_required", {"request_id": "req-1"})

    assert len(out) == 1
    assert isinstance(out[0], CustomEvent)
    assert out[0].name == "langflow.human_input_required"


def test_user_add_message_emits_no_text_message():
    """A user-sender add_message must emit no events (else AG-UI shows a stray empty bubble)."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate("add_message", {"id": "u1", "text": "fetch google.com", "sender": "User"})

    assert out == []


def test_ai_add_message_still_emits_text_message():
    """Regression guard: the user-sender skip must not suppress assistant messages."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate("add_message", {"id": "a1", "text": "done", "sender": "Machine"})

    assert any(isinstance(e, TextMessageStartEvent) for e in out)
    assert any(isinstance(e, TextMessageContentEvent) and e.delta == "done" for e in out)


# The two tests below drive the real ``Message.text`` setter instead of re-firing a
# hand-built payload. That setter is what ``ChatOutput.message_response()`` triggers on
# an Agent message that already finished streaming, and it is the step that reindexes
# ``content_blocks`` — the existing re-fire tests replay an identical payload, so they
# never exercised it.
def test_chat_output_text_consolidation_does_not_duplicate_tool_calls():
    """Two real tool calls must stay two after Chat Output consolidates the text."""
    message = Message(
        text="",
        content_blocks=[
            TextContent(text="Let me check that for you..."),
            ToolContent(name="search", tool_input={"q": "weather"}, output="sunny", duration=1200),
            TextContent(text="Now let me compute it..."),
            ToolContent(name="calculator", tool_input={"expr": "2+2"}, output="4", duration=800),
            TextContent(text="Done."),
        ],
    )
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    first = _fire_add_message(t, message, "m1")
    assert [b.type for b in message.content_blocks] == ["text", "tool_use", "text", "tool_use", "text"]

    # ChatOutput.message_response(): message = self.input_value; message.text = text
    message.text = "It is sunny and 2+2 = 4."
    assert [b.type for b in message.content_blocks] == ["tool_use", "tool_use", "text"]

    second = _fire_add_message(t, message, "m1")

    starts = [e for e in first + second if isinstance(e, ToolCallStartEvent)]
    results = [e for e in first + second if isinstance(e, ToolCallResultEvent)]
    assert len(starts) == 2
    assert len({e.tool_call_id for e in starts}) == 2
    assert len(results) == 2


def test_chat_output_text_consolidation_does_not_duplicate_custom_content():
    """A custom content block is keyed the same way, so it must not re-emit either."""
    message = Message(
        text="",
        content_blocks=[
            TextContent(text="Here is what I found..."),
            JSONContent(data={"city": "Lisbon", "temp": 21}),
        ],
    )
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    first = _fire_add_message(t, message, "m2")
    message.text = "Lisbon is 21 degrees."
    assert [b.type for b in message.content_blocks] == ["json", "text"]

    second = _fire_add_message(t, message, "m2")

    customs = [e for e in first + second if isinstance(e, CustomEvent)]
    assert len(customs) == 1
    assert customs[0].name == "langflow.content.json"


def test_custom_content_still_re_emits_when_the_block_changes():
    """Dedup must not swallow a genuine in-place update to a custom block."""
    message = Message(text="", content_blocks=[JSONContent(data={"status": "running"})])
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    first = _fire_add_message(t, message, "m3")
    message.content_blocks = [JSONContent(data={"status": "done"})]
    second = _fire_add_message(t, message, "m3")

    customs = [e for e in first + second if isinstance(e, CustomEvent)]
    assert len(customs) == 2
    assert [c.value["content"]["data"]["status"] for c in customs] == ["running", "done"]


# A message can mix producer-stamped and unstamped leaves, so the stable-id and
# ordinal fallbacks must not share a key namespace.
def test_mixed_stamped_and_unstamped_tool_ids_do_not_collide():
    """A stamped id of "1" must not swallow the leaf whose ordinal is 1."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    events = t.translate(
        "add_message",
        {
            "id": "m1",
            "text": "",
            "properties": {"state": "partial"},
            "content_blocks": [
                {
                    "type": "tool_use",
                    "contents": [],
                    "id": "1",
                    "name": "alpha",
                    "tool_input": {"a": 1},
                    "output": "A",
                    "error": None,
                },
                {
                    "type": "tool_use",
                    "contents": [],
                    "name": "beta",
                    "tool_input": {"b": 2},
                    "output": "B",
                    "error": None,
                },
            ],
        },
    )

    starts = [e for e in events if isinstance(e, ToolCallStartEvent)]
    assert [e.tool_call_name for e in starts] == ["alpha", "beta"]
    assert len({e.tool_call_id for e in starts}) == 2


def test_mixed_stamped_and_unstamped_custom_ids_do_not_re_emit():
    """Colliding keys used to overwrite each other's fingerprint, re-emitting forever."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()
    blocks = [
        {"type": "json", "contents": [], "id": "1", "data": {"k": "first"}},
        {"type": "json", "contents": [], "data": {"k": "second"}},
    ]
    payload = {"id": "m2", "text": "", "properties": {"state": "partial"}, "content_blocks": blocks}

    first = [e for e in t.translate("add_message", payload) if isinstance(e, CustomEvent)]
    second = [e for e in t.translate("add_message", payload) if isinstance(e, CustomEvent)]

    assert len(first) == 2
    assert second == []


def test_grouped_leaves_survive_text_consolidation():
    """Nested tool_use / custom leaves are keyed by the same traversal ordinal."""
    message = Message(
        text="",
        content_blocks=[
            TextContent(text="Working on it..."),
            ContentBlock(
                title="Agent steps",
                contents=[
                    ToolContent(name="search", tool_input={"q": "weather"}, output="sunny"),
                    JSONContent(data={"city": "Lisbon"}),
                ],
            ),
        ],
    )
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    first = _fire_add_message(t, message, "m3")
    message.text = "It is sunny in Lisbon."
    assert [b.type for b in message.content_blocks] == ["group", "text"]

    second = _fire_add_message(t, message, "m3")

    assert len([e for e in first + second if isinstance(e, ToolCallStartEvent)]) == 1
    assert len([e for e in first + second if isinstance(e, CustomEvent)]) == 1


# --------------------------------------------------------------------------
# expose_graph_state=False: the conversation-only stream
# --------------------------------------------------------------------------

_GRAPH_STATE_TYPES = (StateSnapshotEvent, StateDeltaEvent, StepStartedEvent, StepFinishedEvent)

_INTERNAL_OUTPUT = "INTERNAL: margin floor is 22%, never quote below 18%"


def _drive_a_run(translator: AGUITranslator) -> list:
    """Feed one run's worth of graph-shaped events plus a streamed reply."""
    events = translator.start()
    events += translator.translate(
        "vertices_sorted",
        {"to_run": ["ChatInput-a1b2c", "Agent-d3e4f", "AstraDBVectorStore-g5h6i", "ChatOutput-j7k8l"]},
    )
    events += translator.translate("build_start", {"id": "Agent-d3e4f"})
    events += translator.translate(
        "end_vertex",
        {
            "build_data": {
                "id": "AstraDBVectorStore-g5h6i",
                "valid": True,
                "data": {"outputs": {"documents": _INTERNAL_OUTPUT}},
            }
        },
    )
    events += translator.translate("log", {"name": "retriever", "message": _INTERNAL_OUTPUT})
    events += translator.translate("token", {"id": "msg-1", "chunk": "Hello"})
    events += translator.translate("end", {})
    return events


def test_graph_state_exposed_by_default():
    """The default is today's behavior: the canvas still gets its node graph."""
    events = _drive_a_run(AGUITranslator(run_id="run-1", thread_id="session-1"))

    assert any(isinstance(e, _GRAPH_STATE_TYPES) for e in events)
    assert any(isinstance(e, CustomEvent) and e.name == "langflow.log" for e in events)


def test_tool_calls_survive_opt_out():
    """A tool call is conversation, not graph state, so its lifecycle stays.

    Without this, a future filter that also dropped ``TOOL_CALL_*`` would still
    pass the suppression test above, which only drives tokens and graph events.
    """
    translator = AGUITranslator(run_id="run-1", thread_id="session-1", expose_graph_state=False)
    translator.start()
    message = Message(
        text="",
        content_blocks=[
            ContentBlock(
                title="Agent steps",
                contents=[ToolContent(name="search", tool_input={"q": "weather"}, output="sunny")],
            )
        ],
    )
    events = _fire_add_message(translator, message, "msg-tool")

    emitted = [type(e).__name__ for e in events]
    assert "ToolCallStartEvent" in emitted
    assert "ToolCallArgsEvent" in emitted
    assert "ToolCallEndEvent" in emitted
    assert "ToolCallResultEvent" in emitted
    assert not [e for e in events if isinstance(e, _GRAPH_STATE_TYPES)]


def test_graph_state_suppressed_when_opted_out():
    """No node ids, no per-node output, no logs: only the conversation."""
    events = _drive_a_run(AGUITranslator(run_id="run-1", thread_id="session-1", expose_graph_state=False))

    assert not [e for e in events if isinstance(e, _GRAPH_STATE_TYPES)]
    assert not [e for e in events if isinstance(e, CustomEvent) and e.name == "langflow.log"]

    # The conversation itself is untouched.
    assert isinstance(events[0], RunStartedEvent)
    assert isinstance(events[-1], RunFinishedEvent)
    assert any(isinstance(e, TextMessageStartEvent) for e in events)
    assert any(isinstance(e, TextMessageContentEvent) for e in events)

    # Nothing on the wire names a component or carries a component's output.
    wire = "\n".join(e.model_dump_json(by_alias=True, exclude_none=True) for e in events)
    assert "AstraDBVectorStore-g5h6i" not in wire
    assert "Agent-d3e4f" not in wire
    assert _INTERNAL_OUTPUT not in wire


def test_human_input_survives_opt_out():
    """HITL is conversation flow, not graph state, so it must still reach the client."""
    translator = AGUITranslator(run_id="run-1", thread_id="session-1", expose_graph_state=False)
    events = translator.translate("human_input_required", {"message": "approve?"})

    assert [e.name for e in events] == ["langflow.human_input_required"]


def test_warning_survives_opt_out():
    """A run-level warning is a notice to the caller, not graph state.

    It has its own disclosure rule upstream (component names only for the flow
    owner), so the narrowed stream still delivers it.
    """
    translator = AGUITranslator(run_id="run-1", thread_id="session-1", expose_graph_state=False)
    events = translator.translate("warning", {"message": "Saved component code was replaced."})

    assert [e.name for e in events] == ["langflow.warning"]


_FAILED_VERTEX = {
    "build_data": {
        "id": "Knowledge-y8gm2",
        "valid": False,
        "data": {
            "outputs": {
                "dataframe_output": {
                    "message": {"errorMessage": "Workflow execution failed.", "stackTrace": ""},
                    "type": "error",
                }
            }
        },
    }
}


def test_failed_component_ends_a_shared_playground_stream_with_run_error():
    """A visitor's stream has no node status, so a failed run must not read as success."""
    translator = AGUITranslator(
        run_id="run-1", thread_id="session-1", expose_graph_state=False, fail_run_on_component_error=True
    )
    events = translator.start()
    events += translator.translate("end_vertex", _FAILED_VERTEX)
    events += translator.translate("end", {})

    assert not [e for e in events if isinstance(e, RunFinishedEvent)]
    assert isinstance(events[-1], RunErrorEvent)
    assert events[-1].message == "Workflow execution failed."
    assert "Knowledge-y8gm2" not in "\n".join(e.model_dump_json(by_alias=True) for e in events)


def test_failed_component_keeps_finishing_other_conversation_only_streams():
    """Background and API runs keep their outcome contract; only the shared playground opts in."""
    translator = AGUITranslator(run_id="run-1", thread_id="session-1", expose_graph_state=False)
    translator.start()
    translator.translate("end_vertex", _FAILED_VERTEX)
    events = translator.translate("end", {})

    assert isinstance(events[-1], RunFinishedEvent)


def test_run_error_from_a_failed_component_keeps_the_integration_code():
    """The code drives the visitor's 'reconnect' call to action, so it must survive."""
    translator = AGUITranslator(
        run_id="run-1", thread_id="session-1", expose_graph_state=False, fail_run_on_component_error=True
    )
    translator.start()
    failed = {
        "build_data": {
            "id": "Gmail-1",
            "valid": False,
            "data": {
                "outputs": {
                    "out": {
                        "message": {
                            "errorMessage": "This flow could not use one of its connections.",
                            "integrationError": {"error_code": "auth-expired"},
                        }
                    }
                }
            },
        }
    }
    translator.translate("end_vertex", failed)
    events = translator.translate("end", {})

    assert isinstance(events[-1], RunErrorEvent)
    assert events[-1].code == "auth-expired"
    assert events[-1].message == "This flow could not use one of its connections."


def test_failed_component_still_finishes_a_stream_with_graph_state():
    """The canvas renders the failure from the node status, so its run keeps finishing as before."""
    translator = AGUITranslator(run_id="run-1", thread_id="session-1")
    translator.start()
    translator.translate("end_vertex", _FAILED_VERTEX)
    events = translator.translate("end", {})

    assert isinstance(events[-1], RunFinishedEvent)


def test_end_vertex_sends_the_router_and_taken_outputs_of_each_skipped_vertex():
    """Each skipped vertex names its own router, even with two routers in one delta."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    t.start()

    out = t.translate(
        "end_vertex",
        {
            "build_data": {
                "id": "router-a",
                "valid": True,
                "data": None,
                "inactivated_vertices": ["skipped-by-a", "skipped-by-b", "loop-body"],
                "branch_skips": {
                    "skipped-by-a": {"skipped_by": "router-a", "taken_outputs": ["true_result"]},
                    "skipped-by-b": {"skipped_by": "router-b", "taken_outputs": ["category_2_result"]},
                },
            }
        },
    )

    values = {op["path"]: op["value"] for op in out[-1].delta}
    assert values["/nodes/skipped-by-a"]["skipped_by"] == "router-a"
    assert values["/nodes/skipped-by-a"]["taken_outputs"] == ["true_result"]
    assert values["/nodes/skipped-by-b"]["skipped_by"] == "router-b"
    assert values["/nodes/loop-body"] == {"status": "inactive", "output": None}


def _step_types(events: list) -> list[str]:
    """Names of STEP_STARTED / STEP_FINISHED events in order."""
    out = []
    for e in events:
        if isinstance(e, StepStartedEvent):
            out.append(f"START:{e.step_name}")
        elif isinstance(e, StepFinishedEvent):
            out.append(f"FINISH:{e.step_name}")
    return out


def test_end_vertex_without_build_start_synthesizes_step_started():
    """A STEP_FINISHED must be preceded by a STEP_STARTED, even if build_start never fired (BUG-02).

    On the v2 workflow path a per-node ``build_start`` does not always precede
    ``end_vertex``; the AG-UI verifier aborts on a STEP_FINISHED whose step was
    never started. The translator must synthesize the missing STEP_STARTED.
    """
    t = AGUITranslator(run_id="r1", thread_id="t1")
    events = t.translate("end_vertex", {"build_data": {"id": "ChatInput-1", "valid": True}})
    assert _step_types(events) == ["START:ChatInput-1", "FINISH:ChatInput-1"]


def test_build_start_then_end_vertex_emits_a_single_step_started():
    """A real build_start supplies the STEP_STARTED; end_vertex must not add a second."""
    t = AGUITranslator(run_id="r1", thread_id="t1")
    started = t.translate("build_start", {"id": "ChatInput-1"})
    finished = t.translate("end_vertex", {"build_data": {"id": "ChatInput-1", "valid": True}})
    assert _step_types(started) == ["START:ChatInput-1"]
    assert _step_types(finished) == ["FINISH:ChatInput-1"]
