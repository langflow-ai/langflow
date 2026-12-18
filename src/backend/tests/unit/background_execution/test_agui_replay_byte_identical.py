"""AG-UI durable replay must be byte-identical to the live frame.

The AG-UI live path serializes each event with pydantic ``model_dump_json`` —
compact separators (``{"type":"RUN_STARTED",...}``). The durable replay re-frames
the persisted payload dict; if it used Python's default ``json.dumps`` (spaced
separators ``{"type": "RUN_STARTED", ...}``) the replayed bytes would differ from
live, contradicting the byte-compatible reattach claim. This drives the REAL
AG-UI adapter to produce a live frame, persists the same payload the runner would
(parsed dict), and asserts the facade's replay bytes equal the live bytes for the
agui protocol — and that langflow stays byte-identical too (spaced separators).
"""

from __future__ import annotations

import json

import pytest
from fastapi.sse import format_sse_event
from langflow.services.background_execution.service import BackgroundExecutionService
from lfx.workflow.adapters import StreamAdapterContext, get_stream_adapter

pytestmark = pytest.mark.real_services


def _live_agui_run_started_bytes(seq: int) -> bytes:
    adapter = get_stream_adapter("agui", StreamAdapterContext(run_id="r1", thread_id="t1"))
    events = list(adapter.initial_events())
    # RUN_STARTED is the first initial event.
    run_started = events[0]
    return format_sse_event(data_str=run_started.data_json, id=str(seq))


def _row(seq: int, payload: dict, event_type: str = "milestone"):
    return type("JobEvent", (), {"seq": seq, "payload": payload, "event_type": event_type})()


def test_agui_replay_bytes_equal_live_bytes():
    """The agui replay frame equals the live frame byte-for-byte."""
    seq = 1
    live = _live_agui_run_started_bytes(seq)

    # The runner persists the parsed dict (json.loads of the live data_json).
    live_data_json = live.decode("utf-8").split("data: ", 1)[1].split("\n", 1)[0]
    persisted_payload = json.loads(live_data_json)

    replay = BackgroundExecutionService._row_to_frame(_row(seq, persisted_payload), protocol="agui")
    assert replay == live, f"agui replay not byte-identical:\n live  ={live!r}\n replay={replay!r}"


def test_langflow_replay_bytes_equal_live_bytes():
    """The langflow replay frame stays byte-identical (spaced separators)."""
    seq = 3
    payload = {"event": "build_start", "data": {"id": "n1"}}
    live = format_sse_event(data_str=json.dumps(payload, default=str), id=str(seq))

    persisted_payload = json.loads(json.dumps(payload, default=str))
    replay = BackgroundExecutionService._row_to_frame(_row(seq, persisted_payload), protocol="langflow")
    assert replay == live, f"langflow replay not byte-identical:\n live  ={live!r}\n replay={replay!r}"


def test_langflow_worker_lost_terminal_is_wrapped_in_the_event_envelope():
    """A lost run's bare terminal marker replays as a documented langflow error frame (BUG-01).

    The watchdog persists ``run_failed`` with a protocol-agnostic payload
    (``{"type": "worker_lost"}``) because the run's pod is gone. On a langflow
    reattach it must come out as ``{"event": "error", "data": {...}}`` so the
    client sees a recognizable terminal event, not a bare ``{"type": ...}``.
    """
    row = _row(5, {"type": "worker_lost"}, event_type="run_failed")
    frame = BackgroundExecutionService._row_to_frame(row, protocol="langflow")

    data_json = frame.decode("utf-8").split("data: ", 1)[1].split("\n", 1)[0]
    payload = json.loads(data_json)
    assert payload == {"event": "error", "data": {"type": "worker_lost"}}


def test_run_failed_already_enveloped_is_not_double_wrapped():
    """A run_failed row whose payload is already an {event, data} frame is left as-is."""
    enveloped = {"event": "error", "data": {"error": True, "text": "boom"}}
    row = _row(6, enveloped, event_type="run_failed")
    frame = BackgroundExecutionService._row_to_frame(row, protocol="langflow")

    data_json = frame.decode("utf-8").split("data: ", 1)[1].split("\n", 1)[0]
    assert json.loads(data_json) == enveloped


def test_agui_worker_lost_replays_as_run_error():
    row = _row(7, {"type": "worker_lost"}, event_type="run_failed")
    frame = BackgroundExecutionService._row_to_frame(row, protocol="agui")

    data_json = frame.decode("utf-8").split("data: ", 1)[1].split("\n", 1)[0]
    assert json.loads(data_json) == {"type": "RUN_ERROR", "message": "Workflow worker was lost.", "code": "worker_lost"}


def test_agui_replay_preserves_existing_run_error():
    payload = {"type": "RUN_ERROR", "message": "original failure", "code": "original_code"}
    row = _row(8, payload, event_type="run_failed")
    frame = BackgroundExecutionService._row_to_frame(row, protocol="agui")

    data_json = frame.decode("utf-8").split("data: ", 1)[1].split("\n", 1)[0]
    assert json.loads(data_json) == payload
