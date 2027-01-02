"""Durable background mode on bare ``lfx serve`` (LE-1695).

Real-integration tests through the FastAPI surface: with ``LFX_SERVE_DURABLE_DB``
set, ``POST /api/v2/workflows`` accepts ``mode="background"``, a HITL flow suspends
into the SQLite job store, and ``POST /{job_id}/resume`` completes the chosen branch —
including after a "process restart" (a fresh app + host on the same DB file).
"""

import asyncio
import contextlib
import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from lfx.cli.serve_app import FlowMeta, FlowRegistry, create_multi_serve_app
from lfx.components.flow_controls.human_input import HumanInput
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.graph import Graph
from lfx.graph.checkpoint.store import set_default_checkpoint_store
from lfx.services.deps import get_settings_service

_ECHO_FLOW_ID = "67ccd2be-17f0-4190-81ff-3bb2cf6508e6"
_HITL_FLOW_ID = "aaccd2be-17f0-4190-81ff-3bb2cf6508e6"
_API_KEY = "test-key"  # pragma: allowlist secret
_HEADERS = {"x-api-key": _API_KEY}
_WAIT_S = 20.0


def _echo_graph() -> Graph:
    chat_input = ChatInput(_id="chat_input")
    chat_output = ChatOutput(_id="chat_output")
    chat_output.set(input_value=chat_input.message_response)
    graph = Graph(chat_input, chat_output)
    graph.prepare()
    return graph


def _node(component) -> dict:
    frontend = component.to_frontend_node()
    return {"id": frontend["id"], "data": frontend["data"]}


def _edge(source: str, target: str, handle: str, field: str = "input_value") -> dict:
    return {
        "source": source,
        "target": target,
        "id": f"{source}-{handle}-{target}",
        "data": {
            "sourceHandle": {"dataType": "x", "id": source, "name": handle, "output_types": ["Message"]},
            "targetHandle": {"fieldName": field, "id": target, "inputTypes": ["Message"], "type": "str"},
        },
    }


def _pausing_graph() -> Graph:
    payload = {
        "nodes": [
            _node(ChatInput(_id="chat_input")),
            _node(HumanInput(_id="hitl1")),
            _node(ChatOutput(_id="co_approve")),
            _node(ChatOutput(_id="co_reject")),
        ],
        "edges": [
            _edge("chat_input", "hitl1", "message", field="prompt"),
            _edge("hitl1", "co_approve", "branch_approve"),
            _edge("hitl1", "co_reject", "branch_reject"),
        ],
    }
    graph = Graph.from_payload(payload, flow_id=_HITL_FLOW_ID)
    graph.prepare()
    return graph


def _build_registry() -> FlowRegistry:
    registry = FlowRegistry()
    registry.add(
        _echo_graph(),
        FlowMeta(id=_ECHO_FLOW_ID, relative_path=f"{_ECHO_FLOW_ID}.json", title="echo", description=None),
    )
    registry.add(
        _pausing_graph(),
        FlowMeta(id=_HITL_FLOW_ID, relative_path=f"{_HITL_FLOW_ID}.json", title="hitl", description=None),
    )
    return registry


@pytest.fixture(autouse=True)
def _reset_default_checkpoint_store():
    """The durable host installs its store as the module fallback; undo it per test."""
    yield
    set_default_checkpoint_store(None)


@pytest.fixture
def durable_db(tmp_path, monkeypatch):
    db_path = tmp_path / "serve-durable.db"
    monkeypatch.setenv("LANGFLOW_API_KEY", _API_KEY)
    monkeypatch.setenv("LFX_SERVE_DURABLE_DB", str(db_path))
    return db_path


@pytest.fixture
def client(durable_db):
    del durable_db
    app = create_multi_serve_app(registry=_build_registry())
    with TestClient(app) as test_client:
        yield test_client


def _get_status(client: TestClient, job_id: str) -> dict:
    resp = client.get("/api/v2/workflows", params={"job_id": job_id}, headers=_HEADERS)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _wait_for_status(client: TestClient, job_id: str, wanted: str) -> dict:
    deadline = time.monotonic() + _WAIT_S
    body = {}
    while time.monotonic() < deadline:
        body = _get_status(client, job_id)
        if body["status"] == wanted:
            return body
        assert body["status"] not in {"failed", "cancelled"}, body
        time.sleep(0.05)
    msg = f"job {job_id} never reached {wanted}; last: {body}"
    raise AssertionError(msg)


def _submit(client: TestClient, flow_id: str, input_value: str = "hello") -> str:
    resp = client.post(
        "/api/v2/workflows",
        json={"flow_id": flow_id, "input_value": input_value, "mode": "background"},
        headers=_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "queued"
    return body["job_id"]


def _pending_request(client: TestClient, job_id: str) -> dict:
    resp = client.get(f"/api/v2/workflows/{job_id}/pending", headers=_HEADERS)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _read_events(client: TestClient, job_id: str, *, last_event_id: str | None = None) -> list[dict]:
    headers = dict(_HEADERS)
    if last_event_id is not None:
        headers["Last-Event-ID"] = last_event_id
    resp = client.get(f"/api/v2/workflows/{job_id}/events", headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/event-stream")
    events: list[dict] = []
    for block in resp.text.split("\n\n"):
        data_line = next((line for line in block.splitlines() if line.startswith("data:")), None)
        if data_line:
            events.append(json.loads(data_line[len("data:") :].strip()))
    return events


def test_restart_fails_stale_running_job_and_closes_events(durable_db):
    job_id = "fb2bd060-4b29-4ff7-8263-aceb35a6740a"
    # An old database can contain an in-progress row without a lease.
    stale = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    with contextlib.closing(sqlite3.connect(durable_db)) as conn, conn:
        conn.execute(
            "CREATE TABLE jobs (job_id TEXT PRIMARY KEY, flow_id TEXT NOT NULL, user_id TEXT NOT NULL, "
            "job_type TEXT NOT NULL, status TEXT NOT NULL, result TEXT, error TEXT, "
            "job_metadata TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO jobs (job_id, flow_id, user_id, job_type, status, created_at, updated_at) "
            "VALUES (?, ?, '', 'workflow', 'in_progress', ?, ?)",
            (job_id, _ECHO_FLOW_ID, stale, stale),
        )

    with TestClient(create_multi_serve_app(registry=_build_registry())) as client:
        body = _get_status(client, job_id)
        assert body["status"] == "failed"
        assert body["errors"][0]["code"] == "worker_lost"
        assert [event["event"] for event in _read_events(client, job_id)] == ["error", "end"]


def test_watchdog_fails_a_job_whose_lease_expires_after_startup(durable_db, monkeypatch):
    settings = get_settings_service().settings
    monkeypatch.setattr(settings, "background_lease_ttl_s", 1.0)
    monkeypatch.setattr(settings, "background_watchdog_interval_s", 0.05)
    job_id = "d5de845d-b2fc-46d5-83a9-65781ff1306c"

    with TestClient(create_multi_serve_app(registry=_build_registry())) as client:
        # Simulate a lost peer by planting a fresh lease after the startup sweep.
        now = datetime.now(timezone.utc).isoformat()
        with contextlib.closing(sqlite3.connect(durable_db)) as conn, conn:
            conn.execute(
                "INSERT INTO jobs (job_id, flow_id, user_id, job_type, status, "
                "created_at, updated_at, owner, heartbeat_at) "
                "VALUES (?, ?, '', 'workflow', 'in_progress', ?, ?, 'lost-worker', ?)",
                (job_id, _ECHO_FLOW_ID, now, now, now),
            )

        assert _get_status(client, job_id)["status"] == "in_progress"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            body = _get_status(client, job_id)
            if body["status"] == "failed":
                break
            time.sleep(0.05)
        assert body["status"] == "failed"
        assert body["errors"][0]["code"] == "worker_lost"


@pytest.mark.asyncio
@pytest.mark.parametrize("detect_at", ["heartbeat", "layer_boundary"])
async def test_live_worker_stops_after_peer_sweeps_its_lease(durable_db, monkeypatch, detect_at):
    from lfx.cli.serve_durable import DurableServeWorkflowHost
    from lfx.services.durable.models import JobStatus as DurableJobStatus
    from lfx.services.durable.sqlite_store import SqliteDurableJobStore
    from lfx.workflow.converters import ParsedWorkflowRun
    from lfx.workflow.host import ResolvedFlow

    host = DurableServeWorkflowHost(FlowRegistry(), lambda: None, db_path=durable_db)
    peer = SqliteDurableJobStore(durable_db)
    monkeypatch.setattr(get_settings_service().settings, "background_heartbeat_interval_s", 0.01)
    graph = _echo_graph()
    input_started = asyncio.Event()
    release_input = asyncio.Event()
    input_exited = asyncio.Event()
    release_heartbeat = asyncio.Event()
    started_vertices = []
    build_vertex = graph.build_vertex
    heartbeat = host.jobs.heartbeat

    async def hold_input(vertex_id, **kwargs):
        started_vertices.append(vertex_id)
        if vertex_id == "chat_input":
            input_started.set()
            try:
                await release_input.wait()
            finally:
                input_exited.set()
        return await build_vertex(vertex_id=vertex_id, **kwargs)

    async def hold_heartbeat(job_id, *, owner):
        await release_heartbeat.wait()
        return await heartbeat(job_id, owner=owner)

    monkeypatch.setattr(graph, "build_vertex", hold_input)
    monkeypatch.setattr(host.jobs, "heartbeat", hold_heartbeat)
    response = await host.submit_background(
        ParsedWorkflowRun(flow_id=_ECHO_FLOW_ID, input_value="hello", mode="background"),
        ResolvedFlow(flow_id=_ECHO_FLOW_ID, graph=graph),
        None,
        stream_protocol="legacy",
    )
    job_id = str(response.job_id)
    task = host._tasks[job_id]
    try:
        await asyncio.wait_for(input_started.wait(), timeout=_WAIT_S)
        stale = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        with contextlib.closing(sqlite3.connect(durable_db)) as conn, conn:
            conn.execute("UPDATE jobs SET heartbeat_at = ? WHERE job_id = ?", (stale, job_id))
        await peer.sweep_orphans(lease_ttl_s=45)
        assert (await peer.get_job(job_id)).error["code"] == "worker_lost"

        if detect_at == "heartbeat":
            release_heartbeat.set()
        else:
            release_input.set()
        done, _ = await asyncio.wait({task}, timeout=2)
        assert task in done, "the original worker kept running after its lease was swept"
        assert input_exited.is_set()
        assert started_vertices == ["chat_input"]
        assert task.cancelled()
        job = await peer.get_job(job_id)
        assert job.status == DurableJobStatus.FAILED
        assert job.error["code"] == "worker_lost"
        assert [event.event_type for event in await peer.read_events(job_id)] == ["error", "end"]
    finally:
        release_input.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_background_echo_completes_with_execution_response(client):
    job_id = _submit(client, _ECHO_FLOW_ID)
    body = _wait_for_status(client, job_id, "completed")
    assert body["flow_id"] == _ECHO_FLOW_ID
    assert "hello" in (body["output"]["text"] or "")
    assert body["outputs"]


@pytest.mark.parametrize("operation", ["pending", "resume", "events", "status", "stop"])
def test_durable_job_rejects_another_identity(durable_db, operation):
    from lfx.cli.serve_identity import IdentityConfig, build_identity_verifier

    del durable_db
    app = create_multi_serve_app(registry=_build_registry())
    app.state.identity_verifier = build_identity_verifier(
        IdentityConfig(mode="header", trusted_header="X-Consumer-Username")
    )
    owner_headers = {**_HEADERS, "X-Consumer-Username": "owner"}
    peer_headers = {**_HEADERS, "X-Consumer-Username": "peer"}
    with TestClient(app) as client:
        response = client.post(
            "/api/v2/workflows",
            json={"flow_id": _HITL_FLOW_ID, "input_value": "hello", "mode": "background"},
            headers=owner_headers,
        )
        assert response.status_code == 200, response.text
        job_id = response.json()["job_id"]
        deadline = time.monotonic() + _WAIT_S
        while time.monotonic() < deadline:
            pending = client.get(f"/api/v2/workflows/{job_id}/pending", headers=owner_headers)
            if pending.status_code == 200:
                break
            time.sleep(0.05)
        assert pending.status_code == 200, pending.text
        request_id = pending.json()["request_id"]
        if operation == "status":
            denied = client.get("/api/v2/workflows", params={"job_id": job_id}, headers=peer_headers)
        elif operation in {"pending", "events"}:
            denied = client.get(f"/api/v2/workflows/{job_id}/{operation}", headers=peer_headers)
        elif operation == "resume":
            denied = client.post(
                f"/api/v2/workflows/{job_id}/resume",
                json={"request_id": request_id, "decision": {"action_id": "approve"}},
                headers=peer_headers,
            )
        else:
            denied = client.post("/api/v2/workflows/stop", json={"job_id": job_id}, headers=peer_headers)
        assert denied.status_code == 404, denied.text
        assert denied.json()["detail"]["code"] == "JOB_NOT_FOUND"
        still_pending = client.get(f"/api/v2/workflows/{job_id}/pending", headers=owner_headers)
        assert still_pending.status_code == 200, still_pending.text
        assert still_pending.json()["request_id"] == request_id


def test_background_hitl_suspends_and_exposes_pending_request(client):
    job_id = _submit(client, _HITL_FLOW_ID)
    body = _wait_for_status(client, job_id, "suspended")
    assert body["object"] == "job"
    pending = _pending_request(client, job_id)
    assert pending["request_id"]
    assert any(option.get("action_id") == "approve" for option in pending.get("options", []))


def test_resubmit_supersedes_the_stale_suspended_run(client):
    """Re-running a paused flow cancels the stale pause and tracks only the new one."""
    stale_job_id = _submit(client, _HITL_FLOW_ID)
    _wait_for_status(client, stale_job_id, "suspended")
    stale_request_id = _pending_request(client, stale_job_id)["request_id"]

    new_job_id = _submit(client, _HITL_FLOW_ID)
    _wait_for_status(client, new_job_id, "suspended")

    stale = _get_status(client, stale_job_id)
    assert stale["status"] == "cancelled"
    assert [event["event"] for event in _read_events(client, stale_job_id)][-1] == "end"
    resp = client.get(f"/api/v2/workflows/{stale_job_id}/pending", headers=_HEADERS)
    assert resp.status_code == 404
    pending = _pending_request(client, new_job_id)
    assert pending["request_id"]
    assert pending["request_id"] != stale_request_id


def test_supersede_does_not_clobber_a_run_claimed_for_resume(tmp_path):
    """A resume that wins the flip between supersede's select and cancel keeps its run.

    No CANCELLED write, no lingering STOP signal, pending metadata intact.
    """
    from lfx.cli.serve_durable import DurableServeWorkflowHost
    from lfx.services.durable.models import JobStatus as DurableJobStatus

    host = DurableServeWorkflowHost(_build_registry(), lambda: None, db_path=tmp_path / "race.db")

    async def scenario():
        job_id = "job-race-1"
        await host.jobs.create_job(job_id=job_id, flow_id=_HITL_FLOW_ID, user_id="")
        await host.jobs.update_status(job_id, DurableJobStatus.SUSPENDED)
        await host.jobs.update_metadata(job_id, {"pending": {"request_id": "req-1"}})

        # Deterministically lose the race: the resume claims the job AFTER
        # supersede's select returns it but BEFORE the cancel step runs.
        original_select = host.jobs.suspended_job_ids_for_flow

        async def select_then_lose_to_resume(flow_id_arg):
            ids = await original_select(flow_id_arg)
            assert ids == [job_id]
            assert await host.jobs.claim_suspended_for_resume(job_id) is True
            return ids

        host.jobs.suspended_job_ids_for_flow = select_then_lose_to_resume

        await host._supersede_suspended(_HITL_FLOW_ID)

        job = await host.jobs.get_job(job_id)
        assert job.status == DurableJobStatus.IN_PROGRESS
        assert (job.job_metadata or {}).get("pending") == {"request_id": "req-1"}
        assert await host.jobs.unconsumed_signals(job_id) == []

    asyncio.run(scenario())


@pytest.mark.asyncio
async def test_resubmission_only_supersedes_the_callers_suspended_jobs(tmp_path):
    from lfx.cli.serve_durable import DurableServeWorkflowHost
    from lfx.services.durable.models import JobStatus as DurableJobStatus

    host = DurableServeWorkflowHost(_build_registry(), lambda: None, db_path=tmp_path / "owners.db")
    for owner in ("owner", "peer"):
        await host.jobs.create_job(job_id=owner, flow_id=_HITL_FLOW_ID, user_id=owner)
        await host.jobs.update_status(owner, DurableJobStatus.SUSPENDED)
        await host.jobs.update_metadata(owner, {"pending": {"request_id": f"req-{owner}"}})

    await host._supersede_suspended(_HITL_FLOW_ID, "peer")

    assert (await host.jobs.get_job("peer")).status == DurableJobStatus.CANCELLED
    assert (await host.jobs.get_job("owner")).status == DurableJobStatus.SUSPENDED
    assert await host.jobs.unconsumed_signals("owner") == []
    assert await host.pending_request("owner", "owner") == {"request_id": "req-owner"}


def test_resubmit_of_a_different_flow_leaves_the_pause_alone(client):
    suspended_job_id = _submit(client, _HITL_FLOW_ID)
    _wait_for_status(client, suspended_job_id, "suspended")

    other_job_id = _submit(client, _ECHO_FLOW_ID)
    _wait_for_status(client, other_job_id, "completed")

    assert _get_status(client, suspended_job_id)["status"] == "suspended"
    assert _pending_request(client, suspended_job_id)["request_id"]


def test_resume_completes_only_the_chosen_branch(client):
    job_id = _submit(client, _HITL_FLOW_ID)
    _wait_for_status(client, job_id, "suspended")
    pending = _pending_request(client, job_id)

    resp = client.post(
        f"/api/v2/workflows/{job_id}/resume",
        json={"request_id": pending["request_id"], "decision": {"action_id": "approve", "values": {}}},
        headers=_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "resuming"

    body = _wait_for_status(client, job_id, "completed")
    assert "co_approve" in body["outputs"]
    assert "co_reject" not in body["outputs"]


@pytest.mark.usefixtures("durable_db")
def test_resume_survives_process_restart():
    app = create_multi_serve_app(registry=_build_registry())
    with TestClient(app) as first_client:
        job_id = _submit(first_client, _HITL_FLOW_ID)
        _wait_for_status(first_client, job_id, "suspended")
        pending = _pending_request(first_client, job_id)

    restarted_app = create_multi_serve_app(registry=_build_registry())
    with TestClient(restarted_app) as second_client:
        assert _get_status(second_client, job_id)["status"] == "suspended"
        resp = second_client.post(
            f"/api/v2/workflows/{job_id}/resume",
            json={"request_id": pending["request_id"], "decision": {"action_id": "approve", "values": {}}},
            headers=_HEADERS,
        )
        assert resp.status_code == 200, resp.text
        body = _wait_for_status(second_client, job_id, "completed")
        assert "co_approve" in body["outputs"]
        assert "co_reject" not in body["outputs"]


def _backdate_pause(db_path, job_id: str, *, days: int) -> None:
    """Rewrite the suspended job's ``paused_at`` so the pending request is already expired."""
    stale = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with contextlib.closing(sqlite3.connect(db_path)) as conn, conn:
        row = conn.execute("SELECT job_metadata FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        meta = json.loads(row[0])
        meta["pending"]["paused_at"] = stale
        conn.execute("UPDATE jobs SET job_metadata = ? WHERE job_id = ?", (json.dumps(meta), job_id))


def test_late_resume_records_human_input_expired_event(client, durable_db):
    job_id = _submit(client, _HITL_FLOW_ID)
    _wait_for_status(client, job_id, "suspended")
    pending = _pending_request(client, job_id)
    _backdate_pause(durable_db, job_id, days=10)

    resp = client.post(
        f"/api/v2/workflows/{job_id}/resume",
        json={"request_id": pending["request_id"], "decision": {"action_id": "approve", "values": {}}},
        headers=_HEADERS,
    )
    assert resp.status_code == 200, resp.text

    body = _wait_for_status(client, job_id, "completed")
    assert body["outputs"] == {}, "expired with no fallback takes no branch"

    events = _read_events(client, job_id)
    expired = [event for event in events if event["event"] == "human_input_expired"]
    assert expired, f"no human_input_expired event; got {[e['event'] for e in events]}"
    payload = expired[0]["data"]
    assert payload["request_id"] == pending["request_id"]
    assert payload["requested_action"] == "approve"
    assert payload["rerouted_to"] == "__expired__"

    decision_events = [event for event in events if event["event"] == "human_input_decision"]
    assert decision_events
    assert decision_events[0]["data"]["action_id"] == "__expired__"
    assert expired[0]["seq"] < decision_events[0]["seq"]


def test_ontime_resume_records_no_expired_event(client):
    job_id = _submit(client, _HITL_FLOW_ID)
    _wait_for_status(client, job_id, "suspended")
    pending = _pending_request(client, job_id)

    resp = client.post(
        f"/api/v2/workflows/{job_id}/resume",
        json={"request_id": pending["request_id"], "decision": {"action_id": "approve", "values": {}}},
        headers=_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    _wait_for_status(client, job_id, "completed")

    events = _read_events(client, job_id)
    assert not [event for event in events if event["event"] == "human_input_expired"]


def test_events_endpoint_replays_completed_run(client):
    job_id = _submit(client, _ECHO_FLOW_ID)
    _wait_for_status(client, job_id, "completed")
    events = _read_events(client, job_id)
    assert events, "expected at least the terminal 'end' event"
    assert any(event["event"] == "end" for event in events)
    assert all(event["seq"] >= 1 for event in events)


def test_events_endpoint_streams_hitl_request_and_ends_at_suspend(client):
    job_id = _submit(client, _HITL_FLOW_ID)
    _wait_for_status(client, job_id, "suspended")
    events = _read_events(client, job_id)
    request_events = [event for event in events if event["event"] == "human_input_request"]
    assert request_events, events
    assert request_events[0]["data"].get("request_id")


def test_events_endpoint_resumes_from_last_event_id_after_resume(client):
    job_id = _submit(client, _HITL_FLOW_ID)
    _wait_for_status(client, job_id, "suspended")
    pending = _pending_request(client, job_id)

    before = _read_events(client, job_id)
    assert before
    last_seq = str(before[-1]["seq"])

    resp = client.post(
        f"/api/v2/workflows/{job_id}/resume",
        json={"request_id": pending["request_id"], "decision": {"action_id": "approve", "values": {}}},
        headers=_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    _wait_for_status(client, job_id, "completed")

    after = _read_events(client, job_id, last_event_id=last_seq)
    assert after, "reconnect from Last-Event-ID should deliver post-resume events"
    assert all(event["seq"] > int(last_seq) for event in after)
    assert any(event["event"] == "human_input_decision" for event in after)
    assert any(event["event"] == "end" for event in after)


def test_events_endpoint_unknown_job_404(client):
    resp = client.get(
        "/api/v2/workflows/00000000-0000-4000-8000-000000000000/events",
        headers=_HEADERS,
    )
    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == "JOB_NOT_FOUND"


def test_events_endpoint_requires_api_key(client):
    job_id = _submit(client, _ECHO_FLOW_ID)
    _wait_for_status(client, job_id, "completed")
    resp = client.get(f"/api/v2/workflows/{job_id}/events")
    assert resp.status_code == 401


def test_resume_unknown_job_404(client):
    resp = client.post(
        "/api/v2/workflows/00000000-0000-4000-8000-000000000000/resume",
        json={"request_id": "whatever", "decision": {"action_id": "approve"}},
        headers=_HEADERS,
    )
    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == "JOB_NOT_FOUND"


def test_resume_disallowed_decision_422(client):
    job_id = _submit(client, _HITL_FLOW_ID)
    _wait_for_status(client, job_id, "suspended")
    pending = _pending_request(client, job_id)
    resp = client.post(
        f"/api/v2/workflows/{job_id}/resume",
        json={"request_id": pending["request_id"], "decision": {"action_id": "not-a-real-option"}},
        headers=_HEADERS,
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "INVALID_DECISION"
    assert _get_status(client, job_id)["status"] == "suspended"


def test_resume_stale_request_id_409(client):
    job_id = _submit(client, _HITL_FLOW_ID)
    _wait_for_status(client, job_id, "suspended")
    resp = client.post(
        f"/api/v2/workflows/{job_id}/resume",
        json={"request_id": "stale-id", "decision": {"action_id": "approve"}},
        headers=_HEADERS,
    )
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "NOT_RESUMABLE"


def test_resume_completed_job_409(client):
    job_id = _submit(client, _ECHO_FLOW_ID)
    _wait_for_status(client, job_id, "completed")
    resp = client.post(
        f"/api/v2/workflows/{job_id}/resume",
        json={"request_id": "anything", "decision": {"action_id": "approve"}},
        headers=_HEADERS,
    )
    assert resp.status_code == 409


def test_stop_suspended_job_cancels(client):
    job_id = _submit(client, _HITL_FLOW_ID)
    _wait_for_status(client, job_id, "suspended")
    resp = client.post(
        "/api/v2/workflows/stop",
        json={"job_id": job_id},
        headers=_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    assert _get_status(client, job_id)["status"] == "cancelled"
    assert [event["event"] for event in _read_events(client, job_id)][-1] == "end"


def test_background_requires_api_key(client):
    resp = client.post(
        "/api/v2/workflows",
        json={"flow_id": _ECHO_FLOW_ID, "input_value": "x", "mode": "background"},
    )
    assert resp.status_code == 401


def test_failed_background_run_emits_error_and_end_events(tmp_path):
    from lfx.cli.serve_durable import DurableServeWorkflowHost
    from lfx.services.durable.models import JobStatus as DurableJobStatus

    host = DurableServeWorkflowHost(_build_registry(), lambda: None, db_path=tmp_path / "failure.db")

    async def scenario():
        job_id = "job-failure-events"
        owner = "worker-1"
        await host.jobs.create_job(job_id=job_id, flow_id=_ECHO_FLOW_ID, user_id="")
        assert await host.jobs.claim_queued_for_run(job_id, owner=owner)

        graph = _echo_graph()

        async def fail_process(**_kwargs):
            message = "component execution failed"
            raise RuntimeError(message)

        graph.process = fail_process
        await host._drive(job_id, graph, owner=owner)

        job = await host.jobs.get_job(job_id)
        events = await host.jobs.read_events(job_id)
        assert job.status == DurableJobStatus.FAILED
        assert job.error["error"] == "component execution failed"
        assert [event.event_type for event in events] == ["error", "end"]

    asyncio.run(scenario())
