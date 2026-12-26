"""Tests for the Fly.io deployment adapter.

The Machines API and the deployed Langflow server are replaced by in-memory
fakes behind ``httpx.MockTransport``, so the real client code runs end to end.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from uuid import uuid4

import httpx
import pytest
from langflow.services.adapters.deployment.fly import client as fly_client
from langflow.services.adapters.deployment.fly import service as fly_service
from langflow.services.adapters.deployment.fly.client import (
    DeployedLangflowClient,
    FlyMachinesClient,
    raise_for_fly_response,
)
from langflow.services.adapters.deployment.fly.constants import (
    METADATA_FLOWS,
    SECRET_API_KEY,
    SECRET_SUPERUSER_PASSWORD,
)
from langflow.services.adapters.deployment.fly.service import (
    FlyDeploymentService,
    build_app_name,
    build_endpoint_names,
    decode_flows_metadata,
    slugify,
)
from lfx.services.adapters.deployment.exceptions import (
    AuthenticationError,
    AuthorizationError,
    DeploymentError,
    DeploymentNotFoundError,
    DeploymentTimeoutError,
    InvalidContentError,
    InvalidDeploymentOperationError,
    OperationNotSupportedError,
    RateLimitError,
    ResourceConflictError,
    ResourceNotFoundError,
    ServiceUnavailableError,
)
from lfx.services.adapters.deployment.schema import (
    BaseDeploymentData,
    BaseDeploymentDataUpdate,
    BaseFlowArtifact,
    DeploymentCreate,
    DeploymentListParams,
    DeploymentType,
    DeploymentUpdate,
    ExecutionCreate,
    SnapshotListParams,
    VerifyCredentials,
)


class FakeFly:
    """A small stand-in for the Fly Machines API."""

    def __init__(self) -> None:
        self.apps: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str]] = []
        self.valid_token = "Bearer good-token"  # noqa: S105 - a fake token for the fake API
        self.fail_machine_create = False
        self.rate_limit_next = 0
        self.lose_app_create_response = 0
        self.app_create_bodies: list[dict[str, Any]] = []
        self.lease_holder: str | None = None
        self.unpublished_images: set[str] = set()
        self.lease_requests: list[tuple[str, str | None]] = []
        self.app_list_queries: list[dict[str, str]] = []
        self.wait_queries: list[dict[str, str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v1")
        self.calls.append((request.method, path))
        if request.headers.get("authorization") != self.valid_token:
            return httpx.Response(401, json={"error": "unauthorized"})
        body = json.loads(request.content) if request.content else {}
        parts = [part for part in path.split("/") if part]

        if parts == ["apps"] and request.method == "GET":
            self.app_list_queries.append(dict(request.url.params))
            return httpx.Response(200, json={"apps": [{"name": name} for name in self.apps]})
        if parts == ["apps"] and request.method == "POST":
            self.app_create_bodies.append(body)
            existing = self.apps.get(body["name"])
            replay = existing is not None and existing["key"] and existing["key"] == body.get("idempotency_key")
            if existing is not None and not replay:
                return httpx.Response(422, json={"error": "Name has already been taken"})
            if existing is None:
                self.apps[body["name"]] = {
                    "org": body["org_slug"],
                    "key": body.get("idempotency_key"),
                    "secrets": {},
                    "machines": [],
                    "volumes": [],
                    "ips": [],
                }
            if self.lose_app_create_response:
                # The app exists, but the caller never hears back.
                self.lose_app_create_response -= 1
                message = "no answer"
                raise httpx.ReadTimeout(message, request=request)
            return httpx.Response(201, json={})

        app = self.apps.get(parts[1]) if len(parts) > 1 else None
        if app is None:
            return httpx.Response(404, json={"error": "app not found"})
        if len(parts) == 2 and request.method == "GET":
            return httpx.Response(
                200,
                json={"name": parts[1], "machine_count": len(app["machines"]), "volume_count": len(app["volumes"])},
            )
        if len(parts) == 2 and request.method == "DELETE":
            del self.apps[parts[1]]
            return httpx.Response(202, json={})
        if parts[2:] == ["ip_assignments"]:
            app["ips"].append(body["type"])
            return httpx.Response(200, json={"ip": "1.2.3.4"})
        if parts[2:] == ["secrets"]:
            app["secrets"].update(body["values"])
            return httpx.Response(200, json={"version": 7})
        if parts[2:] == ["volumes"] and request.method == "GET":
            return httpx.Response(200, json=app["volumes"])
        if parts[2:] == ["volumes"]:
            app["volumes"].append({"id": "vol_1", "name": body["name"]})
            return httpx.Response(201, json={"id": "vol_1"})
        if parts[2:] == ["machines"] and request.method == "POST":
            if self.fail_machine_create:
                return httpx.Response(500, json={"error": "no capacity"})
            if body["config"]["image"] in self.unpublished_images:
                return httpx.Response(400, json={"error": "failed to get manifest: MANIFEST_UNKNOWN: unknown tag"})
            machine = {
                "id": "m1",
                "state": "started",
                "region": body["region"],
                "config": body["config"],
                "checks": [{"name": "http", "status": "passing"}],
                "min_secrets_version": body.get("min_secrets_version"),
            }
            app["machines"].append(machine)
            return httpx.Response(200, json=machine)
        if parts[2:] == ["machines"] and request.method == "GET":
            return httpx.Response(200, json=app["machines"])
        nonce = request.headers.get("fly-machine-lease-nonce")
        if parts[2:] == ["machines", "m1", "lease"]:
            self.lease_requests.append((request.method, nonce))
            if self.lease_holder is not None and nonce != self.lease_holder:
                return httpx.Response(409, json={"message": "machine ID m1 lease currently held by someone"})
            if request.method == "DELETE":
                self.lease_holder = None
                return httpx.Response(200, json={"status": "success"})
            self.lease_holder = self.lease_holder or f"nonce-{len(self.lease_requests)}"
            return httpx.Response(201, json={"status": "success", "data": {"nonce": self.lease_holder}})
        gated = parts[2:4] == ["machines", "m1"] and parts[4:] in (["start"], ["exec"])
        if gated and self.lease_holder is not None and nonce != self.lease_holder:
            # Fly refuses these to anyone but the holder of the lease. Metadata is not covered by it.
            return httpx.Response(409, json={"error": "aborted: machine ID m1 lease currently held by someone"})
        if parts[2:] == ["machines", "m1", "metadata"]:
            if self.rate_limit_next:
                self.rate_limit_next -= 1
                return httpx.Response(429, json={"error": "rate limit exceeded"})
            app["machines"][0]["config"]["metadata"].update(body["metadata"])
            return httpx.Response(204)
        if parts[2:] == ["machines", "m1", "start"]:
            app["machines"][0]["state"] = "started"
            return httpx.Response(200, json={"ok": True})
        if parts[2:] == ["machines", "m1", "wait"]:
            # The wait returns once the Machine is in the state asked for.
            self.wait_queries.append(dict(request.url.params))
            app["machines"][0]["state"] = request.url.params.get("state", "started")
            return httpx.Response(200, json={"ok": True})
        if parts[2:] == ["machines", "m1", "exec"]:
            if app["machines"][0]["state"] != "started":
                return httpx.Response(412, json={"error": "machine not running"})
            assert body["command"] == ["printenv", SECRET_API_KEY]
            return httpx.Response(200, json={"stdout": app["secrets"][SECRET_API_KEY] + "\n", "exit_code": 0})
        return httpx.Response(404, json={"error": f"no route {request.method} {path}"})


class FakeLangflowServer:
    """A stand-in for the Langflow server running inside the Fly app."""

    def __init__(self, fly: FakeFly) -> None:
        self.fly = fly
        self.healthy = True
        self.flows: dict[str, dict[str, Any]] = {}
        self.runs: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health_check":
            return httpx.Response(200 if self.healthy else 503, json={})
        app = self.fly.apps[request.url.host.removesuffix(".fly.dev")]
        if request.headers.get("x-api-key") != app["secrets"][SECRET_API_KEY]:
            return httpx.Response(403, json={"detail": "bad key"})
        body = json.loads(request.content) if request.content else {}
        if request.method == "GET" and request.url.path.startswith("/api/v1/flows/"):
            held = self.flows.get(request.url.path.rsplit("/", 1)[-1])
            return httpx.Response(200, json=held) if held else httpx.Response(404, json={})
        if request.method == "DELETE" and request.url.path.startswith("/api/v1/flows/"):
            removed = self.flows.pop(request.url.path.rsplit("/", 1)[-1], None)
            return httpx.Response(200 if removed else 404, json={})
        if request.method == "PUT" and request.url.path.startswith("/api/v1/flows/"):
            self.flows[request.url.path.rsplit("/", 1)[-1]] = body
            return httpx.Response(201, json=body)
        if request.method == "POST" and request.url.path.startswith("/api/v1/run/"):
            self.runs.append({"flow": request.url.path.rsplit("/", 1)[-1], **body})
            text = f"echo: {body['input_value']}"
            return httpx.Response(
                200,
                json={
                    "session_id": body.get("session_id"),
                    "outputs": [{"outputs": [{"results": {"message": {"text": text}}}]}],
                },
            )
        return httpx.Response(404, json={"detail": "not found"})


class _Service(FlyDeploymentService):
    def __init__(self, fly: FakeFly, server: FakeLangflowServer, token: str = "good-token") -> None:  # noqa: S107
        super().__init__()
        self.fly = fly
        self.server = server
        self.token = token

    async def _get_client(self, *, user_id, db) -> FlyMachinesClient:  # noqa: ARG002
        return FlyMachinesClient(token=self.token, org_slug="acme", transport=httpx.MockTransport(self.fly.handler))

    def _server_client(self, *, app_name: str, api_key: str) -> DeployedLangflowClient:
        return DeployedLangflowClient(
            base_url=f"https://{app_name}.fly.dev",
            api_key=api_key,
            transport=httpx.MockTransport(self.server.handler),
        )


@pytest.fixture
def fly() -> FakeFly:
    return FakeFly()


@pytest.fixture
def server(fly: FakeFly) -> FakeLangflowServer:
    return FakeLangflowServer(fly)


@pytest.fixture
def service(fly: FakeFly, server: FakeLangflowServer) -> _Service:
    return _Service(fly, server)


@pytest.fixture(autouse=True)
def _fast_boot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fly_client, "BOOT_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(fly_client, "BOOT_POLL_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(fly_client, "RATE_LIMIT_BACKOFF_SECONDS", 0.001)
    monkeypatch.setattr(fly_client, "LEASE_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(fly_client, "LEASE_POLL_SECONDS", 0.01)
    monkeypatch.setattr(fly_service, "APP_CREATE_RETRY_SECONDS", 0.001)
    defaults = (0.05, 0.01)
    monkeypatch.setattr(
        DeployedLangflowClient.wait_until_healthy,
        "__kwdefaults__",
        dict(zip(("timeout_seconds", "poll_interval_seconds"), defaults, strict=True)),
    )


USER = uuid4()


def _create_payload(*flows: dict[str, Any], name: str = "Support Bot") -> DeploymentCreate:
    return DeploymentCreate(
        spec=BaseDeploymentData(description="Answers support questions", type=DeploymentType.AGENT),
        provider_data={"display_name": name, "flows": list(flows)},
    )


def _flow(name: str = "Echo", endpoint_name: str = "echo") -> dict[str, Any]:
    return {
        "source_ref": str(uuid4()),
        "flow_id": str(uuid4()),
        "name": name,
        "description": None,
        "endpoint_name": endpoint_name,
        "data": {"nodes": [], "edges": []},
    }


# --- names ---------------------------------------------------------------------------------------


def test_app_names_are_valid_fly_names():
    assert slugify("My Support Bot!!", max_length=30, fallback="flow") == "my-support-bot"
    assert slugify("!!!", max_length=30, fallback="flow") == "flow"
    name = build_app_name("My Support Bot!!")
    assert name.startswith("lf-my-support-bot-")
    assert len(name) <= 40
    assert build_app_name("x" * 200).count("-") >= 2
    assert len(build_app_name("x" * 200)) <= 40
    assert build_app_name("Same") != build_app_name("Same")


def test_endpoint_names_are_unique_and_never_empty():
    assert build_endpoint_names(["Echo", "Echo", "", "Ünï côde"]) == ["echo", "echo-2", "flow", "n-c-de"]


# --- Machines API errors -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status_code", "body", "expected"),
    [
        (401, {"error": "unauthorized"}, AuthenticationError),
        (403, {"error": "forbidden"}, AuthorizationError),
        (404, {"error": "not found"}, ResourceNotFoundError),
        (409, {"error": "conflict"}, ResourceConflictError),
        (422, {"error": "Name has already been taken"}, ResourceConflictError),
        (422, {"error": "bad region"}, InvalidContentError),
        (429, {"error": "slow down"}, RateLimitError),
        (412, {"error": "machine not running"}, ServiceUnavailableError),
        (503, {"error": "down"}, ServiceUnavailableError),
    ],
)
def test_fly_errors_map_to_adapter_errors(status_code, body, expected):
    response = httpx.Response(status_code, json=body, request=httpx.Request("GET", "https://api.machines.dev/v1/apps"))
    with pytest.raises(expected):
        raise_for_fly_response(response, action="testing", resource="lf-x")


async def test_fly_tokens_with_their_own_scheme_are_sent_as_is():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["authorization"])
        return httpx.Response(200, json={"apps": []})

    for token in ("plain", "FlyV1 fm2_abc"):
        async with FlyMachinesClient(token=token, transport=httpx.MockTransport(handler)) as client:
            await client.list_apps()
    assert seen == ["Bearer plain", "FlyV1 fm2_abc"]


# --- create --------------------------------------------------------------------------------------


async def test_create_builds_an_app_loads_the_flows_and_returns_the_key_once(service, fly, server):
    flow = _flow()
    result = await service.create(user_id=USER, db=None, payload=_create_payload(flow))

    app_name = str(result.id)
    app = fly.apps[app_name]
    machine = app["machines"][0]
    env = machine["config"]["env"]
    api_key = result.provider_result["api_key"]

    assert app["org"] == "acme"
    assert sorted(app["ips"]) == ["shared_v4", "v6"]
    assert set(app["secrets"]) == {SECRET_API_KEY, SECRET_SUPERUSER_PASSWORD}
    assert app["secrets"][SECRET_API_KEY] == api_key
    assert machine["min_secrets_version"] == 7
    assert env["LANGFLOW_BACKEND_ONLY"] == "true"
    assert env["LANGFLOW_API_KEY_SOURCE"] == "env"
    # Secrets never travel in the Machine config, where anyone who can read the app could see them.
    assert api_key not in json.dumps(machine["config"])
    assert machine["config"]["mounts"] == [{"volume": "vol_1", "path": "/app/data"}]

    assert server.flows[flow["flow_id"]]["endpoint_name"] == "echo"
    binding = result.provider_result["flows"][0]
    assert binding["snapshot_id"] == f"{app_name}:{flow['flow_id']}:{flow['source_ref']}"
    assert binding["source_ref"] == flow["source_ref"]
    assert binding["run_url"] == f"https://{app_name}.fly.dev/api/v1/run/echo"
    assert result.provider_result["url"] == f"https://{app_name}.fly.dev"
    assert decode_flows_metadata(app_name, machine["config"]["metadata"][METADATA_FLOWS])[0].flow_id == flow["flow_id"]


async def test_create_removes_the_app_when_the_server_never_boots(service, fly, server):
    server.healthy = False
    with pytest.raises(DeploymentTimeoutError):
        await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    assert fly.apps == {}
    assert ("DELETE", next(path for method, path in fly.calls if method == "DELETE")) in fly.calls


async def test_create_removes_the_app_when_fly_refuses_the_machine(service, fly):
    fly.fail_machine_create = True
    with pytest.raises(ServiceUnavailableError):
        await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    assert fly.apps == {}


async def test_create_removes_the_app_when_the_request_is_cancelled(service, fly, server, monkeypatch):
    server.healthy = False
    monkeypatch.setattr(
        DeployedLangflowClient.wait_until_healthy,
        "__kwdefaults__",
        {"timeout_seconds": 30, "poll_interval_seconds": 0.01},
    )
    task = asyncio.create_task(service.create(user_id=USER, db=None, payload=_create_payload(_flow())))
    for _ in range(200):
        await asyncio.sleep(0.005)
        if any(app["machines"] for app in fly.apps.values()):
            break
    assert fly.apps, "the app should exist before the cancel"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fly.apps == {}


async def test_create_with_a_bad_token_is_an_authentication_error(fly, server):
    service = _Service(fly, server, token="wrong")  # noqa: S106
    with pytest.raises(AuthenticationError):
        await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    assert fly.apps == {}


async def test_create_rejects_unknown_provider_data(service):
    payload = DeploymentCreate(
        spec=BaseDeploymentData(description="", type=DeploymentType.AGENT),
        provider_data={"display_name": "x", "flows": [_flow()], "llm": "gpt"},
    )
    with pytest.raises(InvalidContentError, match="llm"):
        await service.create(user_id=USER, db=None, payload=payload)


async def test_create_removes_the_app_when_fly_never_answers_the_create_call(service, fly):
    fly.lose_app_create_response = 10
    with pytest.raises(DeploymentTimeoutError):
        await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    assert fly.apps == {}


async def test_a_lost_answer_to_create_is_retried_with_the_same_key(service, fly):
    fly.lose_app_create_response = 1
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    # The second try got the app the first one made, not "name taken", and nothing was made twice.
    assert list(fly.apps) == [str(created.id)]
    keys = [body["idempotency_key"] for body in fly.app_create_bodies]
    assert len(keys) == 2
    assert keys[0] == keys[1]
    assert keys[0]


async def test_create_never_removes_an_app_that_was_already_there(service, fly, monkeypatch):
    theirs = {"org": "acme", "key": None, "secrets": {}, "machines": [], "volumes": [], "ips": []}
    monkeypatch.setattr(fly_service, "build_app_name", lambda _name: "lf-taken-000000")
    fly.apps["lf-taken-000000"] = theirs
    with pytest.raises(ResourceConflictError):
        await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    assert fly.apps == {"lf-taken-000000": theirs}


async def test_an_app_fly_never_confirmed_is_only_removed_when_it_is_empty(service, fly, monkeypatch):
    monkeypatch.setattr(fly_service, "build_app_name", lambda _name: "lf-unsure-000000")
    fly.lose_app_create_response = 10

    original = fly.handler

    def handler(request: httpx.Request) -> httpx.Response:
        app = fly.apps.get("lf-unsure-000000")
        if app is not None and not app["volumes"]:
            # Someone else's work shows up in the app before the cleanup looks at it.
            app["volumes"].append({"id": "vol_x", "name": "theirs"})
        return original(request)

    fly.handler = handler
    with pytest.raises(DeploymentTimeoutError):
        await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    assert "lf-unsure-000000" in fly.apps


def test_an_endpoint_name_never_looks_like_a_flow_id():
    flow_name = str(uuid4())
    assert build_endpoint_names([flow_name, "Echo"]) == [f"flow-{flow_name}", "echo"]


async def test_an_untagged_machine_is_never_read_or_written(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    app_name = str(created.id)
    stranger = {"id": "m0", "state": "started", "region": "iad", "config": {"metadata": {}}, "checks": []}
    fly.apps[app_name]["machines"].insert(0, stranger)
    fly.apps["lf-manual"] = {
        "org": "personal",
        "key": None,
        "secrets": {},
        "machines": [dict(stranger)],
        "volumes": [],
        "ips": [],
    }

    listed = await service.list(user_id=USER, db=None)
    assert [deployment.id for deployment in listed.deployments] == [app_name]
    item = await service.get(user_id=USER, deployment_id=app_name, db=None)
    assert item.provider_data["display_name"] == "Support Bot"
    with pytest.raises(InvalidDeploymentOperationError):
        await service.update(
            user_id=USER, deployment_id="lf-manual", db=None, payload=_update_payload(display_name="Mine now")
        )


async def test_the_boot_wait_stops_at_its_deadline():
    async def never_healthy(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.05)
        return httpx.Response(503)

    client = fly_client.DeployedLangflowClient(
        base_url="https://lf-x.fly.dev", api_key="k", transport=httpx.MockTransport(never_healthy)
    )
    started = time.monotonic()
    with pytest.raises(DeploymentTimeoutError):
        await client.wait_until_healthy(timeout_seconds=0.12, poll_interval_seconds=1)
    assert time.monotonic() - started < 0.6
    await client.aclose()


# --- read ----------------------------------------------------------------------------------------


async def test_get_list_and_status_read_state_from_the_machine(service, fly):
    flow = _flow()
    created = await service.create(user_id=USER, db=None, payload=_create_payload(flow))
    app_name = str(created.id)
    fly.apps["someone-elses-app"] = {"org": "acme", "secrets": {}, "machines": [{"id": "x", "config": {}}], "ips": []}

    item = await service.get(user_id=USER, deployment_id=app_name, db=None)
    assert item.description == "Answers support questions"
    assert item.provider_data["display_name"] == "Support Bot"
    assert item.provider_data["state"] == "started"
    assert item.provider_data["healthy"] is True
    assert "api_key" not in json.dumps(item.provider_data)

    listed = await service.list(user_id=USER, db=None)
    assert [str(deployment.id) for deployment in listed.deployments] == [app_name]

    by_id = await service.list(
        user_id=USER, db=None, params=DeploymentListParams(deployment_ids=[app_name, "lf-gone-000000"])
    )
    assert [str(deployment.id) for deployment in by_id.deployments] == [app_name]

    status = await service.get_status(user_id=USER, deployment_id=app_name, db=None)
    assert status.provider_data["state"] == "started"

    snapshots = await service.list_snapshots(
        user_id=USER, db=None, params=SnapshotListParams(deployment_ids=[app_name])
    )
    assert [snapshot.id for snapshot in snapshots.snapshots] == [f"{app_name}:{flow['flow_id']}:{flow['source_ref']}"]


async def test_get_a_missing_deployment_is_not_found(service):
    with pytest.raises(DeploymentNotFoundError):
        await service.get(user_id=USER, deployment_id="lf-gone-000000", db=None)


# --- run -----------------------------------------------------------------------------------------


async def test_run_reads_the_key_from_the_machine_and_calls_the_flow(service, server):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    result = await service.create_execution(
        user_id=USER,
        db=None,
        payload=ExecutionCreate(deployment_id=str(created.id), provider_data={"input_value": "hi"}),
    )
    assert result.provider_result["status"] == "completed"
    assert result.provider_result["output_text"] == "echo: hi"
    assert "sk-" not in json.dumps(result.provider_result)
    run = server.runs[0]
    assert run["flow"] == "echo"
    # Each run without a session gets its own, so separate chats do not share memory.
    assert run["session_id"]
    assert result.provider_result["thread_id"] == run["session_id"]


async def test_new_deployments_sleep_when_idle(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    (machine,) = fly.apps[str(created.id)]["machines"]
    (http_service,) = machine["config"]["services"]
    assert http_service["autostop"] == "suspend"
    assert http_service["autostart"] is True


async def test_run_wakes_a_sleeping_deployment_first(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    app_name = str(created.id)
    fly.apps[app_name]["machines"][0]["state"] = "suspended"
    fly.calls.clear()
    result = await service.create_execution(
        user_id=USER, db=None, payload=ExecutionCreate(deployment_id=app_name, provider_data={"input_value": "hi"})
    )
    assert result.provider_result["output_text"] == "echo: hi"
    posts = [path.rsplit("/", 1)[-1] for method, path in fly.calls if method == "POST"]
    assert posts == ["start", "exec"]


async def test_run_does_not_wake_a_started_deployment(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    fly.calls.clear()
    await service.create_execution(
        user_id=USER, db=None, payload=ExecutionCreate(deployment_id=str(created.id), provider_data={"input": "hi"})
    )
    assert not [path for _method, path in fly.calls if path.endswith("/start")]


async def test_run_accepts_the_test_chat_field_names_and_keeps_the_thread(service, server):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    await service.create_execution(
        user_id=USER,
        db=None,
        payload=ExecutionCreate(deployment_id=str(created.id), provider_data={"input": "hi", "thread_id": "t-1"}),
    )
    assert server.runs[0]["input_value"] == "hi"
    assert server.runs[0]["session_id"] == "t-1"


async def test_run_uses_the_first_flow_unless_one_is_named(service, server):
    first, second = _flow("One", "one"), _flow("Two", "two")
    created = await service.create(user_id=USER, db=None, payload=_create_payload(first, second))
    await service.create_execution(
        user_id=USER, db=None, payload=ExecutionCreate(deployment_id=str(created.id), provider_data={"input": "x"})
    )
    assert server.runs[-1]["flow"] == "one"
    await service.create_execution(
        user_id=USER,
        db=None,
        payload=ExecutionCreate(deployment_id=str(created.id), provider_data={"input": "x", "flow": "two"}),
    )
    assert server.runs[-1]["flow"] == "two"


async def test_deployed_server_has_auto_login_off(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    assert fly.apps[str(created.id)]["machines"][0]["config"]["env"]["LANGFLOW_AUTO_LOGIN"] == "false"


async def test_update_snapshot_replaces_one_flow_and_keeps_its_endpoint(service, server, fly):
    flow = _flow()
    created = await service.create(user_id=USER, db=None, payload=_create_payload(flow))
    app_name = str(created.id)
    snapshot_id = created.provider_result["flows"][0]["snapshot_id"]
    fly.apps[app_name]["machines"][0]["state"] = "suspended"
    artifact = BaseFlowArtifact(
        id=flow["flow_id"], name="Echo", description=None, data={"nodes": [{"id": "n"}], "edges": []}
    )
    result = await service.update_snapshot(user_id=USER, db=None, snapshot_id=snapshot_id, flow_artifact=artifact)
    assert result.snapshot_id == snapshot_id
    assert server.flows[flow["flow_id"]]["data"] == artifact.data
    assert server.flows[flow["flow_id"]]["endpoint_name"] == "echo"


async def test_reloading_the_same_version_gets_a_new_snapshot_id_that_survives_a_read(service):
    flow = _flow()
    created = await service.create(user_id=USER, db=None, payload=_create_payload(flow))
    first_id = created.provider_result["flows"][0]["snapshot_id"]
    result = await service.update(
        user_id=USER, deployment_id=str(created.id), db=None, payload=_update_payload(upsert_flows=[flow])
    )
    second_id = result.provider_result["flows"][0]["snapshot_id"]
    assert second_id != first_id
    assert second_id.startswith(first_id)
    snapshots = await service.list_snapshots(
        user_id=USER, db=None, params=SnapshotListParams(deployment_ids=[str(created.id)])
    )
    assert [snapshot.id for snapshot in snapshots.snapshots] == [second_id]


async def test_update_snapshot_records_the_new_version_and_keeps_the_snapshot_id(service):
    flow = _flow()
    created = await service.create(user_id=USER, db=None, payload=_create_payload(flow))
    snapshot_id = created.provider_result["flows"][0]["snapshot_id"]
    new_version = str(uuid4())
    artifact = BaseFlowArtifact(
        id=flow["flow_id"],
        name="Echo",
        description=None,
        data={"nodes": [], "edges": []},
        provider_data={"source_ref": new_version},
    )
    await service.update_snapshot(user_id=USER, db=None, snapshot_id=snapshot_id, flow_artifact=artifact)
    item = await service.get(user_id=USER, deployment_id=str(created.id), db=None)
    assert [(bound["snapshot_id"], bound["source_ref"]) for bound in item.provider_data["flows"]] == [
        (snapshot_id, new_version)
    ]


async def test_update_snapshot_refuses_a_flow_the_deployment_does_not_serve(service):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    other = BaseFlowArtifact(id=str(uuid4()), name="Other", description=None, data={"nodes": [], "edges": []})
    with pytest.raises(InvalidContentError):
        await service.update_snapshot(
            user_id=USER,
            db=None,
            snapshot_id=created.provider_result["flows"][0]["snapshot_id"],
            flow_artifact=other,
        )


# --- update --------------------------------------------------------------------------------------


def _update_payload(**provider_data: Any) -> DeploymentUpdate:
    return DeploymentUpdate(provider_data=provider_data)


async def test_update_swaps_a_flow_version_in_place(service, server, fly):
    flow = _flow()
    created = await service.create(user_id=USER, db=None, payload=_create_payload(flow))
    app_name = str(created.id)
    key_before = fly.apps[app_name]["secrets"][SECRET_API_KEY]
    apps_before = set(fly.apps)

    newer = {**flow, "source_ref": str(uuid4()), "data": {"nodes": [{"id": "new"}], "edges": []}, "endpoint_name": "x"}
    result = await service.update(
        user_id=USER,
        deployment_id=app_name,
        db=None,
        # The old version is listed for removal, as the API does when a version is swapped.
        payload=_update_payload(upsert_flows=[newer], remove_flow_ids=[flow["flow_id"]]),
    )

    assert set(fly.apps) == apps_before
    assert fly.apps[app_name]["secrets"][SECRET_API_KEY] == key_before
    assert server.flows[flow["flow_id"]]["data"] == newer["data"]
    (binding,) = result.provider_result["flows"]
    # Callers keep the same URL, and the snapshot now names the new version.
    assert binding["endpoint_name"] == "echo"
    assert binding["source_ref"] == newer["source_ref"]
    assert binding["snapshot_id"] == f"{app_name}:{flow['flow_id']}:{newer['source_ref']}"
    got = await service.get(user_id=USER, deployment_id=app_name, db=None)
    assert [bound["source_ref"] for bound in got.provider_data["flows"]] == [newer["source_ref"]]


async def test_update_adds_and_removes_flows(service, server):
    first = _flow("One", "one")
    created = await service.create(user_id=USER, db=None, payload=_create_payload(first))
    app_name = str(created.id)
    # The new flow asks for an endpoint name that is taken, so it gets a numbered one.
    second = _flow("One", "one")
    result = await service.update(
        user_id=USER, deployment_id=app_name, db=None, payload=_update_payload(upsert_flows=[second])
    )
    assert [bound["endpoint_name"] for bound in result.provider_result["flows"]] == ["one", "one-2"]
    assert [bound["flow_id"] for bound in result.provider_result["loaded_flows"]] == [second["flow_id"]]
    assert set(server.flows) == {first["flow_id"], second["flow_id"]}

    result = await service.update(
        user_id=USER, deployment_id=app_name, db=None, payload=_update_payload(remove_flow_ids=[first["flow_id"]])
    )
    assert [bound["flow_id"] for bound in result.provider_result["flows"]] == [second["flow_id"]]
    assert set(server.flows) == {second["flow_id"]}


async def test_update_renames_without_touching_the_server(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    app_name = str(created.id)
    fly.apps[app_name]["machines"][0]["state"] = "suspended"
    fly.calls.clear()
    result = await service.update(
        user_id=USER,
        deployment_id=app_name,
        db=None,
        payload=DeploymentUpdate(
            spec=BaseDeploymentDataUpdate(description="New words"), provider_data={"display_name": "Renamed"}
        ),
    )
    assert result.provider_result["display_name"] == "Renamed"
    assert result.provider_result["description"] == "New words"
    # A rename is metadata only, so a sleeping deployment stays asleep.
    assert not [path for _method, path in fly.calls if path.endswith(("/start", "/exec"))]
    got = await service.get(user_id=USER, deployment_id=app_name, db=None)
    assert got.provider_data["display_name"] == "Renamed"
    assert len(got.provider_data["flows"]) == 1


async def test_update_wakes_a_sleeping_deployment_to_change_flows(service, fly):
    flow = _flow()
    created = await service.create(user_id=USER, db=None, payload=_create_payload(flow))
    app_name = str(created.id)
    fly.apps[app_name]["machines"][0]["state"] = "suspended"
    await service.update(
        user_id=USER,
        deployment_id=app_name,
        db=None,
        payload=_update_payload(upsert_flows=[{**flow, "source_ref": str(uuid4())}]),
    )
    assert fly.apps[app_name]["machines"][0]["state"] == "started"


async def test_update_retries_when_fly_rate_limits(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    fly.rate_limit_next = 2
    result = await service.update(
        user_id=USER, deployment_id=str(created.id), db=None, payload=_update_payload(display_name="Renamed")
    )
    assert result.provider_result["display_name"] == "Renamed"
    assert fly.rate_limit_next == 0


async def test_update_gives_up_after_repeated_rate_limits(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    fly.rate_limit_next = 10
    with pytest.raises(RateLimitError):
        await service.update(
            user_id=USER, deployment_id=str(created.id), db=None, payload=_update_payload(display_name="Renamed")
        )


async def test_update_refuses_to_remove_the_last_flow(service, server):
    flow = _flow()
    created = await service.create(user_id=USER, db=None, payload=_create_payload(flow))
    with pytest.raises(InvalidDeploymentOperationError, match="at least one flow"):
        await service.update(
            user_id=USER,
            deployment_id=str(created.id),
            db=None,
            payload=_update_payload(remove_flow_ids=[flow["flow_id"]]),
        )
    assert flow["flow_id"] in server.flows


async def test_update_of_a_missing_deployment_is_not_found(service):
    with pytest.raises(DeploymentNotFoundError):
        await service.update(
            user_id=USER, deployment_id="lf-gone-000000", db=None, payload=_update_payload(display_name="x")
        )


# --- delete and the rest ---------------------------------------------------------------------------


async def test_delete_removes_the_app_and_a_second_delete_is_not_found(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    await service.delete(user_id=USER, deployment_id=str(created.id), db=None)
    assert fly.apps == {}
    with pytest.raises(DeploymentNotFoundError):
        await service.delete(user_id=USER, deployment_id=str(created.id), db=None)


async def test_delete_leaves_an_app_of_the_same_name_that_langflow_did_not_create(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    app_name = str(created.id)
    # The app was deleted outside Langflow and its name was used again for something else.
    stranger = {"id": "m9", "state": "started", "region": "iad", "config": {"metadata": {}}, "checks": []}
    fly.apps[app_name] = {"org": "acme", "key": None, "secrets": {}, "machines": [stranger], "volumes": [], "ips": []}
    # Langflow is told its deployment is gone, so it drops its record. The app is not touched.
    with pytest.raises(DeploymentNotFoundError):
        await service.delete(user_id=USER, deployment_id=app_name, db=None)
    assert app_name in fly.apps

    fly.apps[app_name]["machines"] = []
    with pytest.raises(DeploymentNotFoundError):
        await service.delete(user_id=USER, deployment_id=app_name, db=None)
    assert app_name in fly.apps


async def test_delete_removes_its_app_even_after_the_machine_was_destroyed_by_hand(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    app_name = str(created.id)
    fly.apps[app_name]["machines"] = []
    # The volume the adapter made is still there, and is still billed: the app is ours to remove.
    await service.delete(user_id=USER, deployment_id=app_name, db=None)
    assert fly.apps == {}


async def test_verify_credentials_checks_the_token_against_the_organization(fly, server):
    service = _Service(fly, server)

    def transport_for(token: str) -> None:
        fly.valid_token = f"Bearer {token}"

    original = fly_client.FlyMachinesClient.__init__

    def patched(self, **kwargs):
        kwargs["transport"] = httpx.MockTransport(fly.handler)
        original(self, **kwargs)

    fly_client.FlyMachinesClient.__init__ = patched
    try:
        transport_for("good-token")
        result = await service.verify_credentials(
            user_id=USER,
            payload=VerifyCredentials(
                base_url="https://api.machines.dev", provider_data={"api_key": "good-token", "org_slug": "acme"}
            ),
        )
        assert result.provider_result == {"org_slug": "acme"}
        assert fly.app_list_queries[-1] == {"org_slug": "acme"}
        with pytest.raises(AuthenticationError):
            await service.verify_credentials(
                user_id=USER,
                payload=VerifyCredentials(
                    base_url="https://api.machines.dev", provider_data={"api_key": "nope", "org_slug": "acme"}
                ),
            )
    finally:
        fly_client.FlyMachinesClient.__init__ = original


async def test_operations_that_are_not_built_say_so(service):
    with pytest.raises(OperationNotSupportedError):
        await service.redeploy(user_id=USER, deployment_id="lf-x", db=None)
    with pytest.raises(OperationNotSupportedError):
        await service.duplicate(user_id=USER, deployment_id="lf-x", db=None)
    with pytest.raises(OperationNotSupportedError):
        await service.get_execution(user_id=USER, execution_id="x", db=None)


# --- update: failure, rollback and concurrency ---------------------------------------------------


async def test_a_failed_update_puts_the_served_flows_back(service, server, fly):
    kept, dropped = _flow("One", "one"), _flow("Two", "two")
    created = await service.create(user_id=USER, db=None, payload=_create_payload(kept, dropped))
    before = {flow_id: dict(flow) for flow_id, flow in server.flows.items()}
    newer = {**kept, "source_ref": str(uuid4()), "data": {"nodes": [{"id": "new"}], "edges": []}}
    added = _flow("Three", "three")
    # Fly refuses the metadata save, the last step of the update, on every try.
    fly.rate_limit_next = 10
    with pytest.raises(RateLimitError):
        await service.update(
            user_id=USER,
            deployment_id=str(created.id),
            db=None,
            payload=_update_payload(upsert_flows=[newer, added], remove_flow_ids=[dropped["flow_id"]]),
        )
    assert server.flows == before


async def test_a_rollback_serves_exactly_the_given_flows_under_their_old_snapshot_ids(service, server):
    first, second = _flow("One", "one"), _flow("Two", "two")
    created = await service.create(user_id=USER, db=None, payload=_create_payload(first))
    original_id = created.provider_result["flows"][0]["snapshot_id"]
    await service.update(
        user_id=USER,
        deployment_id=str(created.id),
        db=None,
        payload=_update_payload(upsert_flows=[second], remove_flow_ids=[first["flow_id"]]),
    )
    assert set(server.flows) == {second["flow_id"]}

    result = await service.update(
        user_id=USER,
        deployment_id=str(created.id),
        db=None,
        payload=_update_payload(replace_flows=True, upsert_flows=[{**first, "snapshot_id": original_id}]),
    )
    assert set(server.flows) == {first["flow_id"]}
    assert [bound["snapshot_id"] for bound in result.provider_result["flows"]] == [original_id]


async def test_two_updates_at_once_cannot_remove_the_last_two_flows(service, server):
    first, second = _flow("One", "one"), _flow("Two", "two")
    created = await service.create(user_id=USER, db=None, payload=_create_payload(first, second))

    def remove(flow: dict[str, Any]):
        return service.update(
            user_id=USER,
            deployment_id=str(created.id),
            db=None,
            payload=_update_payload(remove_flow_ids=[flow["flow_id"]]),
        )

    results = await asyncio.gather(remove(first), remove(second), return_exceptions=True)
    assert sum(isinstance(result, InvalidDeploymentOperationError) for result in results) == 1
    assert len(server.flows) == 1


# --- reads that cannot be trusted, cold starts, toolbar rollback -----------------------------------


@pytest.mark.parametrize("damaged", [None, "", "not json", "{}", "[]", '[{"n":"no id or endpoint"}]'])
async def test_a_missing_or_damaged_flow_record_reads_as_unknown_not_empty(service, fly, damaged):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    app_name = str(created.id)
    metadata = fly.apps[app_name]["machines"][0]["config"]["metadata"]
    if damaged is None:
        del metadata[METADATA_FLOWS]
    else:
        metadata[METADATA_FLOWS] = damaged

    item = await service.get(user_id=USER, deployment_id=app_name, db=None)
    assert item.provider_data["flows"] == []
    assert item.provider_data["flows_readable"] is False
    listed = await service.list(user_id=USER, db=None)
    assert [deployment.provider_data["flows_readable"] for deployment in listed.deployments] == [False]
    # Langflow drops the attachments of snapshots this call does not return, so it must not answer "none".
    with pytest.raises(DeploymentError):
        await service.list_snapshots(user_id=USER, db=None, params=SnapshotListParams(deployment_ids=[app_name]))


async def test_flows_are_not_changed_while_their_record_is_unreadable(service, server, fly):
    kept = _flow("One", "one")
    created = await service.create(user_id=USER, db=None, payload=_create_payload(kept))
    app_name = str(created.id)
    fly.apps[app_name]["machines"][0]["config"]["metadata"][METADATA_FLOWS] = "not json"
    with pytest.raises(InvalidDeploymentOperationError):
        await service.update(
            user_id=USER, deployment_id=app_name, db=None, payload=_update_payload(upsert_flows=[_flow("Two", "two")])
        )
    assert set(server.flows) == {kept["flow_id"]}
    # A rollback names every flow, so it may rebuild the record.
    await service.update(
        user_id=USER, deployment_id=app_name, db=None, payload=_update_payload(replace_flows=True, upsert_flows=[kept])
    )
    item = await service.get(user_id=USER, deployment_id=app_name, db=None)
    assert item.provider_data["flows_readable"] is True


async def test_run_waits_for_the_server_after_waking_the_machine(service, fly, server):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    app_name = str(created.id)
    fly.apps[app_name]["machines"][0]["state"] = "suspended"
    # The Machine starts, but Langflow inside it never answers its health check.
    server.healthy = False
    with pytest.raises(DeploymentTimeoutError):
        await service.create_execution(
            user_id=USER, db=None, payload=ExecutionCreate(deployment_id=app_name, provider_data={"input_value": "hi"})
        )
    assert server.runs == []


async def test_a_failed_toolbar_update_puts_the_old_version_back(service, server, fly):
    flow = _flow()
    created = await service.create(user_id=USER, db=None, payload=_create_payload(flow))
    snapshot_id = created.provider_result["flows"][0]["snapshot_id"]
    before = dict(server.flows[flow["flow_id"]])
    artifact = BaseFlowArtifact(
        id=flow["flow_id"],
        name="Echo",
        description=None,
        data={"nodes": [{"id": "new"}], "edges": []},
        provider_data={"source_ref": str(uuid4())},
    )
    # Fly refuses to record the new version, the last step, on every try.
    fly.rate_limit_next = 10
    with pytest.raises(RateLimitError):
        await service.update_snapshot(user_id=USER, db=None, snapshot_id=snapshot_id, flow_artifact=artifact)
    assert server.flows[flow["flow_id"]] == before
    item = await service.get(user_id=USER, deployment_id=str(created.id), db=None)
    assert [bound["source_ref"] for bound in item.provider_data["flows"]] == [flow["source_ref"]]


# --- one change at a time across workers, restart policy, image ------------------------------------


async def test_an_update_holds_the_fly_lease_while_it_runs_and_gives_it_back(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    app_name = str(created.id)
    fly.apps[app_name]["machines"][0]["state"] = "suspended"
    await service.update(
        user_id=USER, deployment_id=app_name, db=None, payload=_update_payload(upsert_flows=[_flow("Two", "two")])
    )
    # Taken first, given back last. Waking the Machine and reading its key went through, so they carried the lease.
    assert [method for method, _nonce in fly.lease_requests] == ["POST", "DELETE"]
    assert fly.lease_requests[-1][1]
    assert fly.lease_holder is None
    assert fly.apps[app_name]["machines"][0]["state"] == "started"


async def test_a_failed_update_gives_the_lease_back(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    with pytest.raises(InvalidDeploymentOperationError):
        await service.update(
            user_id=USER,
            deployment_id=str(created.id),
            db=None,
            payload=_update_payload(remove_flow_ids=[created.provider_result["flows"][0]["flow_id"]]),
        )
    assert fly.lease_holder is None


async def test_a_deployment_another_worker_is_changing_is_not_changed(service, fly):
    flow = _flow()
    created = await service.create(user_id=USER, db=None, payload=_create_payload(flow))
    app_name = str(created.id)
    before = dict(fly.apps[app_name]["machines"][0]["config"]["metadata"])
    # Another Langflow worker, in another process, holds the lease.
    fly.lease_holder = "another-worker"
    with pytest.raises(ResourceConflictError, match="Another change"):
        await service.update(user_id=USER, deployment_id=app_name, db=None, payload=_update_payload(display_name="X"))
    artifact = BaseFlowArtifact(id=flow["flow_id"], name="Echo", description=None, data={"nodes": [], "edges": []})
    with pytest.raises(ResourceConflictError, match="Another change"):
        await service.update_snapshot(
            user_id=USER,
            db=None,
            snapshot_id=created.provider_result["flows"][0]["snapshot_id"],
            flow_artifact=artifact,
        )
    assert fly.apps[app_name]["machines"][0]["config"]["metadata"] == before
    assert fly.lease_holder == "another-worker"


async def test_a_change_waits_for_a_lease_that_is_about_to_be_free(service, fly, monkeypatch):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    app_name = str(created.id)
    monkeypatch.setattr(fly_client, "LEASE_WAIT_SECONDS", 5)
    fly.lease_holder = "another-worker"

    async def other_worker_finishes() -> None:
        await asyncio.sleep(0.03)
        fly.lease_holder = None

    finishing = asyncio.create_task(other_worker_finishes())
    await service.update(user_id=USER, deployment_id=app_name, db=None, payload=_update_payload(display_name="Mine"))
    await finishing
    item = await service.get(user_id=USER, deployment_id=app_name, db=None)
    assert item.provider_data["display_name"] == "Mine"


async def test_the_machine_restarts_on_failure_only(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    (machine,) = fly.apps[str(created.id)]["machines"]
    assert machine["config"]["restart"] == {"policy": "on-failure"}


async def test_the_deployed_image_is_the_release_this_langflow_runs(service, fly, monkeypatch):
    monkeypatch.setattr("langflow.utils.version.get_version_info", lambda: {"version": "1.2.3"})
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    assert fly.apps[str(created.id)]["machines"][0]["config"]["image"] == "langflowai/langflow:1.2.3"


@pytest.mark.parametrize("version", ["1.2.3.dev4", "", "1.2.3rc1"])
def test_a_build_with_no_image_of_its_own_deploys_latest(monkeypatch, version):
    monkeypatch.setattr("langflow.utils.version.get_version_info", lambda: {"version": version})
    assert fly_service.langflow_image() == "langflowai/langflow:latest"


async def test_a_release_whose_image_is_not_published_yet_deploys_latest(service, fly, monkeypatch):
    monkeypatch.setattr("langflow.utils.version.get_version_info", lambda: {"version": "9.9.9"})
    fly.unpublished_images = {"langflowai/langflow:9.9.9"}
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    assert fly.apps[str(created.id)]["machines"][0]["config"]["image"] == "langflowai/langflow:latest"


async def test_an_image_chosen_by_the_operator_is_never_swapped(service, fly, monkeypatch):
    monkeypatch.setattr(fly_service, "FLY_LANGFLOW_IMAGE_OVERRIDE", "registry.example.com/langflow:custom")
    fly.unpublished_images = {"registry.example.com/langflow:custom"}
    with pytest.raises(InvalidContentError):
        await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    assert fly.apps == {}


async def test_a_rename_leaves_an_unreadable_flow_record_as_it_is(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    app_name = str(created.id)
    metadata = fly.apps[app_name]["machines"][0]["config"]["metadata"]
    damaged = metadata[METADATA_FLOWS][:-5]
    metadata[METADATA_FLOWS] = damaged
    await service.update(user_id=USER, deployment_id=app_name, db=None, payload=_update_payload(display_name="New"))
    assert metadata[METADATA_FLOWS] == damaged
    assert metadata["langflow_display_name"] == "New"


async def test_a_long_change_keeps_renewing_its_lease(service, fly, server, monkeypatch):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    monkeypatch.setattr(fly_client, "LEASE_RENEW_SECONDS", 0.01)
    original = server.handler

    async def slow(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            # Loading the flow outlasts several renewal intervals.
            await asyncio.sleep(0.08)
        return original(request)

    monkeypatch.setattr(
        service,
        "_server_client",
        lambda *, app_name, api_key: DeployedLangflowClient(
            base_url=f"https://{app_name}.fly.dev", api_key=api_key, transport=httpx.MockTransport(slow)
        ),
    )
    await service.update(
        user_id=USER,
        deployment_id=str(created.id),
        db=None,
        payload=_update_payload(upsert_flows=[_flow("Two", "two")]),
    )
    renewals = [nonce for method, nonce in fly.lease_requests[1:] if method == "POST"]
    assert len(renewals) >= 2
    # A renewal names the lease it extends. Without the nonce Fly would treat it as a rival and refuse it.
    assert set(renewals) == {fly.lease_requests[-1][1]}
    assert fly.lease_requests[-1][0] == "DELETE"
    assert fly.lease_holder is None


class _Session:
    """Stands in for the request's database session, and notes when its transaction is ended."""

    def __init__(self, fly: FakeFly) -> None:
        self.fly = fly
        self.fly_calls_at_commit: list[int] = []

    async def commit(self) -> None:
        self.fly_calls_at_commit.append(len(self.fly.calls))


async def test_long_calls_release_the_database_connection_before_waiting_on_fly(service, fly):
    # A deploy blocks for minutes. The transaction of the reads before it must not stay open that long.
    first, second = _flow("One", "one"), _flow("Two", "two")
    session = _Session(fly)
    created = await service.create(user_id=USER, db=session, payload=_create_payload(first))
    app_name = str(created.id)
    assert session.fly_calls_at_commit == [0]

    for call in (
        lambda db: service.create_execution(
            user_id=USER, db=db, payload=ExecutionCreate(deployment_id=app_name, provider_data={"input_value": "hi"})
        ),
        lambda db: service.update(
            user_id=USER, deployment_id=app_name, db=db, payload=_update_payload(upsert_flows=[second])
        ),
        lambda db: service.update_snapshot(
            user_id=USER,
            db=db,
            snapshot_id=created.provider_result["flows"][0]["snapshot_id"],
            flow_artifact=BaseFlowArtifact(
                id=first["flow_id"], name="One", description=None, data={"nodes": [], "edges": []}
            ),
        ),
    ):
        session = _Session(fly)
        fly.calls.clear()
        await call(session)
        assert session.fly_calls_at_commit == [0]


async def test_delete_removes_its_app_when_the_machine_was_replaced_by_hand(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    app_name = str(created.id)
    # The Machine was destroyed and made again with flyctl, so the new one does not carry Langflow's mark.
    replacement = {"id": "m9", "state": "started", "region": "iad", "config": {"metadata": {}}, "checks": []}
    fly.apps[app_name]["machines"] = [replacement]
    # The volume the adapter made is still there. Forgetting the deployment would leave the app running.
    await service.delete(user_id=USER, deployment_id=app_name, db=None)
    assert fly.apps == {}


async def test_a_deployment_whose_name_record_is_missing_says_its_metadata_is_unreadable(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    app_name = str(created.id)
    item = await service.get(user_id=USER, deployment_id=app_name, db=None)
    assert item.provider_data["metadata_readable"] is True

    machine = fly.apps[app_name]["machines"][0]
    del machine["config"]["metadata"]["langflow_display_name"]
    item = await service.get(user_id=USER, deployment_id=app_name, db=None)
    # The app name is only a stand-in. It must not replace the name Langflow has stored.
    assert item.provider_data["display_name"] == app_name
    assert item.provider_data["metadata_readable"] is False

    fly.apps[app_name]["machines"] = []
    item = await service.get(user_id=USER, deployment_id=app_name, db=None)
    assert item.provider_data["metadata_readable"] is False


@pytest.mark.parametrize(
    ("state", "waits", "starts"),
    [
        ("suspending", ["suspended", "started"], 1),
        ("stopping", ["stopped", "started"], 1),
        ("starting", ["started"], 0),
    ],
)
async def test_run_lets_a_machine_finish_changing_state_before_it_wakes_it(service, fly, state, waits, starts):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    app_name = str(created.id)
    # Fly Proxy is in the middle of suspending, stopping or starting the Machine when the run arrives.
    fly.apps[app_name]["machines"][0].update(state=state, instance_id="01HMVXC16ED6SHK9452AF029Y7")
    fly.calls.clear()
    result = await service.create_execution(
        user_id=USER, db=None, payload=ExecutionCreate(deployment_id=app_name, provider_data={"input_value": "hi"})
    )
    assert result.provider_result["output_text"] == "echo: hi"
    assert [query["state"] for query in fly.wait_queries] == waits
    # Fly needs the Machine version to wait for "stopped", and only then.
    assert [query.get("instance_id") for query in fly.wait_queries] == [
        "01HMVXC16ED6SHK9452AF029Y7" if waited == "stopped" else None for waited in waits
    ]
    calls = [path.rsplit("/", 1)[-1] for _method, path in fly.calls]
    assert calls.count("start") == starts
    if starts:
        # The start is sent only after the state change is over.
        assert calls.index("wait") < calls.index("start")


async def test_a_rollback_gives_a_restored_flow_the_endpoint_it_had(service, server):
    first, second = _flow("Summarize", "summarize"), _flow("Two", "two")
    created = await service.create(user_id=USER, db=None, payload=_create_payload(first, second))
    app_name = str(created.id)
    await service.update(
        user_id=USER, deployment_id=app_name, db=None, payload=_update_payload(remove_flow_ids=[first["flow_id"]])
    )
    assert set(server.flows) == {second["flow_id"]}

    # Langflow's commit failed, so the same request rolls the deployment back. The flow was renamed
    # since it was deployed, and the mapper can only offer an endpoint built from the new name.
    renamed = {**first, "name": "Summarizer", "endpoint_name": "summarizer"}
    result = await service.update(
        user_id=USER,
        deployment_id=app_name,
        db=None,
        payload=_update_payload(replace_flows=True, upsert_flows=[renamed, second]),
    )
    assert server.flows[first["flow_id"]]["endpoint_name"] == "summarize"
    endpoints = {bound["flow_id"]: bound["endpoint_name"] for bound in result.provider_result["flows"]}
    assert endpoints == {first["flow_id"]: "summarize", second["flow_id"]: "two"}
