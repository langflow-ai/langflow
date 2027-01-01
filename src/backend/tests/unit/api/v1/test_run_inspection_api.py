"""The run inspector API, against real trace and span rows.

Recorded runs are written by the real native tracer, so these tests pin the contract between
what the tracer stores and what the inspector reads. Spans recorded before component identity
existed are written as rows directly, the way older releases left them.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import status
from httpx import AsyncClient
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.traces.model import SpanStatus, SpanTable, TraceTable
from langflow.services.database.models.trigger.model import Trigger, TriggerEvent
from langflow.services.deps import get_settings_service, session_scope
from langflow.services.tracing.native import NativeTracer
from langflow.services.tracing.span_sorting import resolve_span_uuid

RUNS = "api/v1/monitor/runs"


@pytest.fixture(autouse=True)
def native_tracing(monkeypatch):
    monkeypatch.setenv("LANGFLOW_NATIVE_TRACING", "true")


def _record_url(run_id: UUID, component_id: str) -> str:
    return f"{RUNS}/{run_id}/components/{component_id}"


async def _flow(owner_id: UUID, *, nodes: tuple[str, ...] = ()) -> UUID:
    async with session_scope() as session:
        flow = Flow(
            name=f"run-inspector-{uuid4().hex}",
            user_id=owner_id,
            data={"nodes": [{"id": node_id, "data": {}} for node_id in nodes], "edges": []},
        )
        session.add(flow)
        await session.flush()
        return flow.id


async def _record_run(flow_id: UUID, builds: list[dict[str, Any]]) -> UUID:
    """Record a run through the real native tracer and flush it to the database.

    Each build is ``{"vertex": id, "inputs": {...}, "outputs": {...}}`` plus optional ``error``
    and ``logs``. ``"ended": False`` leaves the build without an end, like a terminal component
    whose end event lost the race with tracer teardown.
    """
    run_id = uuid4()
    tracer = NativeTracer(
        trace_name=f"Run - {flow_id}",
        trace_type="chain",
        project_name="run-inspector",
        trace_id=run_id,
        flow_id=str(flow_id),
    )
    for build in builds:
        vertex_id = build["vertex"]
        span_id = tracer.reserve_component_span(vertex_id)
        tracer.add_trace(
            span_id,
            f"{vertex_id} ({vertex_id})",
            "chain",
            build.get("inputs", {}),
            vertex=SimpleNamespace(id=vertex_id),
        )
        if build.get("ended", True):
            tracer.end_trace(
                span_id,
                vertex_id,
                outputs=build.get("outputs"),
                error=build.get("error"),
                logs=build.get("logs", ()),
            )
    tracer.end({}, {})
    await tracer.wait_for_flush()
    return run_id


async def _legacy_run(
    flow_id: UUID,
    spans: dict[str, dict[str, Any]],
    *,
    start_time: datetime | None = None,
    status: SpanStatus = SpanStatus.OK,
) -> UUID:
    """Write a run as releases before component identity stored it: no span attributes."""
    run_id = uuid4()
    started = start_time or datetime.now(timezone.utc)
    async with session_scope() as session:
        session.add(
            TraceTable(
                id=run_id,
                name=f"Run - {flow_id}",
                flow_id=flow_id,
                session_id=str(run_id),
                status=status,
                start_time=started,
                end_time=started + timedelta(seconds=1),
                total_latency_ms=1000,
            )
        )
        await session.flush()
        for span_id, fields in spans.items():
            session.add(
                SpanTable(
                    id=resolve_span_uuid(span_id, run_id),
                    trace_id=run_id,
                    name=span_id.split("#")[0],
                    status=SpanStatus.ERROR if fields.get("error") else SpanStatus.OK,
                    start_time=started,
                    end_time=started,
                    **fields,
                )
            )
    return run_id


class _FlowPermissions:
    """Grant a fixed set of flow actions, as a registered authorization plugin would."""

    def __init__(self, granted: set[str]) -> None:
        self.granted = granted

    async def supports_cross_user_fetch(self) -> bool:
        return True

    async def is_enabled(self) -> bool:
        return True

    async def enforce(self, *, user_id, domain, obj, act, context) -> bool:  # noqa: ARG002
        return act in self.granted


def _install_plugin(monkeypatch: pytest.MonkeyPatch, granted: set[str]) -> None:
    from langflow.services.authorization import fetch, guards

    plugin = _FlowPermissions(granted)
    monkeypatch.setattr(get_settings_service().auth_settings, "AUTHZ_ENABLED", True)
    monkeypatch.setattr(fetch, "get_authorization_service", lambda: plugin)
    monkeypatch.setattr(guards, "get_authorization_service", lambda: plugin)


# ---------------------------------------------------------------------------
# One component in one run
# ---------------------------------------------------------------------------


async def test_the_owner_reads_what_a_component_received_and_returned(
    client: AsyncClient, logged_in_headers, active_user
):
    flow_id = await _flow(active_user.id)
    run_id = await _record_run(
        flow_id,
        [
            {
                "vertex": "ChatInput-ab12c",
                "inputs": {"input_value": "hi", "sender": "", "openai_api_key": "**********"},
                "outputs": {"message": {"text": "hi", "files": []}},
            }
        ],
    )

    response = await client.get(
        _record_url(run_id, "ChatInput-ab12c"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )

    assert response.status_code == status.HTTP_200_OK, response.text
    body = response.json()
    assert body["state"] == "recorded"
    assert body["resolved_by"] == "attribute"
    assert body["run"]["status"] == "ok"
    [execution] = body["executions"]
    assert execution["execution"] == 1
    assert execution["outputs_recorded"] is True
    assert execution["inputs"]["value"] == {"input_value": "hi", "sender": "", "openai_api_key": None}
    assert execution["inputs"]["annotations"] == [
        {"path": ["openai_api_key"], "kind": "redacted", "original_length": None}
    ]
    assert execution["outputs"]["value"] == {"message": {"text": "hi", "files": []}}
    assert "**********" not in response.text


async def test_read_side_masking_covers_spans_recorded_before_component_masking(
    client: AsyncClient, logged_in_headers, active_user
):
    flow_id = await _flow(active_user.id)
    run_id = await _legacy_run(
        flow_id,
        {
            "OpenAIModel-k1": {
                "inputs": {"api_key": "plaintext-credential", "model_name": "gpt-4o"},  # pragma: allowlist secret
                "outputs": {"text_output": "answer", "auth": {"bearer": "plaintext-credential"}},
            }
        },
    )

    response = await client.get(
        _record_url(run_id, "OpenAIModel-k1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )

    assert response.status_code == status.HTTP_200_OK, response.text
    assert "plaintext-credential" not in response.text
    [execution] = response.json()["executions"]
    assert execution["inputs"]["value"] == {"api_key": None, "model_name": "gpt-4o"}
    assert execution["outputs"]["value"] == {"text_output": "answer", "auth": None}


async def test_long_values_are_truncated_to_the_server_limits(
    client: AsyncClient, logged_in_headers, active_user, monkeypatch
):
    settings = get_settings_service().settings
    monkeypatch.setattr(settings, "max_text_length", 5)
    monkeypatch.setattr(settings, "max_items_length", 2)
    flow_id = await _flow(active_user.id)
    run_id = await _record_run(
        flow_id, [{"vertex": "Parser-1", "inputs": {"rows": [1, 2, 3, 4]}, "outputs": {"text": "abcdefgh"}}]
    )

    response = await client.get(
        _record_url(run_id, "Parser-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )

    [execution] = response.json()["executions"]
    assert execution["inputs"]["value"] == {"rows": [1, 2]}
    assert execution["inputs"]["annotations"] == [{"path": ["rows"], "kind": "truncated", "original_length": 4}]
    assert execution["outputs"]["value"] == {"text": "abcde"}
    assert execution["outputs"]["annotations"] == [{"path": ["text"], "kind": "truncated", "original_length": 8}]


async def test_error_text_gets_the_same_mask_and_length_rules_as_other_values(
    client: AsyncClient, logged_in_headers, active_user, monkeypatch
):
    monkeypatch.setattr(get_settings_service().settings, "max_text_length", 10)
    flow_id = await _flow(active_user.id)
    run_id = await _record_run(
        flow_id,
        [
            {"vertex": "Fetch-1", "outputs": {}, "error": RuntimeError("GET https://api.example/v1?key=abc failed")},
            {"vertex": "Masked-1", "outputs": {}, "error": RuntimeError("**********")},
        ],
    )

    long_error = await client.get(
        _record_url(run_id, "Fetch-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )
    masked_error = await client.get(
        _record_url(run_id, "Masked-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )

    [long_execution] = long_error.json()["executions"]
    assert long_execution["error"] == {
        "value": "GET https:",
        "annotations": [{"path": [], "kind": "truncated", "original_length": 41}],
    }
    assert "key=abc" not in long_error.text
    [masked_execution] = masked_error.json()["executions"]
    assert masked_execution["error"] == {
        "value": None,
        "annotations": [{"path": [], "kind": "redacted", "original_length": None}],
    }


async def test_each_build_of_a_looped_component_is_its_own_execution(
    client: AsyncClient, logged_in_headers, active_user
):
    flow_id = await _flow(active_user.id)
    run_id = await _record_run(
        flow_id,
        [
            {"vertex": "Echo-1", "inputs": {"row": row}, "outputs": {"echo": f"Echo {row}"}}
            for row in ("one", "two", "three")
        ],
    )

    response = await client.get(
        _record_url(run_id, "Echo-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )

    assert response.json()["execution_count"] == 3
    executions = response.json()["executions"]
    assert [e["execution"] for e in executions] == [1, 2, 3]
    assert [e["outputs"]["value"]["echo"] for e in executions] == ["Echo one", "Echo two", "Echo three"]


async def test_one_build_of_a_looped_component_can_be_read_on_its_own(
    client: AsyncClient, logged_in_headers, active_user
):
    flow_id = await _flow(active_user.id)
    run_id = await _record_run(
        flow_id,
        [
            {"vertex": "Echo-1", "inputs": {"row": row}, "outputs": {"echo": f"Echo {row}"}}
            for row in ("one", "two", "three")
        ],
    )
    params = {"flow_id": str(flow_id)}

    second = await client.get(
        _record_url(run_id, "Echo-1"), params={**params, "execution": 2}, headers=logged_in_headers
    )
    past_the_end = await client.get(
        _record_url(run_id, "Echo-1"), params={**params, "execution": 4}, headers=logged_in_headers
    )
    zero = await client.get(_record_url(run_id, "Echo-1"), params={**params, "execution": 0}, headers=logged_in_headers)

    assert second.status_code == status.HTTP_200_OK, second.text
    assert second.json()["execution_count"] == 3
    [execution] = second.json()["executions"]
    assert execution["execution"] == 2
    assert execution["outputs"]["value"] == {"echo": "Echo two"}
    assert past_the_end.json()["state"] == "recorded"
    assert past_the_end.json()["execution_count"] == 3
    assert past_the_end.json()["executions"] == []
    assert zero.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


async def test_legacy_spans_resolve_through_their_derived_span_ids(client: AsyncClient, logged_in_headers, active_user):
    flow_id = await _flow(active_user.id)
    run_id = await _legacy_run(
        flow_id,
        {
            "Echo-1": {"inputs": {"row": "one"}, "outputs": {"echo": "Echo one"}},
            "Echo-1#2": {"inputs": {"row": "two"}, "outputs": {"echo": "Echo two"}},
            "Echo-10": {"inputs": {"row": "not this one"}, "outputs": {"echo": "other"}},
        },
    )

    response = await client.get(
        _record_url(run_id, "Echo-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )

    body = response.json()
    assert body["state"] == "recorded"
    assert body["resolved_by"] == "derived_span_id"
    assert [(e["execution"], e["inputs"]["value"]["row"]) for e in body["executions"]] == [(1, "one"), (2, "two")]


async def test_a_component_without_a_span_did_not_run(client: AsyncClient, logged_in_headers, active_user):
    flow_id = await _flow(active_user.id)
    run_id = await _record_run(flow_id, [{"vertex": "ChatInput-1", "outputs": {"message": "hi"}}])

    response = await client.get(
        _record_url(run_id, "ChatOutput-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["state"] == "not_executed"
    assert body["run"]["status"] == "ok"
    assert body["execution_count"] == 0
    assert body["executions"] == []


async def test_a_run_without_a_trace_yet_is_reported_as_not_found_so_the_client_can_retry(
    client: AsyncClient, logged_in_headers, active_user
):
    flow_id = await _flow(active_user.id)

    response = await client.get(
        _record_url(uuid4(), "ChatInput-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["state"] == "run_not_found"
    assert response.json()["run"] is None


async def test_a_build_that_never_reported_a_result_is_not_mistaken_for_an_empty_one(
    client: AsyncClient, logged_in_headers, active_user
):
    flow_id = await _flow(active_user.id)
    run_id = await _record_run(
        flow_id,
        [
            {"vertex": "Note-1", "outputs": {}},
            {"vertex": "ChatOutput-1", "inputs": {"input_value": "bye"}, "ended": False},
        ],
    )

    empty = await client.get(_record_url(run_id, "Note-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers)
    unended = await client.get(
        _record_url(run_id, "ChatOutput-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )

    [empty_execution] = empty.json()["executions"]
    assert empty_execution["outputs_recorded"] is True
    assert empty_execution["outputs"]["value"] == {}
    [unended_execution] = unended.json()["executions"]
    assert unended_execution["outputs_recorded"] is False
    assert unended_execution["outputs"]["value"] is None
    assert unended_execution["inputs"]["value"] == {"input_value": "bye"}


async def test_an_output_named_error_stays_separate_from_the_merged_error(
    client: AsyncClient, logged_in_headers, active_user
):
    flow_id = await _flow(active_user.id)
    run_id = await _record_run(
        flow_id,
        [
            {"vertex": "Validator-1", "outputs": {"error": "field is optional"}},
            {
                "vertex": "Failing-1",
                "outputs": {"partial": "kept"},
                "error": ValueError("boom"),
                "logs": [{"message": "started", "type": "text"}],
            },
        ],
    )

    named = await client.get(
        _record_url(run_id, "Validator-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )
    failed = await client.get(
        _record_url(run_id, "Failing-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )

    [named_execution] = named.json()["executions"]
    assert named_execution["error"] == {"value": None, "annotations": []}
    assert named_execution["outputs"]["value"] == {"error": "field is optional"}
    [failed_execution] = failed.json()["executions"]
    assert failed_execution["status"] == "error"
    assert failed_execution["error"] == {"value": "boom", "annotations": []}
    assert failed_execution["outputs"]["value"] == {"partial": "kept"}
    assert failed_execution["logs"]["value"] == [{"message": "started", "type": "text"}]


async def test_an_output_named_logs_stays_separate_from_the_component_logs(
    client: AsyncClient, logged_in_headers, active_user
):
    flow_id = await _flow(active_user.id)
    run_id = await _record_run(
        flow_id,
        [
            {
                "vertex": "Audit-1",
                "outputs": {"logs": "an output value"},
                "logs": [{"message": "audited", "type": "text"}],
            }
        ],
    )

    response = await client.get(
        _record_url(run_id, "Audit-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )

    [execution] = response.json()["executions"]
    assert execution["outputs"]["value"] == {"logs": "an output value"}
    assert execution["logs"]["value"] == [{"message": "audited", "type": "text"}]


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------


async def test_a_flow_the_caller_cannot_read_answers_404_on_both_routes(
    client: AsyncClient, logged_in_headers, user_two
):
    flow_id = await _flow(user_two.id)
    run_id = await _record_run(flow_id, [{"vertex": "ChatInput-1", "outputs": {"message": "private"}}])

    listed = await client.get(RUNS, params={"flow_id": str(flow_id)}, headers=logged_in_headers)
    record = await client.get(
        _record_url(run_id, "ChatInput-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )

    assert listed.status_code == status.HTTP_404_NOT_FOUND
    assert record.status_code == status.HTTP_404_NOT_FOUND
    assert "private" not in record.text


async def test_an_unknown_flow_answers_404(client: AsyncClient, logged_in_headers):
    listed = await client.get(RUNS, params={"flow_id": str(uuid4())}, headers=logged_in_headers)
    record = await client.get(
        _record_url(uuid4(), "ChatInput-1"), params={"flow_id": str(uuid4())}, headers=logged_in_headers
    )

    assert listed.status_code == status.HTTP_404_NOT_FOUND
    assert record.status_code == status.HTTP_404_NOT_FOUND


async def test_a_run_of_another_flow_does_not_read_through_a_readable_flow(
    client: AsyncClient, logged_in_headers, active_user, user_two
):
    readable_flow = await _flow(active_user.id)
    foreign_flow = await _flow(user_two.id)
    foreign_run = await _record_run(foreign_flow, [{"vertex": "ChatInput-1", "outputs": {"message": "private"}}])

    response = await client.get(
        _record_url(foreign_run, "ChatInput-1"), params={"flow_id": str(readable_flow)}, headers=logged_in_headers
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert "private" not in response.text


async def test_the_routes_require_authentication(client: AsyncClient):
    listed = await client.get(RUNS, params={"flow_id": str(uuid4())})
    record = await client.get(_record_url(uuid4(), "ChatInput-1"), params={"flow_id": str(uuid4())})

    assert listed.status_code in {status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN}
    assert record.status_code in {status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN}


async def test_a_reader_granted_by_a_plugin_sees_runs_of_a_flow_they_do_not_own(
    client: AsyncClient, logged_in_headers, user_two, monkeypatch
):
    flow_id = await _flow(user_two.id)
    run_id = await _record_run(flow_id, [{"vertex": "ChatInput-1", "outputs": {"message": "shared"}}])
    _install_plugin(monkeypatch, {"read"})

    listed = await client.get(RUNS, params={"flow_id": str(flow_id)}, headers=logged_in_headers)
    record = await client.get(
        _record_url(run_id, "ChatInput-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )

    assert listed.status_code == status.HTTP_200_OK, listed.text
    assert [run["run_id"] for run in listed.json()["runs"]] == [str(run_id)]
    assert record.status_code == status.HTTP_200_OK, record.text
    assert record.json()["executions"][0]["outputs"]["value"] == {"message": "shared"}


async def test_a_reader_who_does_not_own_the_flow_gets_a_generic_error_message(
    client: AsyncClient, logged_in_headers, user_two, monkeypatch
):
    flow_id = await _flow(user_two.id)
    run_id = await _record_run(
        flow_id,
        [
            {"vertex": "Fetch-1", "outputs": {}, "error": RuntimeError("GET https://api.example/v1?key=abc failed")},
            {"vertex": "ChatInput-1", "outputs": {"message": "shared"}},
        ],
    )
    _install_plugin(monkeypatch, {"read"})

    failed = await client.get(
        _record_url(run_id, "Fetch-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )
    succeeded = await client.get(
        _record_url(run_id, "ChatInput-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )

    assert failed.status_code == status.HTTP_200_OK, failed.text
    assert "api.example" not in failed.text
    [failed_execution] = failed.json()["executions"]
    assert failed_execution["status"] == "error"
    assert failed_execution["error"] == {"value": "Workflow execution failed.", "annotations": []}
    [succeeded_execution] = succeeded.json()["executions"]
    assert succeeded_execution["error"] == {"value": None, "annotations": []}


async def test_a_plugin_denial_answers_404_not_403(client: AsyncClient, logged_in_headers, user_two, monkeypatch):
    flow_id = await _flow(user_two.id)
    run_id = await _record_run(flow_id, [{"vertex": "ChatInput-1", "outputs": {"message": "private"}}])
    _install_plugin(monkeypatch, set())

    listed = await client.get(RUNS, params={"flow_id": str(flow_id)}, headers=logged_in_headers)
    record = await client.get(
        _record_url(run_id, "ChatInput-1"), params={"flow_id": str(flow_id)}, headers=logged_in_headers
    )

    assert listed.status_code == status.HTTP_404_NOT_FOUND
    assert record.status_code == status.HTTP_404_NOT_FOUND


# ---------------------------------------------------------------------------
# Runs of a flow
# ---------------------------------------------------------------------------


async def test_runs_list_newest_first_pages_with_before_and_names_their_components(
    client: AsyncClient, logged_in_headers, active_user
):
    flow_id = await _flow(active_user.id, nodes=("ChatInput-1", "ChatOutput-1"))
    started = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    oldest = await _legacy_run(flow_id, {"ChatInput-1": {"inputs": {}, "outputs": {}}}, start_time=started)
    middle = await _legacy_run(
        flow_id,
        {"ChatInput-1": {"inputs": {}, "outputs": {}}, "ChatOutput-1": {"inputs": {}, "outputs": {}}},
        start_time=started + timedelta(minutes=1),
        status=SpanStatus.ERROR,
    )
    newest = await _record_run(flow_id, [{"vertex": "ChatInput-1", "outputs": {"message": "hi"}}])

    first = await client.get(RUNS, params={"flow_id": str(flow_id), "limit": 2}, headers=logged_in_headers)

    assert first.status_code == status.HTTP_200_OK, first.text
    page = first.json()
    assert [run["run_id"] for run in page["runs"]] == [str(newest), str(middle)]
    assert page["runs"][0]["component_ids"] == ["ChatInput-1"]
    assert page["runs"][1]["component_ids"] == ["ChatInput-1", "ChatOutput-1"]
    assert page["runs"][1]["status"] == "error"
    assert page["runs"][1]["latency_ms"] == 1000
    assert page["next_before"] is not None

    second = await client.get(
        RUNS, params={"flow_id": str(flow_id), "limit": 2, "before": page["next_before"]}, headers=logged_in_headers
    )

    assert [run["run_id"] for run in second.json()["runs"]] == [str(oldest)]
    assert second.json()["next_before"] is None
    assert second.json()["next_before_run_id"] is None


async def test_runs_that_share_a_start_time_are_not_skipped_across_pages(
    client: AsyncClient, logged_in_headers, active_user
):
    flow_id = await _flow(active_user.id)
    started = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    same_start = [await _legacy_run(flow_id, {}, start_time=started) for _ in range(3)]
    expected = [str(run_id) for run_id in sorted(same_start, reverse=True)]

    first = await client.get(RUNS, params={"flow_id": str(flow_id), "limit": 2}, headers=logged_in_headers)
    page = first.json()
    second = await client.get(
        RUNS,
        params={
            "flow_id": str(flow_id),
            "limit": 2,
            "before": page["next_before"],
            "before_run_id": page["next_before_run_id"],
        },
        headers=logged_in_headers,
    )

    assert [run["run_id"] for run in page["runs"]] == expected[:2]
    assert page["next_before_run_id"] == expected[1]
    assert [run["run_id"] for run in second.json()["runs"]] == expected[2:]
    assert second.json()["next_before"] is None


async def test_a_run_id_cursor_needs_a_start_time(client: AsyncClient, logged_in_headers, active_user):
    flow_id = await _flow(active_user.id)

    response = await client.get(
        RUNS, params={"flow_id": str(flow_id), "before_run_id": str(uuid4())}, headers=logged_in_headers
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


async def test_runs_list_names_the_trigger_event_that_started_a_run(
    client: AsyncClient, logged_in_headers, active_user
):
    flow_id = await _flow(active_user.id)
    triggered = await _record_run(flow_id, [{"vertex": "Webhook-1", "outputs": {"data": {}}}])
    manual = await _record_run(flow_id, [{"vertex": "ChatInput-1", "outputs": {"message": "hi"}}])
    async with session_scope() as session:
        trigger = Trigger(flow_id=flow_id, user_id=active_user.id, name="Hook", kind="webhook", state="active")
        session.add(trigger)
        await session.flush()
        event = TriggerEvent(trigger_id=trigger.id, dedupe_key="delivery-1", state="dispatched", job_id=triggered)
        session.add(event)
        await session.flush()
        event_id = event.id

    response = await client.get(RUNS, params={"flow_id": str(flow_id)}, headers=logged_in_headers)

    by_run = {run["run_id"]: run["trigger_event_id"] for run in response.json()["runs"]}
    assert by_run == {str(triggered): str(event_id), str(manual): None}


async def test_runs_list_of_a_flow_without_runs_is_empty(client: AsyncClient, logged_in_headers, active_user):
    flow_id = await _flow(active_user.id)

    response = await client.get(RUNS, params={"flow_id": str(flow_id)}, headers=logged_in_headers)

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"runs": [], "next_before": None, "next_before_run_id": None}
