"""Replacement outcomes commit with their receipts and remain unique across retries."""

from __future__ import annotations

import asyncio
import csv
import io
import json
from collections import Counter
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from langflow.api.v1 import projects as projects_module
from langflow.api.v1.schemas.replacement_operations import ProjectReplacementRequest
from langflow.services.audit.details import DESCRIPTION_LIMIT
from langflow.services.authorization.audit import AUDIT_EVENT_DECISION, audit_decision
from langflow.services.authorization.refusal import mark_authorization_refusal
from langflow.services.database.models.audit_event.model import AuditEvent
from langflow.services.database.models.auth.authz import AuthzAuditLog
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.folder.model import Folder
from langflow.services.database.models.project_replacement_operation import ProjectReplacementOperation
from langflow.services.deps import get_db_service, get_settings_service, get_storage_service, session_scope
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy.exc import OperationalError
from sqlmodel import delete, select

from .audit_helpers import enabled_audit, events_for

pytestmark = pytest.mark.usefixtures("audit_on")
GRAPH = {"nodes": [], "edges": [], "private_marker": "must not reach audit details"}


@pytest.fixture
def audit_on(client):  # noqa: ARG001
    """Enable audit persistence for each replacement API case."""
    yield from enabled_audit()


async def _seed_project(user, project_id, *, flows=()):
    """Seed the prior state without generating unrelated API audit events."""
    name = f"deployment-{uuid4().hex[:12]}"
    async with session_scope() as session:
        session.add(Folder(id=project_id, name=name, description="before", user_id=user.id))
        await session.flush()
        for flow in flows:
            session.add(Flow(**flow, folder_id=project_id, user_id=user.id))
    return name


def _flow(name):
    """Build a distinct flow whose private graph data must stay outside audits."""
    return {"id": str(uuid4()), "name": name, "data": GRAPH}


def _url(project_id, operation_id=None):
    """Address a replacement operation, reusing its ID when supplied."""
    return f"api/v1/projects/{project_id}/replacement-operations/{operation_id or uuid4()}"


@pytest.mark.parametrize("create", [True, False])
@pytest.mark.parametrize("deleted", [True, False])
async def test_expired_receipt_retry_retains_name_in_audit_export(
    client, active_super_user, logged_in_headers_super_user, monkeypatch, create, deleted
):
    """Keep expired failures searchable after either creation, replacement, or deletion."""
    project_id, operation_id = uuid4(), uuid4()
    name = f"deployment-{uuid4().hex[:12]}" if create else await _seed_project(active_super_user, project_id)
    body = {"description": "committed", "flows": [_flow("committed-flow")]}
    if create:
        body["project_name"] = name
    url = _url(project_id, operation_id)
    response = await client.put(url, json=body, headers=logged_in_headers_super_user)
    assert response.status_code == 200, response.text
    async with session_scope() as session:
        receipt = await session.get(ProjectReplacementOperation, (project_id, operation_id))
        receipt.result = None
        receipt.project_name = None
        session.add(receipt)
    if deleted:
        removed = await client.delete(f"api/v1/projects/{project_id}", headers=logged_in_headers_super_user)
        assert removed.status_code == 204, removed.text

    fallback_log = AsyncMock()
    monkeypatch.setattr(projects_module.logger, "ainfo", fallback_log)
    retry = await client.put(url, json=body, headers=logged_in_headers_super_user)
    assert retry.status_code == 410, retry.text
    assert retry.headers["X-Langflow-Error-Code"] == "replacement_receipt_expired"
    events = await events_for(project_id)
    success, failure = events[0], events[-1]
    assert success.result == "succeeded"
    assert (failure.resource_name, failure.result, failure.error_code) == (name, "failed", "CONSTRAINT_VIOLATION")
    exported = await client.get(
        "api/v1/audits/export",
        params={"q": name, "source": "resource", "format": "ndjson"},
        headers=logged_in_headers_super_user,
    )
    assert exported.status_code == 200, exported.text
    assert str(failure.id) in {json.loads(line)["id"] for line in exported.text.splitlines()}
    fallback_calls = [call for call in fallback_log.call_args_list if "Expired replacement receipt" in call.args[0]]
    assert len(fallback_calls) == int(deleted)
    if deleted:
        assert fallback_calls[0].args[1:] == (project_id, operation_id)
    async with session_scope() as session:
        project = await session.get(Folder, project_id)
        if deleted:
            assert project is None
        else:
            assert project.description == "committed"
        assert (await session.get(ProjectReplacementOperation, (project_id, operation_id))).result is None


async def test_pruned_receipt_keeps_original_project_name(
    client, active_super_user, logged_in_headers_super_user, monkeypatch
):
    project_id, operation_id = uuid4(), uuid4()
    name = await _seed_project(active_super_user, project_id)
    url = _url(project_id, operation_id)
    body = {"description": "committed", "flows": []}
    headers = logged_in_headers_super_user
    response = await client.put(url, json=body, headers=headers)
    assert response.status_code == 200, response.text

    async with session_scope() as session:
        project = await session.get(Folder, project_id)
        project.name = f"renamed-{project_id.hex}"
        session.add(project)

    monkeypatch.setattr(projects_module, "_MAX_REPLACEMENT_RECEIPTS_PER_PROJECT", 1)
    for _ in range(2):
        replacement = await client.put(_url(project_id), json=body, headers=headers)
        assert replacement.status_code == 200, replacement.text

    removed = await client.delete(f"api/v1/projects/{project_id}", headers=headers)
    assert removed.status_code == 204, removed.text
    async with session_scope() as session:
        receipt = await session.get(ProjectReplacementOperation, (project_id, operation_id))
        assert receipt.result is None
        assert receipt.project_name == name
        await session.exec(delete(AuditEvent).where(AuditEvent.resource_id == project_id))

    retry = await client.put(url, json={**body, "project_name": "untrusted retry name"}, headers=headers)
    assert retry.status_code == 410, retry.text
    [failure] = await events_for(project_id)
    assert (failure.resource_name, failure.result, failure.error_code) == (name, "failed", "CONSTRAINT_VIOLATION")

    exported = await client.get(
        "api/v1/audits/export",
        params={"q": name, "source": "resource", "resource_type": "project", "format": "csv"},
        headers=headers,
    )
    assert exported.status_code == 200, exported.text
    assert [(row["id"], row["resource_name"]) for row in csv.DictReader(io.StringIO(exported.text))] == [
        (str(failure.id), name)
    ]


async def test_expired_receipt_warns_when_project_and_audit_history_are_gone(
    client, active_user, logged_in_headers, monkeypatch
):
    """Retain the failed event by ID without trusting a retry's attempted name."""
    project_id, operation_id = uuid4(), uuid4()
    await _seed_project(active_user, project_id)
    url = _url(project_id, operation_id)
    body = {"description": "committed", "flows": []}
    response = await client.put(url, json=body, headers=logged_in_headers)
    assert response.status_code == 200, response.text
    removed = await client.delete(f"api/v1/projects/{project_id}", headers=logged_in_headers)
    assert removed.status_code == 204, removed.text
    async with session_scope() as session:
        receipt = await session.get(ProjectReplacementOperation, (project_id, operation_id))
        receipt.result = None
        receipt.project_name = None
        session.add(receipt)
        await session.exec(delete(AuditEvent).where(AuditEvent.resource_id == project_id))
    warning_log = AsyncMock()
    monkeypatch.setattr(projects_module.logger, "awarning", warning_log)

    retry = await client.put(url, json={**body, "project_name": "untrusted retry name"}, headers=logged_in_headers)
    assert retry.status_code == 410, retry.text
    [failure] = await events_for(project_id)
    assert (failure.resource_name, failure.result, failure.error_code) == (None, "failed", "CONSTRAINT_VIOLATION")
    warnings = [call for call in warning_log.call_args_list if "no project name remains" in call.args[0]]
    assert len(warnings) == 1
    assert warnings[0].args[1:] == (project_id, operation_id)


async def test_committed_hook_failure_on_replay_keeps_the_original_audit_outcome(
    client, active_user, logged_in_headers, monkeypatch
):
    from langflow.services import replacement_hooks

    project_id = uuid4()
    await _seed_project(active_user, project_id)
    url = _url(project_id)
    body = {"description": "saved", "flows": []}
    assert (await client.put(url, json=body, headers=logged_in_headers)).status_code == 200

    async def unavailable(_context):
        raise HTTPException(status_code=503, detail="policy unavailable")

    monkeypatch.setattr(replacement_hooks, "_replacement_committed_hooks", [unavailable])
    assert (await client.put(url, json=body, headers=logged_in_headers)).status_code == 503
    [event] = await events_for(project_id, resource_type="project")
    assert event.result == "succeeded"


@pytest.mark.parametrize("create", [True, False])
async def test_replacement_records_one_project_event_and_replays_without_more_events(
    client, active_user, logged_in_headers, create
):
    """Commit one outcome, replay it unchanged, and record conflicting reuse separately."""
    project_id = uuid4()
    name = f"deployment-{uuid4().hex[:12]}" if create else await _seed_project(active_user, project_id)
    flow = _flow("first")
    body = {"description": "d" * (DESCRIPTION_LIMIT + 1), "flows": [flow]}
    if create:
        body["project_name"] = name
    url = _url(project_id)

    response = await client.put(url, json=body, headers=logged_in_headers)
    assert response.status_code == 200, response.text
    [event] = await events_for(project_id, resource_type="project")
    assert (event.action, event.operation, event.event_type, event.result) == (
        "project:create" if create else "project:write",
        "create" if create else "replace",
        "action",
        "succeeded",
    )
    assert event.resource_name == name
    assert event.user_id == active_user.id
    assert event.request_id is not None
    assert event.details == {
        "schema_version": 1,
        "description": "d" * DESCRIPTION_LIMIT,
        "flows": {
            "before_count": 0,
            "after_count": 1,
            "updated_count": 0,
            "changes": [{"id": flow["id"], "name": "first", "change": "added"}],
            "truncated": False,
        },
    }
    [flow_event] = await events_for(flow["id"], resource_type="flow")
    assert (flow_event.action, flow_event.operation, flow_event.result) == ("flow:create", "create", "succeeded")
    assert flow_event.request_id == event.request_id
    assert "private_marker" not in str(flow_event.details)

    replay = await client.put(url, json=body, headers=logged_in_headers)
    receipt = await client.get(url, headers=logged_in_headers)
    assert replay.status_code == receipt.status_code == 200
    assert replay.json() == receipt.json() == response.json()
    assert [row.id for row in await events_for(project_id)] == [event.id]
    assert [row.id for row in await events_for(flow["id"])] == [flow_event.id]

    conflict = await client.put(url, json={**body, "description": "different"}, headers=logged_in_headers)
    assert conflict.status_code == 409
    success, failure = await events_for(project_id)
    assert success.id == event.id
    assert (failure.result, failure.error_code) == ("failed", "CONSTRAINT_VIOLATION")
    assert failure.operation == event.operation
    assert len(await events_for(flow["id"])) == 1


async def _project_decisions(user_id):
    async with session_scope() as session:
        return (
            await session.exec(
                select(AuthzAuditLog).where(AuthzAuditLog.user_id == user_id, AuthzAuditLog.resource_type == "project")
            )
        ).all()


@pytest.mark.parametrize("create", [True, False])
async def test_replacement_persists_durable_decisions_without_a_second_writer(
    client, active_user, logged_in_headers, monkeypatch, create
):
    settings = get_settings_service().auth_settings
    monkeypatch.setattr(settings, "AUTHZ_AUDIT_ENABLED", True)
    monkeypatch.setattr(settings, "AUTHZ_AUDIT_DURABLE", True)
    project_id = uuid4()
    name = f"deployment-{uuid4().hex[:12]}" if create else await _seed_project(active_user, project_id)
    original = projects_module.ensure_project_permission

    async def guard(user, act, **kwargs):
        await original(user, act, **kwargs)
        await audit_decision(user_id=user.id, action="project:guard_test", obj=f"project:{project_id}", result="allow")

    monkeypatch.setattr(projects_module, "ensure_project_permission", guard)
    body = {"description": "saved", "flows": [_flow("first")]}
    if create:
        body["project_name"] = name
    operation_id = uuid4()
    url = _url(project_id, operation_id)
    assert not projects_module.registered_replacement_committed_hooks()
    wrote = await asyncio.wait_for(client.put(url, json=body, headers=logged_in_headers), timeout=8)
    assert wrote.status_code == 200, wrote.text
    replay = await asyncio.wait_for(client.put(url, json=body, headers=logged_in_headers), timeout=8)
    assert replay.status_code == 200, replay.text
    assert replay.json() == wrote.json()
    assert len(await events_for(project_id, resource_type="project")) == 1
    decisions = await _project_decisions(active_user.id)
    assert sum(row.action == "project:guard_test" and row.resource_id == project_id for row in decisions) == 3
    expected = Counter(
        {
            ("project:create", None) if create else ("project:write", project_id): 1,
            ("project:read", project_id): 1,
        }
    )
    expected["project:write", project_id] += 1
    real_decisions = [row for row in decisions if row.action != "project:guard_test"]
    assert Counter((row.action, row.resource_id) for row in real_decisions) == expected
    assert all(row.details["event"] == AUDIT_EVENT_DECISION for row in real_decisions)

    conflict = await client.put(url, json={**body, "description": "different"}, headers=logged_in_headers)
    assert conflict.status_code == 409, conflict.text
    assert conflict.headers["X-Langflow-Error-Code"] == "replacement_operation_id_conflict"
    async with session_scope() as session:
        receipt = await session.get(ProjectReplacementOperation, (project_id, operation_id))
        receipt.result = None
    expired = await client.put(url, json=body, headers=logged_in_headers)
    assert expired.status_code == 410, expired.text
    assert expired.headers["X-Langflow-Error-Code"] == "replacement_receipt_expired"

    decisions = await _project_decisions(active_user.id)
    assert sum(row.action == "project:guard_test" and row.resource_id == project_id for row in decisions) == 5
    expected["project:write", project_id] += 2
    real_decisions = [row for row in decisions if row.action != "project:guard_test"]
    assert Counter((row.action, row.resource_id) for row in real_decisions) == expected
    assert all(row.details["event"] == AUDIT_EVENT_DECISION for row in real_decisions)


async def test_replacement_name_conflict_preserves_the_create_decision(
    client, active_user, logged_in_headers, monkeypatch
):
    settings = get_settings_service().auth_settings
    monkeypatch.setattr(settings, "AUTHZ_AUDIT_ENABLED", True)
    monkeypatch.setattr(settings, "AUTHZ_AUDIT_DURABLE", True)
    name = await _seed_project(active_user, uuid4())
    response = await client.put(
        _url(uuid4()),
        json={"project_name": name, "description": "duplicate", "flows": [_flow("first")]},
        headers=logged_in_headers,
    )
    assert response.status_code == 409, response.text
    assert response.headers["X-Langflow-Error-Code"] == "replacement_project_name_conflict"
    [decision] = await _project_decisions(active_user.id)
    assert (decision.action, decision.result, decision.resource_id) == ("project:create", "allow", None)
    assert decision.details["event"] == AUDIT_EVENT_DECISION


async def test_replacement_records_added_updated_and_removed_flows(client, active_user, logged_in_headers):
    """Record each committed flow change with the same replacement request ID."""
    project_id = uuid4()
    kept, removed, added = _flow("original"), _flow("removed"), _flow("added")
    await _seed_project(
        active_user, project_id, flows=[{**kept, "id": UUID(kept["id"])}, {**removed, "id": UUID(removed["id"])}]
    )

    response = await client.put(
        _url(project_id),
        json={"description": None, "flows": [{**kept, "name": "updated"}, added]},
        headers=logged_in_headers,
    )
    assert response.status_code == 200, response.text
    [event] = await events_for(project_id)
    assert event.details["description"] is None
    summary = event.details["flows"]
    assert (summary["before_count"], summary["after_count"], summary["updated_count"]) == (2, 2, 1)
    assert {(change["id"], change["name"], change["change"]) for change in summary["changes"]} == {
        (kept["id"], "updated", "updated"),
        (removed["id"], "removed", "removed"),
        (added["id"], "added", "added"),
    }
    for flow, action, operation in [
        (kept, "flow:write", "replace"),
        (removed, "flow:delete", "delete"),
        (added, "flow:create", "create"),
    ]:
        [flow_event] = await events_for(flow["id"])
        assert (flow_event.action, flow_event.operation, flow_event.result) == (action, operation, "succeeded")
        assert flow_event.request_id == event.request_id
        assert "__lf_replace_" not in str(flow_event.details)
    [deleted] = await events_for(removed["id"])
    assert deleted.resource_name == "removed"
    assert deleted.details["project"] == {"before_id": str(project_id), "after_id": None}


async def test_replacement_inserts_flow_and_project_audits_in_one_batch(client, active_user, logged_in_headers):
    """Observe one audit insert execution for the complete replacement transaction."""
    project_id = uuid4()
    kept, removed, added = _flow("kept"), _flow("removed"), _flow("added")
    await _seed_project(
        active_user, project_id, flows=[{**kept, "id": UUID(kept["id"])}, {**removed, "id": UUID(removed["id"])}]
    )
    inserts = []

    def observe(_connection, _cursor, statement, _parameters, _context, _executemany):
        """Count audit inserts without including unrelated mutation statements."""
        if statement.startswith("INSERT INTO audit_events"):
            inserts.append(statement)

    engine = get_db_service().engine.sync_engine
    sqlalchemy_event.listen(engine, "before_cursor_execute", observe)
    try:
        response = await client.put(
            _url(project_id),
            json={"description": "after", "flows": [{**kept, "name": "updated"}, added]},
            headers=logged_in_headers,
        )
    finally:
        sqlalchemy_event.remove(engine, "before_cursor_execute", observe)
    assert response.status_code == 200, response.text
    assert len(inserts) == 1
    for resource in (project_id, kept["id"], removed["id"], added["id"]):
        [audit] = await events_for(resource)
        assert audit.result == "succeeded"


class _DeadlockError(Exception):
    sqlstate = "40P01"


@pytest.mark.parametrize("create", [True, False])
@pytest.mark.parametrize("failure", ["recover", "exhaust", "error"])
@pytest.mark.parametrize("failure_point", ["stage_project_succeeded", "flush_audit_event_batch"])
async def test_replacement_rolls_back_staged_events_before_retry_or_failure(
    client, active_user, logged_in_headers, monkeypatch, create, failure, failure_point
):
    """Discard aborted success events but persist decisions from every attempt."""
    settings = get_settings_service().auth_settings
    monkeypatch.setattr(settings, "AUTHZ_AUDIT_ENABLED", True)
    monkeypatch.setattr(settings, "AUTHZ_AUDIT_DURABLE", True)
    project_id = uuid4()
    kept, removed = _flow("before-flow"), _flow("removed")
    name = (
        f"deployment-{uuid4().hex[:12]}"
        if create
        else await _seed_project(
            active_user, project_id, flows=[{**kept, "id": UUID(kept["id"])}, {**removed, "id": UUID(removed["id"])}]
        )
    )
    flow = _flow("target")
    requested_flows = [flow] if create else [{**kept, "name": "after-flow"}, flow]
    body = {"description": "after", "flows": requested_flows}
    if create:
        body["project_name"] = name
    url = _url(project_id)
    original_stage = getattr(projects_module, failure_point)
    attempts = 0

    async def fail_after_staging(*args, **kwargs):
        """Inject a retryable or terminal failure after real audit staging."""
        nonlocal attempts
        attempts += 1
        await original_stage(*args, **kwargs)
        if failure == "error":
            raise HTTPException(500, "private failure text")
        if failure == "exhaust" or attempts == 1:
            statement = "private SQL"
            raise OperationalError(statement, None, _DeadlockError("private database error"))

    monkeypatch.setattr(projects_module, failure_point, fail_after_staging)
    response = await client.put(url, json=body, headers=logged_in_headers)
    assert response.status_code == {"recover": 200, "exhaust": 503, "error": 500}[failure], response.text
    assert attempts == {"recover": 2, "exhaust": projects_module._REPLACEMENT_MAX_ATTEMPTS, "error": 1}[failure]
    decisions = await _project_decisions(active_user.id)
    assert Counter(row.action for row in decisions) == {
        "project:create" if create else "project:write": attempts,
        "project:read": attempts,
    }
    assert all(row.details["event"] == AUDIT_EVENT_DECISION for row in decisions)
    [event] = await events_for(project_id)
    assert (event.action, event.operation) == (
        "project:create" if create else "project:write",
        "create" if create else "replace",
    )
    assert event.resource_name == name
    assert event.result == ("succeeded" if failure == "recover" else "failed")
    if failure != "recover":
        assert event.error_code == {"exhaust": "SERVICE_UNAVAILABLE", "error": "INTERNAL_ERROR"}[failure]
        assert event.details["requested_flow_count"] == len(requested_flows)
        assert "flows" in event.details["attempted_fields"]
        assert "private" not in str(event.details)
    flow_events = await events_for(flow["id"])
    assert len(flow_events) == (1 if failure == "recover" else 0)
    async with session_scope() as session:
        stored = await session.get(Folder, project_id)
        receipt = (
            await session.exec(
                select(ProjectReplacementOperation).where(ProjectReplacementOperation.project_id == project_id)
            )
        ).first()
        if failure == "recover":
            assert stored.description == "after"
            assert receipt is not None
        else:
            if create:
                assert stored is None
            else:
                assert stored.description == "before"
            assert receipt is None
            assert await session.get(Flow, UUID(flow["id"])) is None
        if not create:
            stored_kept = await session.get(Flow, UUID(kept["id"]))
            stored_removed = await session.get(Flow, UUID(removed["id"]))
            assert stored_kept.name == ("after-flow" if failure == "recover" else "before-flow")
            assert (stored_removed is None) == (failure == "recover")
    if not create:
        for prior in (kept, removed):
            assert len(await events_for(prior["id"])) == (1 if failure == "recover" else 0)


@pytest.mark.parametrize("guard", ["ensure_project_permission", "ensure_flow_permission"])
async def test_replacement_authorization_refusal_writes_no_mutation_events(
    client, active_user, logged_in_headers, monkeypatch, guard
):
    """Keep authorization refusals separate from attempted mutation outcomes."""
    project_id = uuid4()
    await _seed_project(active_user, project_id)
    flow = _flow("denied")
    denial = mark_authorization_refusal(HTTPException(403, "denied"))
    monkeypatch.setattr(projects_module, guard, AsyncMock(side_effect=denial))

    response = await client.put(
        _url(project_id), json={"description": "after", "flows": [flow]}, headers=logged_in_headers
    )
    assert response.status_code == 404
    assert await events_for(project_id) == []
    assert await events_for(flow["id"]) == []


@pytest.mark.parametrize("mode", ["disabled", "excluded"])
@pytest.mark.parametrize("create", [True, False])
async def test_replacement_respects_audit_settings(client, active_user, logged_in_headers, monkeypatch, mode, create):
    """Suppress successful and failed events when auditing or the action is disabled."""
    project_id = uuid4()
    if not create:
        await _seed_project(active_user, project_id)
    settings = get_settings_service().settings
    if mode == "disabled":
        monkeypatch.setattr(settings, "audit_enabled", False)
    else:
        monkeypatch.setattr(settings, "audit_exclude_events", ["project:create", "project:write", "flow:*"])
    flow = _flow("target")
    url = _url(project_id)
    body = {"description": "after", "flows": [flow]}
    if create:
        body["project_name"] = f"deployment-{uuid4().hex[:12]}"

    response = await client.put(url, json=body, headers=logged_in_headers)
    assert response.status_code == 200, response.text
    conflict = await client.put(url, json={**body, "description": "different"}, headers=logged_in_headers)
    assert conflict.status_code == 409
    assert await events_for(project_id) == []
    assert await events_for(flow["id"]) == []


@pytest.mark.parametrize("cancelled", [False, True])
async def test_replacement_cleanup_failure_does_not_record_a_failed_mutation(
    client, active_user, logged_in_headers, monkeypatch, cancelled
):
    """Preserve committed success when post-commit memory cleanup fails."""
    from langflow.services.memory_base import flow_cleanup

    project_id = uuid4()
    removed = _flow("removed")
    await _seed_project(active_user, project_id, flows=[{**removed, "id": UUID(removed["id"])}])
    original_delete = projects_module.cascade_delete_flow

    async def collect_cleanup(*args, **kwargs):
        """Delete the real flow while attaching a cleanup that will fail later."""
        deleted = await original_delete(*args, **kwargs)
        kwargs["memory_base_cleanups"].append(object())
        return deleted

    monkeypatch.setattr(projects_module, "cascade_delete_flow", collect_cleanup)
    committed_during_cleanup = []

    async def fail_cleanup(_cleanups):
        committed_during_cleanup.append(projects_module.current_operation().committed)
        if cancelled:
            raise asyncio.CancelledError
        message = "cleanup unavailable"
        raise RuntimeError(message)

    cleanup = AsyncMock(side_effect=fail_cleanup)
    monkeypatch.setattr(flow_cleanup, "finalize_flow_memory_base_cleanup", cleanup)
    operation_id = uuid4()
    url = _url(project_id, operation_id)
    body = {"description": "after", "flows": []}
    if cancelled:
        # Starlette middleware translates a cancelled route into a missing response.
        async with session_scope() as session:
            with pytest.raises(asyncio.CancelledError):
                await projects_module.replace_project_operation(
                    session=session,
                    project_id=project_id,
                    operation_id=operation_id,
                    request_body=ProjectReplacementRequest.model_validate(body),
                    current_user=active_user,
                    storage_service=get_storage_service(),
                )
    else:
        response = await client.put(url, json=body, headers=logged_in_headers)
        assert response.status_code == 200, response.text

    cleanup.assert_awaited_once()
    assert committed_during_cleanup == [True]
    receipt = await client.get(url, headers=logged_in_headers)
    assert receipt.status_code == 200, receipt.text
    [event] = await events_for(project_id)
    assert event.result == "succeeded"
    [deleted] = await events_for(removed["id"])
    assert deleted.result == "succeeded"
