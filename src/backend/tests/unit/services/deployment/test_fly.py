"""Tests for the Fly.io deployment adapter.

The Machines API and the deployed Langflow server are replaced by in-memory
fakes behind ``httpx.MockTransport``, so the real client code runs end to end.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import uuid4

import httpx
import pytest
from langflow.services.adapters.deployment.fly import client as fly_client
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
    DeploymentNotFoundError,
    DeploymentTimeoutError,
    InvalidContentError,
    OperationNotSupportedError,
    RateLimitError,
    ResourceConflictError,
    ResourceNotFoundError,
    ServiceUnavailableError,
)
from lfx.services.adapters.deployment.schema import (
    BaseDeploymentData,
    DeploymentCreate,
    DeploymentListParams,
    DeploymentType,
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

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v1")
        self.calls.append((request.method, path))
        if request.headers.get("authorization") != self.valid_token:
            return httpx.Response(401, json={"error": "unauthorized"})
        body = json.loads(request.content) if request.content else {}
        parts = [part for part in path.split("/") if part]

        if parts == ["apps"] and request.method == "GET":
            return httpx.Response(200, json={"apps": [{"name": name} for name in self.apps]})
        if parts == ["apps"] and request.method == "POST":
            if body["name"] in self.apps:
                return httpx.Response(422, json={"error": "Name has already been taken"})
            self.apps[body["name"]] = {"org": body["org_slug"], "secrets": {}, "machines": [], "ips": []}
            return httpx.Response(201, json={})

        app = self.apps.get(parts[1]) if len(parts) > 1 else None
        if app is None:
            return httpx.Response(404, json={"error": "app not found"})
        if len(parts) == 2 and request.method == "DELETE":
            del self.apps[parts[1]]
            return httpx.Response(202, json={})
        if parts[2:] == ["ip_assignments"]:
            app["ips"].append(body["type"])
            return httpx.Response(200, json={"ip": "1.2.3.4"})
        if parts[2:] == ["secrets"]:
            app["secrets"].update(body["values"])
            return httpx.Response(200, json={"version": 7})
        if parts[2:] == ["volumes"]:
            return httpx.Response(201, json={"id": "vol_1"})
        if parts[2:] == ["machines"] and request.method == "POST":
            if self.fail_machine_create:
                return httpx.Response(500, json={"error": "no capacity"})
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
        if parts[2:] == ["machines", "m1", "metadata"]:
            app["machines"][0]["config"]["metadata"].update(body["metadata"])
            return httpx.Response(204)
        if parts[2:] == ["machines", "m1", "start"]:
            app["machines"][0]["state"] = "started"
            return httpx.Response(200, json={"ok": True})
        if parts[2:] == ["machines", "m1", "wait"]:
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
        body = json.loads(request.content)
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
    assert binding["snapshot_id"] == f"{app_name}:{flow['flow_id']}"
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
        provider_data={"display_name": "x", "flows": [], "llm": "gpt"},
    )
    with pytest.raises(InvalidContentError):
        await service.create(user_id=USER, db=None, payload=payload)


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
    assert [snapshot.id for snapshot in snapshots.snapshots] == [f"{app_name}:{flow['flow_id']}"]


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


async def test_run_needs_a_flow_choice_when_several_are_loaded(service, server):
    first, second = _flow("One", "one"), _flow("Two", "two")
    created = await service.create(user_id=USER, db=None, payload=_create_payload(first, second))
    with pytest.raises(Exception, match="several flows"):
        await service.create_execution(
            user_id=USER, db=None, payload=ExecutionCreate(deployment_id=str(created.id), provider_data={"input": "x"})
        )
    await service.create_execution(
        user_id=USER,
        db=None,
        payload=ExecutionCreate(deployment_id=str(created.id), provider_data={"input": "x", "flow": "two"}),
    )
    assert server.runs[-1]["flow"] == "two"


# --- delete and the rest ---------------------------------------------------------------------------


async def test_delete_removes_the_app_and_a_second_delete_is_not_found(service, fly):
    created = await service.create(user_id=USER, db=None, payload=_create_payload(_flow()))
    await service.delete(user_id=USER, deployment_id=str(created.id), db=None)
    assert fly.apps == {}
    with pytest.raises(DeploymentNotFoundError):
        await service.delete(user_id=USER, deployment_id=str(created.id), db=None)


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
        await service.update(user_id=USER, deployment_id="lf-x", payload=None, db=None)
    with pytest.raises(OperationNotSupportedError):
        await service.redeploy(user_id=USER, deployment_id="lf-x", db=None)
    with pytest.raises(OperationNotSupportedError):
        await service.duplicate(user_id=USER, deployment_id="lf-x", db=None)
    with pytest.raises(OperationNotSupportedError):
        await service.get_execution(user_id=USER, execution_id="x", db=None)
