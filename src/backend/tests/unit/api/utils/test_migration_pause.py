"""The migration write pause.

Nothing turns the pause on yet except the record file, so these tests write it the way
the migration API does: a temp file renamed into place. The app, the database, the
background service and the second worker process are real.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import pytest
from fastapi import APIRouter
from fastapi.routing import iter_route_contexts
from httpx import ASGITransport, AsyncClient
from langflow.api.router import include_evals_routers, router_v1
from langflow.api.utils import migration_pause
from langflow.api.utils.migration_jobs import live_listeners
from langflow.api.utils.migration_pause import MigrationPauseMiddleware, changes_the_instance, is_paused
from langflow.api.v1.datasets import router as dataset_router
from langflow.api.v1.deployments import router as deployment_router
from langflow.api.v1.evaluations import router as evaluation_router
from langflow.initial_setup import setup as flow_sync
from langflow.initial_setup.setup import sync_flows_from_fs
from langflow.main import create_app
from langflow.services.background_execution.executor import InProcessExecutor
from langflow.services.data_subjects.requests import create_end_user_request
from langflow.services.data_subjects.worker import LEASE_NAME, DataSubjectEraseWorker, data_subject_erase_worker
from langflow.services.database.models.auth import AuthzAuditLog
from langflow.services.database.models.connection import ConnectionSecret
from langflow.services.database.models.connection.oauth import ConnectionOAuth
from langflow.services.database.models.data_subject_request import (
    DataSubjectRequest,
    DataSubjectRequestSource,
    DataSubjectRequestStatus,
    DataSubjectType,
)
from langflow.services.database.models.evaluation import EvaluationRun
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.jobs.model import JobStatus
from langflow.services.database.models.transactions.model import TransactionTable
from langflow.services.database.models.trigger.model import Trigger, TriggerEvent, TriggerLease
from langflow.services.database.models.trigger.schemas import TriggerEventState, TriggerState
from langflow.services.deps import (
    get_background_execution_service,
    get_job_service,
    get_queue_service,
    get_settings_service,
    session_scope,
)
from langflow.services.task.audit_cleanup import AuditLogCleanupWorker
from langflow.services.telemetry_writer.service import TelemetryWriterService
from langflow.services.triggers.constants import DISPATCHER_LEASE_NAME, SCHEDULER_LEASE_NAME
from langflow.services.triggers.dispatcher import TriggerDispatcher
from langflow.services.triggers.listeners.supervisor import ListenerSupervisor
from lfx.services.settings.feature_flags import FEATURE_FLAGS
from sqlmodel import select

from tests.unit.api.v1 import test_connection_oauth as oauth
from tests.unit.api.v1.evals.conftest import create_dataset, create_evaluation, create_flow

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

RECORD = {"target": {}, "steps": {}, "accepted_findings": []}
PAUSED = {**RECORD, "pause": {"frozen_at": "2026-10-05T12:00:00+00:00", "frozen_by": "admin"}}
REFUSAL = {"detail": "This instance is being migrated."}
NEW_FLOW = {"name": "saved around a pause", "data": {}}
# The routes that answer a GET and say that they change the instance, so that a pause refuses them.
CHANGES = {
    "/api/v1/connections/oauth/{provider}/browser",
    "/api/v1/connections/oauth/{provider}/callback",
    # Each adds a row to the audit log, which says who read a person's data.
    "/api/v1/data-subjects/end-users",
    "/api/v1/data-subjects/requests/{request_id}/export",
    # These reconcile stale evaluation runs and can persist status changes.
    "/api/v1/evaluation-runs/{run_id}",
    "/api/v1/evaluation-runs/{run_id}/export",
    "/api/v1/evaluation-runs/{run_id}/results",
    "/api/v1/evaluation-runs/{run_id}/results/{result_id}",
    "/api/v1/evaluations/{evaluation_id}/runs",
    "/api/v1/upgrade-reports/{report_id}/export",
    "/api/v1/users/me/data-export",
}
# Every other path that answers a GET or a HEAD. Each was read to its end, with what it depends on, and
# leaves the instance as it is, so a pause lets it through. What some of them still write, and why it is
# let through:
#
# - Signing in. A request with an API key counts the use of the key, and an automatic login moves the last
#   login. With external sign-in, a person seen for the first time gets a user and a starter project. The
#   new instance gives them the same at their first request there.
# - The authorization audit log, when it is turned on: one row for each decision on a read. The row tells
#   what happened on this instance after the copy.
# - Provider ingress GET handshakes only verify and echo a challenge. Their incidental ingress audit records
#   describe this instance; event delivery and subscription lifecycle mutations remain POST-only.
# - The audit trail of flows and projects is read here and never written: reading a trail adds nothing to it.
# - A value that is worked out again from what is kept: GET /api/v1/flows/ fills in is_component where a
#   flow lacks it.
# - What lives in this process or in a cache: the health checks, and the MCP composer of a project.
# - The MCP streams. A tool call that a stream runs holds a place of its own, where the call begins.
# - The deprecated stream of a vertex, which sends what an earlier build left to stream.
# - The deployments routes, which only a feature flag mounts. Three of them bring their rows in line with
#   the provider, and the same GET on the new instance does that again.
READS = frozenset(
    {
        "/api/mcp/sse",
        "/api/mcp/streamable",
        "/api/mcp/streamable/",
        "/api/v1/a2a/agents",
        "/api/v1/a2a/{flow_id}/.well-known/agent-card.json",
        "/api/v1/agentic/check-config",
        "/api/v1/agentic/files",
        "/api/v1/agentic/mcp",
        "/api/v1/agentic/mcp/",
        "/api/v1/all",
        "/api/v1/api_key/",
        "/api/v1/api_key/permission-options",
        "/api/v1/audits",
        "/api/v1/audits/",
        "/api/v1/audits/export",
        "/api/v1/authz/audit",
        "/api/v1/authz/audit/",
        "/api/v1/authz/capabilities",
        "/api/v1/authz/capabilities/",
        "/api/v1/authz/role-assignments",
        "/api/v1/authz/role-assignments/",
        "/api/v1/authz/roles",
        "/api/v1/authz/roles/",
        "/api/v1/authz/roles/{role_id}",
        "/api/v1/authz/shares",
        "/api/v1/authz/shares/",
        "/api/v1/authz/shares/{share_id}",
        "/api/v1/authz/teams",
        "/api/v1/authz/teams/",
        "/api/v1/authz/teams/{team_id}",
        "/api/v1/authz/teams/{team_id}/members",
        "/api/v1/auto_login",
        "/api/v1/build/{flow_id}/{vertex_id}/stream",
        "/api/v1/build/{job_id}/events",
        "/api/v1/build_public_tmp/{job_id}/events",
        "/api/v1/catalog-policy/components",
        "/api/v1/catalog-policy/templates",
        "/api/v1/catalog-policy/usage",
        "/api/v1/catalog-policy/usage/flows",
        "/api/v1/config",
        "/api/v1/connections",
        "/api/v1/connections/oauth/registrations",
        "/api/v1/connections/oauth/registrations/saved",
        "/api/v1/data-subjects/requests",
        "/api/v1/data-subjects/requests/{request_id}",
        "/api/v1/data-subjects/requests/{request_id}/dry-run",
        "/api/v1/datasets/",
        "/api/v1/datasets/examples",
        "/api/v1/datasets/{dataset_id}",
        "/api/v1/datasets/{dataset_id}/export",
        "/api/v1/datasets/{dataset_id}/items",
        "/api/v1/deployments",
        "/api/v1/deployments/configs",
        "/api/v1/deployments/llms",
        "/api/v1/deployments/providers",
        "/api/v1/deployments/providers/{provider_id}",
        "/api/v1/deployments/snapshots",
        "/api/v1/deployments/types",
        "/api/v1/deployments/{deployment_id}",
        "/api/v1/deployments/{deployment_id}/flows",
        "/api/v1/deployments/{deployment_id}/runs/{run_id}",
        "/api/v1/evaluations",
        "/api/v1/evaluations/check",
        "/api/v1/evaluations/{evaluation_id}",
        "/api/v1/extensions/events",
        "/api/v1/files/download/{flow_id}/{file_name}",
        "/api/v1/files/images/{flow_id}/{file_name}",
        "/api/v1/files/list/{flow_id}",
        "/api/v1/files/profile_pictures/list",
        "/api/v1/files/profile_pictures/{folder_name}/{file_name}",
        "/api/v1/flows/",
        "/api/v1/flows/audits",
        "/api/v1/flows/basic_examples/",
        "/api/v1/flows/events/finished",
        "/api/v1/flows/events/navigation",
        "/api/v1/flows/events/navigation/{request_id}",
        "/api/v1/flows/events/open",
        "/api/v1/flows/public_flow/{flow_id}",
        "/api/v1/flows/{flow_id}",
        "/api/v1/flows/{flow_id}/events",
        "/api/v1/flows/{flow_id}/note_translations",
        "/api/v1/flows/{flow_id}/revisions",
        "/api/v1/flows/{flow_id}/revisions/{revision}",
        "/api/v1/flows/{flow_id}/version-state",
        "/api/v1/flows/{flow_id}/versions/",
        "/api/v1/flows/{flow_id}/versions/{version_id}",
        "/api/v1/folders/",
        "/api/v1/folders/download/{folder_id}",
        "/api/v1/folders/{folder_id}",
        "/api/v1/integrations",
        "/api/v1/integrations/",
        "/api/v1/integrations/policy/effective",
        "/api/v1/knowledge-base-storage/inventory",
        "/api/v1/knowledge-base-storage/migrations",
        "/api/v1/knowledge-base-storage/pending-cleanup",
        "/api/v1/knowledge-base-storage/status",
        "/api/v1/knowledge_bases",
        "/api/v1/knowledge_bases/",
        "/api/v1/knowledge_bases/connectors",
        "/api/v1/knowledge_bases/{kb_name}",
        "/api/v1/knowledge_bases/{kb_name}/chunks",
        "/api/v1/knowledge_bases/{kb_name}/metadata/keys",
        "/api/v1/knowledge_bases/{kb_name}/runs",
        "/api/v1/knowledge_bases/{kb_name}/runs/{run_id}",
        "/api/v1/mcp/project/{project_id}",
        "/api/v1/mcp/project/{project_id}/composer-url",
        "/api/v1/mcp/project/{project_id}/installed",
        "/api/v1/mcp/project/{project_id}/sse",
        "/api/v1/mcp/project/{project_id}/streamable",
        "/api/v1/mcp/project/{project_id}/streamable/",
        "/api/v1/mcp/sse",
        "/api/v1/mcp/streamable",
        "/api/v1/mcp/streamable/",
        "/api/v1/memories",
        "/api/v1/memories/",
        "/api/v1/memories/{memory_base_id}",
        "/api/v1/memories/{memory_base_id}/messages",
        "/api/v1/memories/{memory_base_id}/mismatch",
        "/api/v1/memories/{memory_base_id}/sessions",
        "/api/v1/maintenance/status",
        "/api/v1/model-provider-policy",
        "/api/v1/model-provider-policy/",
        "/api/v1/model_options/embedding",
        "/api/v1/model_options/language",
        "/api/v1/models",
        "/api/v1/models/default_model",
        "/api/v1/models/enabled_models",
        "/api/v1/models/enabled_providers",
        "/api/v1/models/provider-descriptors",
        "/api/v1/models/provider-variable-mapping",
        "/api/v1/models/providers",
        "/api/v1/monitor/builds",
        "/api/v1/monitor/job_queue",
        "/api/v1/monitor/messages",
        "/api/v1/monitor/messages/sessions",
        "/api/v1/monitor/messages/shared",
        "/api/v1/monitor/messages/shared/sessions",
        "/api/v1/monitor/runs",
        "/api/v1/monitor/runs/{run_id}/components/{component_id}",
        "/api/v1/monitor/traces",
        "/api/v1/monitor/traces/{trace_id}",
        "/api/v1/monitor/transactions",
        "/api/v1/policy-bundle",
        "/api/v1/policy-bundle/",
        "/api/v1/policy-bundle/history",
        "/api/v1/projects/",
        "/api/v1/projects/audits",
        "/api/v1/projects/download/{project_id}",
        "/api/v1/projects/{project_id}",
        "/api/v1/projects/{project_id}/deployment-snapshot",
        "/api/v1/projects/{project_id}/replacement-operations/{operation_id}",
        "/api/v1/session",
        "/api/v1/starter-projects/",
        "/api/v1/store/check/",
        "/api/v1/store/check/api_key",
        "/api/v1/store/components/",
        "/api/v1/store/components/{component_id}",
        "/api/v1/store/tags",
        "/api/v1/store/users/likes",
        "/api/v1/task/{_task_id}",
        "/api/v1/triggers",
        "/api/v1/triggers/ingress/{provider}/{public_id}",
        "/api/v1/triggers/sessions",
        "/api/v1/triggers/{trigger_id}",
        # Reports an expired window as timed out without recording it; maintenance does that.
        "/api/v1/triggers/{trigger_id}/capture",
        "/api/v1/triggers/{trigger_id}/events",
        "/api/v1/triggers/{trigger_id}/events/{event_id}",
        "/api/v1/triggers/{trigger_id}/ingress",
        # These return stored reports/results; export only emits the allowed
        # authorization audit record and never executes the imported report.
        "/api/v1/upgrade-reports",
        # Lists the releases that PyPI offers. It reads nothing of the instance and writes nothing.
        "/api/v1/upgrade-reports/checks/releases",
        "/api/v1/upgrade-reports/{report_id}",
        "/api/v1/upgrade-reports/{report_id}/export",
        "/api/v1/upgrade-reports/{report_id}/repairs",
        "/api/v1/users/",
        "/api/v1/users/me/deletion-request",
        "/api/v1/users/whoami",
        "/api/v1/users/{user_id}",
        "/api/v1/variables/",
        "/api/v1/version",
        "/api/v1/voice-control/models",
        "/api/v1/voice-control/status",
        "/api/v1/voice/elevenlabs/voice_ids",
        "/api/v1/webhook-events/{flow_id_or_name}",
        "/api/v2/bench/flow-ops/export",
        "/api/v2/files",
        "/api/v2/files/",
        "/api/v2/files/{file_id}",
        "/api/v2/flows/{flow_id}",
        "/api/v2/flows/{flow_id}/revisions",
        "/api/v2/mcp/servers",
        "/api/v2/mcp/servers/{server_name}",
        "/api/v2/policy-bundle",
        "/api/v2/policy-bundle/",
        "/api/v2/policy-bundle/history",
        "/api/v2/registration/",
        "/api/v2/workflows",
        "/api/v2/workflows/pending",
        "/api/v2/workflows/{job_id}/events",
        "/health",
        "/health_check",
        "/healthz",
        "/logs",
        "/logs-stream",
    }
)
# One process asks a second one, which keeps its own copy of what the record said.
WORKER = """
import sys
from langflow.api.utils.migration_pause import is_paused
for _ in sys.stdin:
    print(f"paused={is_paused()}", flush=True)
"""


@pytest.fixture(autouse=True)
def migration_enabled(request, monkeypatch: pytest.MonkeyPatch):
    """Turn the feature on before the app is built, because the middleware is registered then.

    A test keeps the feature off by parametrizing this fixture with False.
    """
    monkeypatch.setattr(FEATURE_FLAGS, "instance_migration", getattr(request, "param", True))


@pytest.fixture
def config_dir(client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:  # noqa: ARG001
    """The record is read from CONFIG_DIR, so keep it out of the real one."""
    monkeypatch.setattr(get_settings_service().settings, "config_dir", str(tmp_path))
    return tmp_path


@pytest.fixture
def evaluation_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    if not FEATURE_FLAGS.evals:
        monkeypatch.setattr(FEATURE_FLAGS, "evals", True)
        monkeypatch.setattr(router_v1, "routes", list(router_v1.routes))
        include_evals_routers(router_v1)


@pytest.fixture
def background_service(client, monkeypatch: pytest.MonkeyPatch):  # noqa: ARG001
    """The app's background service, given a scripted run where a graph build would go."""
    service = get_background_execution_service()
    monkeypatch.setattr(service, "_frame_source_factory", lambda **_kwargs: _scripted_run)
    return service


async def _scripted_run(**_kwargs) -> AsyncIterator[tuple[bytes, str]]:
    for event in ("build_start", "end"):
        yield json.dumps({"event": event, "data": {}}).encode(), event


def _write_record(config_dir: Path, record: dict) -> None:
    path = config_dir / "migrations" / "migration.json"
    path.parent.mkdir(exist_ok=True)
    partial = path.with_suffix(".partial")
    partial.write_text(json.dumps(record))
    partial.replace(path)


async def _eventually(condition: Callable[[], Awaitable[bool]]) -> bool:
    for _ in range(100):
        if await condition():
            return True
        await asyncio.sleep(0.05)
    return False


async def _acts_only_after_the_pause(config_dir: Path, acted: Callable[[], Awaitable[bool]]) -> None:
    await asyncio.sleep(0.5)
    assert not await acted()

    _write_record(config_dir, RECORD)

    assert await _eventually(acted)


def _held_open(monkeypatch: pytest.MonkeyPatch, owner: object, its_pass: str) -> tuple[asyncio.Event, asyncio.Event]:
    """Make a pass wait before it does anything, as one that was let in before a pause and has not written yet."""
    began, go_on = asyncio.Event(), asyncio.Event()
    real = getattr(owner, its_pass)

    async def waits(*args, **kwargs):
        began.set()
        await go_on.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(owner, its_pass, waits)
    return began, go_on


async def _the_pause_waits_for_it(config_dir: Path, began: asyncio.Event, go_on: asyncio.Event, named: str) -> None:
    await began.wait()
    _write_record(config_dir, PAUSED)
    # The pass was let in before the pause, so the pause waits for it and does not count yet.
    assert not await migration_pause.drained(0.2)
    # A pause that gives up can say which loop it waited for.
    assert ("loop", named) in [(change["kind"], change["name"]) for change in migration_pause.under_way()["changes"]]
    go_on.set()
    assert await migration_pause.drained(5)


async def _job_status(job_id) -> JobStatus:
    return (await get_job_service().get_job_by_job_id(job_id)).status


async def _completed(job_id) -> bool:
    return await _job_status(job_id) == JobStatus.COMPLETED


async def _open_websocket(client, path: str) -> list[dict]:
    """Drive the app as a raw ASGI websocket client and return what it answered the handshake with."""
    received = iter([{"type": "websocket.connect"}])
    sent: list[dict] = []

    async def receive():
        return next(received, {"type": "websocket.disconnect", "code": 1001})

    async def send(message):
        sent.append(message)

    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "ws",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
        "subprotocols": [],
        "extensions": {"websocket.http.response": {}},
    }
    await client._transport.app(scope, receive, send)
    return sent


async def test_a_change_is_refused_while_paused_and_passes_once_the_pause_ends(client, logged_in_headers, config_dir):
    _write_record(config_dir, PAUSED)

    browser = {**logged_in_headers, "Origin": "http://another.origin"}
    # Login also set session cookies. The origin check runs before the migration guard.
    assert (await client.post("api/v1/flows/", json=NEW_FLOW, headers=browser)).status_code == 403

    # A cross-origin client using only its bearer token should see the pause.
    client.cookies.clear()
    refused = await client.post("api/v1/flows/", json=NEW_FLOW, headers=browser)

    assert refused.status_code == 503
    assert refused.json() == REFUSAL
    # A page served from another origin can read the refusal.
    assert "access-control-allow-origin" in refused.headers

    _write_record(config_dir, RECORD)

    assert (await client.post("api/v1/flows/", json=NEW_FLOW, headers=browser)).status_code == 201


async def test_a_read_passes_while_paused(client, logged_in_headers, config_dir):
    _write_record(config_dir, PAUSED)

    assert (await client.get("api/v1/flows/", headers=logged_in_headers)).status_code == 200


@pytest.mark.parametrize(
    "path",
    [
        "api/v1/migration",
        "api/v1/migration/checks",
        "api/v1/login",
        "api/v1/refresh",
        "api/v1/logout",
        "api/v1/auto_login",
    ],
)
async def test_the_migration_and_session_routes_reach_the_app_while_paused(client, config_dir, path):
    _write_record(config_dir, PAUSED)

    response = await client.post(path)

    # The app answers for itself (no such route, wrong method, no credentials), never with the refusal.
    assert response.status_code != 503


async def test_a_path_that_only_resembles_an_allowed_one_is_refused(client, config_dir):
    _write_record(config_dir, PAUSED)

    assert (await client.post("api/v1/migrations")).status_code == 503
    assert (await client.post("api/v1/login/as-someone")).status_code == 503


async def test_the_allow_list_holds_behind_a_root_path(client, config_dir):
    _write_record(config_dir, PAUSED)
    transport = ASGITransport(app=client._transport.app, root_path="/langflow")

    async with AsyncClient(transport=transport, base_url="http://testserver/") as proxied:
        assert (await proxied.post("langflow/api/v1/login")).status_code != 503
        assert (await proxied.post("langflow/api/v1/flows/", json=NEW_FLOW)).status_code == 503


async def test_a_websocket_is_refused_while_paused(client, config_dir):
    voice = f"/api/v1/voice/ws/flow_as_tool/{uuid4()}"
    _write_record(config_dir, PAUSED)

    refused = await _open_websocket(client, voice)

    assert [message["type"] for message in refused] == ["websocket.http.response.start", "websocket.http.response.body"]
    assert refused[0]["status"] == 503
    assert json.loads(refused[1]["body"]) == REFUSAL

    _write_record(config_dir, RECORD)

    assert (await _open_websocket(client, voice))[0]["type"] == "websocket.accept"


@pytest.mark.usefixtures("background_service")
async def test_a_change_is_refused_at_the_moment_a_pause_checks_that_none_is_going(
    client, logged_in_headers, config_dir
):
    fcntl = pytest.importorskip("fcntl", reason="workers share the lock through flock")
    _write_record(config_dir, RECORD)
    lock = os.open(config_dir / "migrations" / "pause.lock", os.O_RDWR | os.O_CREAT)
    try:
        # What a pause holds for an instant, in whichever worker it runs, to learn that no change is going.
        fcntl.flock(lock, fcntl.LOCK_EX)
        refused = await client.post("api/v1/flows/", json=NEW_FLOW, headers=logged_in_headers)
    finally:
        os.close(lock)

    assert refused.status_code == 503
    assert refused.json() == REFUSAL
    assert (await client.post("api/v1/flows/", json=NEW_FLOW, headers=logged_in_headers)).status_code == 201


async def test_a_change_takes_its_place_before_it_asks_about_the_pause(
    client, logged_in_headers, config_dir, monkeypatch
):
    fcntl = pytest.importorskip("fcntl", reason="workers share the lock through flock")
    _write_record(config_dir, RECORD)
    place_held_when_asked = []
    ask = migration_pause.is_paused

    def ask_and_look() -> bool:
        # What a pause would find at this very moment, from whichever worker it runs in.
        lock = os.open(config_dir / "migrations" / "pause.lock", os.O_RDWR | os.O_CREAT)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            place_held_when_asked.append(True)
        else:
            place_held_when_asked.append(False)
        finally:
            os.close(lock)
        return ask()

    monkeypatch.setattr(migration_pause, "is_paused", ask_and_look)

    assert (await client.post("api/v1/flows/", json=NEW_FLOW, headers=logged_in_headers)).status_code == 201
    # Asked the other way round, a pause written between the two would count nothing and stop nothing.
    assert place_held_when_asked == [True]


@pytest.mark.no_blockbuster
@pytest.mark.usefixtures("active_user")
async def test_a_get_that_changes_the_instance_is_refused_while_paused(
    client, logged_in_headers, config_dir, monkeypatch
):
    monkeypatch.setenv("LANGFLOW_CONNECTION_OAUTH_CONTEXT", "desktop")
    monkeypatch.setenv("LANGFLOW_CONNECTION_OAUTH_REGISTRATIONS", json.dumps({"google-work": oauth.registration()}))
    # Someone began to connect an account before the pause, and is still at the provider's consent screen.
    row, query = await oauth.begin(client, logged_in_headers)
    exchanged = oauth.provider_double(monkeypatch, query)
    _write_record(config_dir, PAUSED)

    # The provider sends the browser back with a GET, which the middleware takes for a read. This one
    # stores the tokens of the connection.
    refused = await oauth.callback(client, query)

    assert refused.status_code == 503, refused.text
    assert refused.json() == {"detail": "This instance is being migrated."}
    assert exchanged == []
    async with session_scope() as session:
        assert await session.get(ConnectionSecret, UUID(row["id"])) is None

    # Nothing of the consent was used up, so the same answer of the provider completes it after the pause.
    _write_record(config_dir, RECORD)
    assert (await oauth.callback(client, query)).status_code == 200
    async with session_scope() as session:
        assert await session.get(ConnectionSecret, UUID(row["id"])) is not None


@pytest.mark.no_blockbuster
@pytest.mark.usefixtures("active_user")
async def test_the_desktop_browser_handoff_is_refused_while_paused(client, logged_in_headers, config_dir, monkeypatch):
    monkeypatch.setenv("LANGFLOW_CONNECTION_OAUTH_CONTEXT", "desktop")
    monkeypatch.setenv("LANGFLOW_CONNECTION_OAUTH_REGISTRATIONS", json.dumps({"google-work": oauth.registration()}))
    # Desktop began to connect an account before the pause and opens the handoff in the system browser.
    row, started = await oauth.begin(client, logged_in_headers, handoff=True)
    handoff_url = started.json()["authorization_url"]

    async def browser_digest() -> str | None:
        async with session_scope() as session:
            return (await session.get(ConnectionOAuth, UUID(row["id"]))).browser_digest

    before = await browser_digest()
    _write_record(config_dir, PAUSED)

    # The handoff is a GET, which the middleware takes for a read. It binds the browser in the database.
    refused = await client.get(handoff_url, follow_redirects=False)

    assert refused.status_code == 503, refused.text
    assert refused.json() == REFUSAL
    assert "set-cookie" not in refused.headers
    assert await browser_digest() == before

    # The handoff was not used up, so the same URL binds the browser after the pause.
    _write_record(config_dir, RECORD)
    bound = await client.get(handoff_url, follow_redirects=False)
    assert bound.status_code == 303, bound.text
    assert "set-cookie" in bound.headers
    assert await browser_digest() != before


@pytest.mark.usefixtures("evaluation_routes")
async def test_evaluation_run_reconciliation_waits_for_the_pause_to_end(client, logged_in_headers, config_dir):
    flow = await create_flow(client, logged_in_headers)
    dataset = await create_dataset(client, logged_in_headers, "pause-eval", [("a", "a")])
    evaluation = await create_evaluation(client, logged_in_headers, flow["id"], dataset["id"])
    async with session_scope() as session:
        stale_run = EvaluationRun(
            evaluation_id=UUID(evaluation["id"]),
            user_id=UUID(flow["user_id"]),
            flow_id=UUID(flow["id"]),
            flow_name=flow["name"],
            dataset_name=dataset["name"],
            dataset_revision=1,
            status="running",
            created_at=datetime.now(timezone.utc) - timedelta(minutes=5),
        )
        session.add(stale_run)
        await session.flush()
        run_id = stale_run.id

    _write_record(config_dir, PAUSED)
    path = f"api/v1/evaluation-runs/{run_id}"
    response = await client.get(path, headers=logged_in_headers)
    assert response.status_code == 503, response.text
    assert response.json() == REFUSAL
    assert (await client.get(f"api/v1/datasets/{dataset['id']}", headers=logged_in_headers)).status_code == 200
    async with session_scope() as session:
        assert (await session.get(EvaluationRun, run_id)).status == "running"

    _write_record(config_dir, RECORD)
    response = await client.get(path, headers=logged_in_headers)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "failed"


def test_every_get_route_says_whether_it_changes_the_instance():
    # Feature-gated routes need classification even when their feature is disabled.
    optional = APIRouter(prefix="/api/v1")
    optional.include_router(deployment_router)
    optional.include_router(dataset_router)
    optional.include_router(evaluation_router)
    served: dict[str, bool] = {}
    for route in iter_route_contexts([*create_app().routes, *optional.routes]):
        # Only what Langflow's own code serves is asked about. The API docs are FastAPI's, and a route that a
        # plugin mounts is the plugin's to answer for.
        ours = getattr(route.endpoint, "__module__", "").startswith(("langflow.", "lfx."))
        if ours and (route.methods or set()) & {"GET", "HEAD"}:
            # A parameter dependency can follow authentication intentionally, so
            # non-admin callers still receive 403 before the maintenance guard.
            pending = list(route.dependant.dependencies)
            says_so = False
            while pending:
                dependency = pending.pop()
                says_so |= dependency.call is changes_the_instance
                pending.extend(dependency.dependencies)
            served[route.path] = served.get(route.path, False) or says_so
    changes = {path for path, says_so in served.items() if says_so}
    # The migration's own routes are let through on purpose: they are the steps the pause is for.
    unread = sorted(path for path in set(served) - changes - READS if not path.startswith("/api/v1/migration"))

    assert unread == [], (
        "A migration pause lets every GET through as a read, and these routes are new. Read each one to its "
        "end, with what it depends on. A route that leaves the instance as it is goes in READS, in this file. "
        "A route that changes it depends on changes_the_instance, which makes a pause "
        "refuse it, and goes in CHANGES."
    )
    assert changes == CHANGES


@pytest.mark.parametrize(
    ("path", "answer_after", "rows_after"),
    [
        ("api/v1/data-subjects/end-users?search=ab", 200, 1),
        ("api/v1/users/me/data-export", 200, 1),
        (f"api/v1/data-subjects/requests/{UUID(int=0)}/export", 404, 0),
    ],
)
async def test_a_data_subject_read_that_records_who_read_is_refused_while_paused(
    client, logged_in_headers_super_user, config_dir, monkeypatch, path, answer_after, rows_after
):
    monkeypatch.setattr(FEATURE_FLAGS, "data_subject_requests", True)

    async def recorded() -> int:
        async with session_scope() as session:
            rows = (await session.exec(select(AuthzAuditLog))).all()
            return len([row for row in rows if row.action.startswith("dsar:")])

    _write_record(config_dir, PAUSED)

    # Each of these answers a GET, which the middleware takes for a read, and adds a row to the audit log.
    refused = await client.get(path, headers=logged_in_headers_super_user)

    assert refused.status_code == 503
    assert refused.json() == REFUSAL
    assert await recorded() == 0

    _write_record(config_dir, RECORD)
    assert (await client.get(path, headers=logged_in_headers_super_user)).status_code == answer_after
    assert await recorded() == rows_after


async def test_an_upgrade_report_export_is_refused_without_an_audit_write_while_paused(
    client, logged_in_headers_super_user, config_dir, monkeypatch
):
    auth_settings = get_settings_service().auth_settings
    monkeypatch.setattr(auth_settings, "AUTHZ_AUDIT_ENABLED", True)
    monkeypatch.setattr(auth_settings, "AUTHZ_AUDIT_DURABLE", True)
    document = (Path(__file__).parents[1] / "v1" / "fixtures" / "upgrade-report-v1.json").read_bytes()
    imported = await client.post("api/v1/upgrade-reports", content=document, headers=logged_in_headers_super_user)
    assert imported.status_code == 201, imported.text
    report_id = imported.json()["id"]
    report_path = f"api/v1/upgrade-reports/{report_id}"

    async def exports_recorded() -> int:
        async with session_scope() as session:
            rows = await session.exec(
                select(AuthzAuditLog).where(
                    AuthzAuditLog.action == "upgrade-report:export", AuthzAuditLog.resource_id == UUID(report_id)
                )
            )
            return len(rows.all())

    _write_record(config_dir, PAUSED)
    for path in ("api/v1/upgrade-reports", report_path, f"{report_path}/repairs"):
        response = await client.get(path, headers=logged_in_headers_super_user)
        assert response.status_code == 200, response.text

    refused = await client.get(f"{report_path}/export", headers=logged_in_headers_super_user)
    assert refused.status_code == 503, refused.text
    assert refused.json() == REFUSAL
    assert await exports_recorded() == 0

    _write_record(config_dir, RECORD)
    exported = await client.get(f"{report_path}/export", headers=logged_in_headers_super_user)
    assert exported.status_code == 200, exported.text
    assert exported.content == document
    assert await exports_recorded() == 1


async def test_an_upgrade_check_is_refused_while_paused(client, logged_in_headers_super_user, config_dir):
    from langflow.services.upgrade_reports.run import running_version

    body = {"target_version": str(running_version())}
    _write_record(config_dir, PAUSED)
    refused = await client.post("api/v1/upgrade-reports/checks", json=body, headers=logged_in_headers_super_user)
    assert refused.status_code == 503, refused.text
    assert refused.json() == REFUSAL
    assert not any(
        change["kind"] == "request" and change["path"] == "/api/v1/upgrade-reports/checks"
        for change in migration_pause.under_way()["changes"]
    )


async def test_a_lock_that_cannot_be_taken_stops_no_change(client, logged_in_headers, config_dir):
    pytest.importorskip("fcntl", reason="workers share the lock through flock")
    # A CONFIG_DIR this process cannot use for the lock, here because a folder sits where the lock goes.
    (config_dir / "migrations" / "pause.lock").mkdir(parents=True)

    assert (await client.post("api/v1/flows/", json=NEW_FLOW, headers=logged_in_headers)).status_code == 201

    _write_record(config_dir, PAUSED)

    # The pause itself still holds: it is read from the record.
    assert (await client.post("api/v1/flows/", json=NEW_FLOW, headers=logged_in_headers)).status_code == 503


async def test_a_listener_that_starts_during_a_pause_claims_nothing_until_it_ends(client, config_dir):  # noqa: ARG001
    async def announced() -> list[str]:
        async with session_scope() as session:
            return [listener["holder"] for listener in await live_listeners(session)]

    _write_record(config_dir, PAUSED)
    listener = ListenerSupervisor()
    try:
        await listener.reconcile()

        assert await announced() == []

        _write_record(config_dir, RECORD)
        await listener.reconcile()

        assert await announced() == [listener.holder]
    finally:
        await listener.stop()


async def test_a_listener_that_is_running_renews_its_lease_while_a_pause_is_tried(client, config_dir):  # noqa: ARG001
    async def lease_runs_out() -> datetime:
        async with session_scope() as session:
            lease = (await session.exec(select(TriggerLease).where(TriggerLease.owner == listener.holder))).one()
            return lease.expires_at

    listener = ListenerSupervisor()
    try:
        await listener.reconcile()
        before = await lease_runs_out()

        # A pause that is refused over a change still under way stays written while it waits, and an admin
        # tries it again. The listener holds its connections all the while, and a pause finds it by this lease.
        _write_record(config_dir, PAUSED)
        await listener.reconcile()

        assert await lease_runs_out() > before
    finally:
        await listener.stop()


async def test_a_pause_waits_for_a_listener_pass_that_began_before_it(client, config_dir, monkeypatch):  # noqa: ARG001
    listener = ListenerSupervisor()
    began, go_on = _held_open(monkeypatch, listener, "_reconcile")
    passing = asyncio.create_task(listener.reconcile())
    try:
        await _the_pause_waits_for_it(config_dir, began, go_on, "trigger_listener")
        await passing
    finally:
        go_on.set()
        await asyncio.gather(passing, return_exceptions=True)
        await listener.stop()


@pytest.mark.parametrize("ending", ["returns", "raises", "is cancelled"])
async def test_work_left_running_holds_a_place_until_it_ends_however_it_ends(client, config_dir, ending):  # noqa: ARG001
    going, finish = asyncio.Event(), asyncio.Event()

    async def work() -> None:
        going.set()
        await finish.wait()
        if ending == "raises":
            msg = "the work failed"
            raise RuntimeError(msg)

    def tasks_under_way() -> list[str | None]:
        return [change["name"] for change in migration_pause.under_way()["changes"] if change["kind"] == "task"]

    task = asyncio.create_task(work())
    # Taken before the task has run at all, as a request does while it still holds its own place.
    migration_pause.writing_on(task, name="webhook_run")
    assert tasks_under_way() == ["webhook_run"]
    await going.wait()
    assert not await migration_pause.drained(0.2)

    if ending == "is cancelled":
        task.cancel()
    else:
        finish.set()
    await asyncio.gather(task, return_exceptions=True)

    assert await migration_pause.drained(5)
    assert tasks_under_way() == []


async def test_a_live_connection_is_named_by_the_path_it_was_routed_to(client, config_dir):  # noqa: ARG001
    opened, closing = asyncio.Event(), asyncio.Event()

    async def a_session_that_stays_open(scope, receive, send):  # noqa: ARG001
        opened.set()
        await closing.wait()

    scope = {
        "type": "websocket",
        "path": "/langflow/api/v1/voice/ws/flow_tts/handbook",
        "root_path": "/langflow",
        # Left out of what is told: a query can carry a key.
        "query_string": b"api_key=sk-not-for-the-admin",
    }
    session = asyncio.create_task(MigrationPauseMiddleware(a_session_that_stays_open)(scope, None, None))
    await opened.wait()
    try:
        under_way = migration_pause.under_way()
        [connection] = [change for change in under_way["changes"] if change["kind"] == "websocket"]
        assert datetime.fromisoformat(connection.pop("since")) <= datetime.now(timezone.utc)
        assert connection == {
            "kind": "websocket",
            "method": None,
            "path": "/api/v1/voice/ws/flow_tts/handbook",
            "name": None,
        }
        assert "sk-not-for-the-admin" not in json.dumps(under_way)
        # This worker names what it holds itself, so it does not point at another worker.
        assert under_way["elsewhere"] is False
    finally:
        closing.set()
        await session
    assert [change for change in migration_pause.under_way()["changes"] if change["kind"] == "websocket"] == []


async def test_a_schedule_that_comes_due_during_the_pause_fires_after_it_ends(active_user, config_dir):
    async with session_scope() as session:
        flow = Flow(name="scheduled", user_id=active_user.id, data={"nodes": [], "edges": []})
        session.add(flow)
        await session.flush()
        trigger = Trigger(
            flow_id=flow.id,
            user_id=active_user.id,
            name="every minute",
            kind="schedule",
            config={"cron": "* * * * *", "timezone": "UTC"},
            state=TriggerState.ACTIVE.value,
            next_fire_at=datetime.now(timezone.utc) - timedelta(minutes=2),
        )
        session.add(trigger)
        # Other background workers share the lease table and may already hold a lease before the pause.
        session.add(
            TriggerLease(
                name="unrelated-background-worker",
                owner="pause-test-worker",
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
            )
        )

    async def rows(model) -> list:
        async with session_scope() as session:
            return list((await session.exec(select(model))).all())

    dispatcher = TriggerDispatcher(owner="pause-test")
    _write_record(config_dir, PAUSED)

    assert await dispatcher.tick() == 0
    assert await dispatcher.source_tick() == 0
    # Neither loop wrote an event or acquired a trigger lease. Unrelated workers share this table.
    assert await rows(TriggerEvent) == []
    assert {lease.name for lease in await rows(TriggerLease)}.isdisjoint(
        {SCHEDULER_LEASE_NAME, DISPATCHER_LEASE_NAME, "trigger-source-maintenance"}
    )

    _write_record(config_dir, RECORD)

    assert await dispatcher.tick() == 1
    [event] = await rows(TriggerEvent)
    assert event.state == TriggerEventState.DISPATCHED.value
    assert await _eventually(lambda: _completed(event.job_id))


async def test_a_queued_job_stays_queued_while_paused_and_starts_after(active_user, config_dir, background_service):
    _write_record(config_dir, PAUSED)

    job_id = await background_service.submit(flow_id=uuid4(), request={"stream_protocol": "langflow"}, user=active_user)
    await asyncio.sleep(0.5)

    assert await _job_status(job_id) == JobStatus.QUEUED

    _write_record(config_dir, RECORD)

    assert await _eventually(lambda: _completed(job_id))


async def test_a_job_the_pause_holds_survives_a_stop_and_runs_after_the_next_start(config_dir):
    _write_record(config_dir, PAUSED)
    executor = InProcessExecutor(max_concurrency=1)
    ran = asyncio.Event()

    async def job() -> None:
        ran.set()

    async def taken() -> bool:
        return executor._queue.empty()

    await executor.start()
    await executor.submit("held", job)
    # The worker has the job in hand and is waiting out the pause.
    assert await _eventually(taken)
    await executor.stop()
    _write_record(config_dir, RECORD)

    await executor.start()
    try:
        await asyncio.wait_for(ran.wait(), timeout=5)
    finally:
        await executor.stop()


def test_a_second_worker_process_sees_the_pause_when_the_record_changes(tmp_path: Path):
    env = {**os.environ, "LANGFLOW_CONFIG_DIR": str(tmp_path), "LANGFLOW_FEATURE_INSTANCE_MIGRATION": "true"}
    command = [sys.executable, "-c", WORKER]

    with subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as worker:  # noqa: S603

        def ask() -> str:
            worker.stdin.write("\n")
            worker.stdin.flush()
            # Imports may print before the first answer.
            return next((line.strip() for line in worker.stdout if line.startswith("paused=")), "the worker exited")

        assert ask() == "paused=False"
        _write_record(tmp_path, PAUSED)
        assert ask() == "paused=True"
        _write_record(tmp_path, RECORD)
        assert ask() == "paused=False"


async def test_a_damaged_record_does_not_lift_the_pause(config_dir):
    _write_record(config_dir, PAUSED)
    assert is_paused()

    (config_dir / "migrations" / "migration.json").write_text('{"pause": ')

    assert is_paused()


@pytest.mark.parametrize("migration_enabled", [False], indirect=True)
async def test_a_record_that_says_paused_changes_nothing_while_the_feature_is_off(
    client, logged_in_headers, config_dir
):
    _write_record(config_dir, PAUSED)

    assert not is_paused()
    assert MigrationPauseMiddleware in [middleware.cls for middleware in create_app().user_middleware]
    assert (await client.post("api/v1/flows/", json=NEW_FLOW, headers=logged_in_headers)).status_code == 201
    listener = ListenerSupervisor()
    sync = asyncio.create_task(sync_flows_from_fs())
    queue, job_id = get_queue_service(), str(uuid4())
    queue.create_queue(job_id)
    try:
        await listener.reconcile()
        queue.start_job(job_id, asyncio.sleep(0))
        task = queue.get_queue_data(job_id)[2]
        assert task is not None
        await asyncio.wait_for(task, timeout=5)
    finally:
        await listener.stop()
        sync.cancel()
        await asyncio.gather(sync, return_exceptions=True)
        await queue.cleanup_job(job_id)
    # Neither a change, a listener, the flow sync nor work the job queue starts takes the lock a pause
    # waits on: this instance pays nothing.
    assert not (config_dir / "migrations" / "pause.lock").exists()
    assert migration_pause.under_way() == {"changes": [], "elsewhere": False}


async def test_the_flow_sync_from_disk_waits_out_the_pause(active_user, config_dir, monkeypatch):
    # The app under test runs this loop too, every ten seconds. It is stopped here: one of its passes
    # between the flow below and the pause would sync the flow before the pause was on.
    theirs = [task for task in asyncio.all_tasks() if getattr(task.get_coro(), "__name__", "") == "sync_flows_from_fs"]
    for task in theirs:
        task.cancel()
    await asyncio.gather(*theirs, return_exceptions=True)
    flow_file = config_dir / "flow.json"
    flow_file.write_text(json.dumps({"name": "renamed on disk"}))
    # Paused the way the route does it: the pause is written, then the passes that began before it end.
    # The app under test runs this loop too, and one of its passes may be going.
    _write_record(config_dir, PAUSED)
    assert await migration_pause.drained(5)
    async with session_scope() as session:
        flow = Flow(name="named in the database", user_id=active_user.id, data={}, fs_path=str(flow_file))
        session.add(flow)
        await session.flush()
        flow_id = flow.id

    async def synced() -> bool:
        async with session_scope() as session:
            return (await session.get(Flow, flow_id)).name == "renamed on disk"

    monkeypatch.setattr(get_settings_service().settings, "fs_flows_polling_interval", 50)
    sync = asyncio.create_task(sync_flows_from_fs())
    try:
        # The loop has found the instance paused and waits. It holds no place meanwhile, or no pause
        # could ever count.
        await asyncio.sleep(0)
        assert await migration_pause.drained(0.2)
        await _acts_only_after_the_pause(config_dir, synced)
    finally:
        sync.cancel()
        await asyncio.gather(sync, return_exceptions=True)


async def test_a_pause_waits_for_a_flow_sync_pass_that_began_before_it(active_user, config_dir, monkeypatch):
    flow_file = config_dir / "flow.json"
    flow_file.write_text(json.dumps({"name": "renamed on disk"}))
    async with session_scope() as session:
        flow = Flow(name="named in the database", user_id=active_user.id, data={}, fs_path=str(flow_file))
        session.add(flow)
        await session.flush()
        flow_id = flow.id
    reading, go_on = asyncio.Event(), asyncio.Event()

    @contextlib.asynccontextmanager
    async def a_session_that_waits():
        # A pass has asked about the pause, was let in, and is about to read the flows.
        reading.set()
        await go_on.wait()
        async with session_scope() as session:
            yield session

    monkeypatch.setattr(flow_sync, "session_scope", a_session_that_waits)
    monkeypatch.setattr(get_settings_service().settings, "fs_flows_polling_interval", 50)
    sync = asyncio.create_task(sync_flows_from_fs())
    try:
        await reading.wait()
        _write_record(config_dir, PAUSED)

        # The pass was let in before the pause, so the pause waits for it and does not count yet.
        assert not await migration_pause.drained(0.2)
        under_way = migration_pause.under_way()["changes"]
        assert ("loop", "flow_sync") in [(change["kind"], change["name"]) for change in under_way]

        go_on.set()

        assert await migration_pause.drained(5)
        async with session_scope() as session:
            # What it wrote, it wrote before the pause counted.
            assert (await session.get(Flow, flow_id)).name == "renamed on disk"
    finally:
        go_on.set()
        sync.cancel()
        await asyncio.gather(sync, return_exceptions=True)


@pytest.mark.parametrize(
    ("loop", "its_pass", "named"),
    [("_loop", "tick", "trigger_dispatcher"), ("_source_loop", "source_tick", "trigger_sources")],
)
async def test_a_pause_waits_for_a_trigger_dispatcher_pass_that_began_before_it(
    config_dir, monkeypatch, loop, its_pass, named
):
    dispatcher = TriggerDispatcher(owner="pause-test")
    began, go_on = _held_open(monkeypatch, dispatcher, its_pass)
    running = asyncio.create_task(getattr(dispatcher, loop)())
    try:
        await _the_pause_waits_for_it(config_dir, began, go_on, named)
    finally:
        go_on.set()
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)


async def test_a_pause_waits_for_an_audit_log_cleanup_that_began_before_it(config_dir, monkeypatch):
    monkeypatch.setattr(get_settings_service().auth_settings, "AUTHZ_AUDIT_ENABLED", True)
    worker = AuditLogCleanupWorker(interval=0.05)
    began, go_on = _held_open(monkeypatch, worker, "_run_once")
    await worker.start()
    try:
        await _the_pause_waits_for_it(config_dir, began, go_on, "audit_cleanup")
    finally:
        go_on.set()
        await worker.stop()


@pytest.mark.parametrize(
    ("its_pass", "named"), [("_flush", "telemetry_flush"), ("_run_retention_pass", "telemetry_retention")]
)
async def test_a_pause_waits_for_a_telemetry_write_that_began_before_it(
    active_user, config_dir, monkeypatch, its_pass, named
):
    settings = get_settings_service().settings
    monkeypatch.setattr(settings, "telemetry_writer_enabled", True)
    monkeypatch.setattr(settings, "telemetry_writer_outbox_dir", str(config_dir / "outbox"))
    monkeypatch.setattr(settings, "telemetry_writer_flush_interval_s", 0.05)
    monkeypatch.setattr(settings, "telemetry_writer_cleanup_interval_s", 1)
    async with session_scope() as session:
        flow = Flow(name="traced", user_id=active_user.id, data={})
        session.add(flow)
        await session.flush()
        row = TransactionTable(vertex_id="first", inputs={}, outputs={}, status="success", flow_id=flow.id)
    writer = TelemetryWriterService(get_settings_service())
    began, go_on = _held_open(monkeypatch, writer, its_pass)
    await writer.start()
    try:
        # Something for the writer to flush. The sweep runs whether or not anything was written.
        assert writer.enqueue_transaction(row.model_dump(mode="python"))
        await _the_pause_waits_for_it(config_dir, began, go_on, named)
    finally:
        go_on.set()
        await writer.teardown()


async def test_a_pause_waits_for_an_erase_pass_that_began_before_it(config_dir, monkeypatch):
    await data_subject_erase_worker.stop()
    worker = DataSubjectEraseWorker(interval=0.05)
    began, go_on = _held_open(monkeypatch, worker, "run_once")
    await worker.start()
    try:
        await _the_pause_waits_for_it(config_dir, began, go_on, "data_subject_eraser")
    finally:
        go_on.set()
        await worker.stop()


async def test_the_audit_log_cleanup_waits_out_the_pause(config_dir, monkeypatch):
    monkeypatch.setattr(get_settings_service().auth_settings, "AUTHZ_AUDIT_ENABLED", True)
    async with session_scope() as session:
        expired = AuthzAuditLog(
            user_id=uuid4(),
            action="flow:read",
            resource_type="flow",
            resource_id=uuid4(),
            result="allow",
            details={},
            timestamp=datetime.now(timezone.utc) - timedelta(days=3650),
        )
        session.add(expired)
        await session.flush()
        row_id = expired.id

    async def pruned() -> bool:
        async with session_scope() as session:
            return await session.get(AuthzAuditLog, row_id) is None

    _write_record(config_dir, PAUSED)
    worker = AuditLogCleanupWorker(interval=0.05)
    await worker.start()
    try:
        await _acts_only_after_the_pause(config_dir, pruned)
    finally:
        await worker.stop()


async def _approved_erase(decided: datetime) -> UUID:
    """An erase request that an admin approved, for a user this instance holds nothing of."""
    async with session_scope() as session:
        approved = DataSubjectRequest(
            subject_type=DataSubjectType.BUILDER.value,
            subject_user_id=uuid4(),
            source=DataSubjectRequestSource.ADMIN.value,
            status=DataSubjectRequestStatus.APPROVED.value,
            due_at=decided + timedelta(days=30),
            decided_at=decided,
        )
        session.add(approved)
        await session.flush()
        return approved.id


async def _erase_status(request_id: UUID) -> str:
    async with session_scope() as session:
        return (await session.get(DataSubjectRequest, request_id)).status


async def test_an_approved_erase_waits_out_the_pause(config_dir, monkeypatch):
    monkeypatch.setattr("langflow.services.data_subjects.engine.LATE_WRITE_SETTLE_SECONDS", 0)
    # One worker runs at a time, and the app's own worker holds the lease that says which.
    await data_subject_erase_worker.stop()
    request_id = await _approved_erase(datetime.now(timezone.utc))

    async def taken_up() -> bool:
        return await _erase_status(request_id) != DataSubjectRequestStatus.APPROVED.value

    _write_record(config_dir, PAUSED)
    worker = DataSubjectEraseWorker(interval=0.05)
    await worker.start()
    try:
        await _acts_only_after_the_pause(config_dir, taken_up)
    finally:
        await worker.stop()


async def test_an_erase_pass_that_the_pause_overtakes_starts_no_other_erase(config_dir, monkeypatch):
    # Each erase waits this long for late writes, which is when the pause begins here.
    monkeypatch.setattr("langflow.services.data_subjects.engine.LATE_WRITE_SETTLE_SECONDS", 1)
    await data_subject_erase_worker.stop()
    decided = datetime.now(timezone.utc)
    first = await _approved_erase(decided - timedelta(minutes=1))
    second = await _approved_erase(decided)

    async def first_is_under_way() -> bool:
        return await _erase_status(first) == DataSubjectRequestStatus.ERASING.value

    one_pass = asyncio.create_task(DataSubjectEraseWorker().run_once())
    assert await _eventually(first_is_under_way)
    _write_record(config_dir, PAUSED)

    # The erase that was under way ends. The one behind it in the same pass keeps its status for after the pause.
    assert await one_pass == 1
    assert await _erase_status(first) == DataSubjectRequestStatus.DONE.value
    assert await _erase_status(second) == DataSubjectRequestStatus.APPROVED.value


async def test_a_paused_erase_pass_neither_approves_overdue_requests_nor_takes_the_lease(config_dir, monkeypatch):
    monkeypatch.setattr(FEATURE_FLAGS, "data_subject_requests", True)
    monkeypatch.setattr(get_settings_service().settings, "data_subject_auto_erase_on_expiry", True)
    await data_subject_erase_worker.stop()
    async with session_scope() as session:
        if (lease := await session.get(TriggerLease, LEASE_NAME)) is not None:
            await session.delete(lease)
        request, _ = await create_end_user_request(
            session,
            end_user_id=f"overdue-{uuid4()}",
            scope_flow_ids=None,
            requested_by=None,
            source=DataSubjectRequestSource.ADMIN,
        )
        request.due_at = datetime.now(timezone.utc) - timedelta(days=1)
        session.add(request)
        request_id = request.id

    async def lease_owner() -> str | None:
        async with session_scope() as session:
            lease = await session.get(TriggerLease, LEASE_NAME)
            return lease.owner if lease is not None else None

    _write_record(config_dir, PAUSED)
    worker = DataSubjectEraseWorker()
    assert await worker.run_once() == 0
    # Approving would stop the end user and audit it, and the pass would also renew the lease.
    assert await _erase_status(request_id) == DataSubjectRequestStatus.REQUESTED.value
    assert await lease_owner() is None

    _write_record(config_dir, RECORD)
    await worker.run_once()
    assert await _erase_status(request_id) != DataSubjectRequestStatus.REQUESTED.value
    assert await lease_owner() == worker._owner


async def test_the_telemetry_writer_neither_flushes_nor_prunes_while_paused(active_user, config_dir, monkeypatch):
    settings = get_settings_service().settings
    monkeypatch.setattr(settings, "telemetry_writer_enabled", True)
    monkeypatch.setattr(settings, "telemetry_writer_outbox_dir", str(config_dir / "outbox"))
    monkeypatch.setattr(settings, "telemetry_writer_flush_interval_s", 0.05)
    monkeypatch.setattr(settings, "max_transactions_to_keep", 1)
    async with session_scope() as session:
        flow = Flow(name="traced", user_id=active_user.id, data={})
        session.add(flow)
        await session.flush()
        flow_id = flow.id

    async def stored() -> int:
        async with session_scope() as session:
            return len((await session.exec(select(TransactionTable).where(TransactionTable.flow_id == flow_id))).all())

    async def flushed() -> bool:
        return await stored() == 2

    writer = TelemetryWriterService(get_settings_service())
    await writer.start()
    try:
        _write_record(config_dir, PAUSED)
        for vertex in ("first", "second"):
            row = TransactionTable(vertex_id=vertex, inputs={}, outputs={}, status="success", flow_id=flow_id)
            assert writer.enqueue_transaction(row.model_dump(mode="python"))
        await _acts_only_after_the_pause(config_dir, flushed)

        # One row is now past the limit. The sweep leaves it alone for as long as a pause lasts.
        _write_record(config_dir, PAUSED)
        await writer._run_retention_pass()
        assert await stored() == 2

        _write_record(config_dir, RECORD)
        await writer._run_retention_pass()
        assert await stored() == 1
    finally:
        await writer.teardown()
