import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import patch

import aiofiles
import anyio
import pytest
from langflow.services.event_manager import WebhookEventManager, webhook_event_manager


@pytest.fixture(autouse=True)
def _check_openai_api_key_in_environment_variables():
    pass


@asynccontextmanager
async def _wait_for_webhook_completion(flow_id: str, *, expected_runs: int = 1) -> AsyncIterator[None]:
    # Subscribe before the request so even a fast background run cannot finish unnoticed.
    events = await webhook_event_manager.subscribe(flow_id)
    try:
        yield
        with anyio.fail_after(30):
            started_runs: set[str] = set()
            completed_runs: set[str] = set()
            while len(completed_runs) < expected_runs:
                event = await events.get()
                if event["event"] == "vertices_sorted":
                    started_runs.add(event["data"]["run_id"])
                if event["event"] == "error":
                    pytest.fail(f"Webhook execution failed: {event['data']}")
                # Graph events also include an end; wait for the task's own completion verdict.
                if event["event"] == "end" and "success" in event["data"]:
                    run_id = event["data"]["run_id"]
                    assert run_id in started_runs
                    assert event["data"]["success"], event["data"].get("error")
                    completed_runs.add(run_id)
    finally:
        await webhook_event_manager.unsubscribe(flow_id, events)


# =============================================================================
# SUCCESS TESTS
# =============================================================================


async def test_webhook_endpoint_returns_202_accepted(client, added_webhook_test, created_api_key):
    """Test that webhook endpoint returns 202 Accepted on valid request."""
    endpoint_name = added_webhook_test["endpoint_name"]
    endpoint = f"api/v1/webhook/{endpoint_name}"

    payload = {"test_key": "test_value"}
    response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json=payload)

    assert response.status_code == 202
    assert response.json()["message"] == "Task started in the background"
    assert response.json()["status"] == "in progress"


async def test_webhook_endpoint_by_flow_id(client, added_webhook_test, created_api_key):
    """Test that webhook can be accessed by flow ID."""
    flow_id = added_webhook_test["id"]
    endpoint = f"api/v1/webhook/{flow_id}"

    payload = {"data": "test"}
    response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json=payload)

    assert response.status_code == 202


async def test_webhook_with_json_payload(client, added_webhook_test, created_api_key):
    """Test webhook with various JSON payload types."""
    endpoint_name = added_webhook_test["endpoint_name"]
    endpoint = f"api/v1/webhook/{endpoint_name}"

    # Test with nested JSON
    payload = {"nested": {"key": "value", "array": [1, 2, 3]}}
    response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json=payload)
    assert response.status_code == 202

    # Test with array payload
    payload = [{"item": 1}, {"item": 2}]
    response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json=payload)
    assert response.status_code == 202


async def test_webhook_endpoint_requires_api_key_when_auto_login_false(client, added_webhook_test):
    """Test that webhook endpoint requires API key when WEBHOOK_AUTH_ENABLE=true."""
    # Modify the auth_settings.WEBHOOK_AUTH_ENABLE on the real settings service
    from langflow.services.deps import get_settings_service

    settings_service = get_settings_service()
    original_webhook_auth_enable = settings_service.auth_settings.WEBHOOK_AUTH_ENABLE

    try:
        settings_service.auth_settings.WEBHOOK_AUTH_ENABLE = True

        endpoint_name = added_webhook_test["endpoint_name"]
        endpoint = f"api/v1/webhook/{endpoint_name}"

        payload = {"path": "/tmp/test_file.txt"}  # noqa: S108

        # Should fail without API key when webhook auth is enabled
        response = await client.post(endpoint, json=payload)
        assert response.status_code == 403
        assert "API key required when webhook authentication is enabled" in response.json()["detail"]
    finally:
        settings_service.auth_settings.WEBHOOK_AUTH_ENABLE = original_webhook_auth_enable


@pytest.mark.usefixtures("administrator_user")
async def test_webhook_endpoint_with_valid_api_key(client, added_webhook_test, created_api_key):
    """Test that webhook works when valid API key is provided."""
    endpoint_name = added_webhook_test["endpoint_name"]
    endpoint = f"api/v1/webhook/{endpoint_name}"

    # Create a temporary file
    async with aiofiles.tempfile.TemporaryDirectory() as tmp:
        file_path = anyio.Path(tmp) / "test_file.txt"
        payload = {"path": str(file_path)}

        async with _wait_for_webhook_completion(added_webhook_test["id"]):
            response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json=payload)
            assert response.status_code == 202

        assert await file_path.exists(), f"File {file_path} does not exist"

    file_does_not_exist = not await file_path.exists()
    assert file_does_not_exist, f"File {file_path} still exists"


async def test_webhook_endpoint_unauthorized_user_flow(client, added_webhook_test):
    """Test that webhook fails when user doesn't own the flow."""
    # Modify the auth_settings.WEBHOOK_AUTH_ENABLE on the real settings service
    from langflow.services.deps import get_settings_service

    settings_service = get_settings_service()
    original_webhook_auth_enable = settings_service.auth_settings.WEBHOOK_AUTH_ENABLE

    try:
        settings_service.auth_settings.WEBHOOK_AUTH_ENABLE = True

        # This test would need a different user's API key to test authorization
        # For now, we'll use an invalid API key to simulate this
        endpoint_name = added_webhook_test["endpoint_name"]
        endpoint = f"api/v1/webhook/{endpoint_name}"

        payload = {"path": "/tmp/test_file.txt"}  # noqa: S108

        # Should fail with invalid API key
        response = await client.post(endpoint, headers={"x-api-key": "invalid_key"}, json=payload)
        assert response.status_code == 403
        # Error message may be "Invalid API key" or "API key authentication failed" depending on implementation
        assert "api key" in response.json()["detail"].lower()
    finally:
        settings_service.auth_settings.WEBHOOK_AUTH_ENABLE = original_webhook_auth_enable


@pytest.mark.usefixtures("administrator_user")
async def test_webhook_flow_on_run_endpoint(client, added_webhook_test, created_api_key):
    endpoint_name = added_webhook_test["endpoint_name"]
    endpoint = f"api/v1/run/{endpoint_name}?stream=false"
    # Just test that "Random Payload" returns 202
    # returns 202
    payload = {
        "output_type": "any",
    }
    response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json=payload)
    assert response.status_code == 200, response.json()


@pytest.mark.parametrize("identifier", ["id", "endpoint_name"])
async def test_webhook_auth_disabled_still_requires_api_key(client, added_webhook_test, identifier):
    """The legacy flag cannot authorize an anonymous caller as the flow owner."""
    # Modify the auth_settings.WEBHOOK_AUTH_ENABLE on the real settings service
    from langflow.services.deps import get_settings_service

    settings_service = get_settings_service()
    original_webhook_auth_enable = settings_service.auth_settings.WEBHOOK_AUTH_ENABLE

    try:
        settings_service.auth_settings.WEBHOOK_AUTH_ENABLE = False

        endpoint_name = added_webhook_test[identifier]
        endpoint = f"api/v1/webhook/{endpoint_name}"

        payload = {"path": "/tmp/test_auto_login.txt"}  # noqa: S108

        response = await client.post(endpoint, json=payload)
        assert response.status_code == 403
        assert "API key required" in response.json()["detail"]
    finally:
        settings_service.auth_settings.WEBHOOK_AUTH_ENABLE = original_webhook_auth_enable


def test_webhook_auth_enable_defaults_to_true():
    """Regression guard: WEBHOOK_AUTH_ENABLE must default to True (secure by default).

    Defaulting to False previously allowed anyone who knew a flow UUID to execute
    that flow unauthenticated as the flow owner. We read the class-level default
    directly so a stray LANGFLOW_WEBHOOK_AUTH_ENABLE env var can't mask a regression.
    """
    from lfx.services.settings.auth import AuthSettings

    assert AuthSettings.model_fields["WEBHOOK_AUTH_ENABLE"].default is True


async def test_config_reports_effective_webhook_authentication(client, logged_in_headers, monkeypatch):
    """Generated webhook commands must still include the key when the legacy flag is false."""
    from langflow.services.deps import get_settings_service

    monkeypatch.setattr(get_settings_service().auth_settings, "WEBHOOK_AUTH_ENABLE", False)
    response = await client.get("api/v1/config", headers=logged_in_headers)

    assert response.status_code == 200
    assert response.json()["webhook_auth_enable"] is True


async def test_webhook_rejects_unauthenticated_request_by_default(client, added_webhook_test):
    """Under the default config, an unauthenticated POST to /webhook must return 403."""
    from langflow.services.deps import get_settings_service

    settings_service = get_settings_service()
    # Confirm the runtime default matches the secure-by-default value before exercising it.
    assert settings_service.auth_settings.WEBHOOK_AUTH_ENABLE is True

    endpoint = f"api/v1/webhook/{added_webhook_test['endpoint_name']}"
    response = await client.post(endpoint, json={"test": "unauthenticated_trigger"})

    assert response.status_code == 403
    assert "API key required" in response.json()["detail"]


@pytest.mark.parametrize("auth_enabled", [True, False])
async def test_webhook_with_random_payload_requires_auth(client, added_webhook_test, created_api_key, auth_enabled):
    """Test that webhook with random payload still requires authentication."""
    # Modify the auth_settings.WEBHOOK_AUTH_ENABLE on the real settings service
    from langflow.services.deps import get_settings_service

    settings_service = get_settings_service()

    # Ensure we're modifying the same settings service used by the application
    original_webhook_auth_enable = settings_service.auth_settings.WEBHOOK_AUTH_ENABLE

    try:
        settings_service.auth_settings.WEBHOOK_AUTH_ENABLE = auth_enabled

        endpoint_name = added_webhook_test["endpoint_name"]
        endpoint = f"api/v1/webhook/{endpoint_name}"

        # Should fail without API key
        response = await client.post(endpoint, json="Random Payload")
        assert response.status_code == 403

        # Should work with API key (even with random payload)
        response = await client.post(
            endpoint,
            headers={"x-api-key": created_api_key.api_key},
            json="Random Payload",
        )
        assert response.status_code == 202, f"Expected 202, got {response.status_code}: {response.json()}"
    finally:
        settings_service.auth_settings.WEBHOOK_AUTH_ENABLE = original_webhook_auth_enable


@pytest.mark.parametrize("auth_enabled", [True, False])
@pytest.mark.parametrize("identifier", ["id", "endpoint_name"])
async def test_webhook_rejects_another_users_valid_key(
    client, added_webhook_test, created_user_two_api_key, monkeypatch, auth_enabled, identifier
):
    """A real API key cannot trigger a different owner's flow in either configuration."""
    from langflow.services.deps import get_settings_service

    monkeypatch.setattr(get_settings_service().auth_settings, "WEBHOOK_AUTH_ENABLE", auth_enabled)
    response = await client.post(
        f"api/v1/webhook/{added_webhook_test[identifier]}",
        headers={"x-api-key": created_user_two_api_key.api_key},
        json={"data": "test"},
    )

    assert response.status_code == 404


# =============================================================================
# ERROR TESTS
# =============================================================================


async def test_webhook_not_found_invalid_endpoint(client, created_api_key):
    """Test that webhook returns 404 for non-existent endpoint."""
    endpoint = "api/v1/webhook/non-existent-endpoint-12345"
    payload = {"test": "data"}

    response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json=payload)
    assert response.status_code == 404


async def test_webhook_flag_is_off_for_a_saved_trigger_only_flow(client, created_api_key, logged_in_headers):
    """A flow with only an Inbound Webhook trigger is saved with webhook=False, matching the route's 404."""
    from langflow.services.database.models.flow.model import FlowCreate
    from lfx.components.triggers import InboundWebhookTriggerComponent
    from lfx.graph import Graph

    trigger = InboundWebhookTriggerComponent()
    flow = FlowCreate(**Graph(start=trigger, end=trigger).dump(name="Inbound Webhook trigger"))
    response = await client.post("api/v1/flows/", json=flow.model_dump(), headers=logged_in_headers)
    assert response.status_code == 201
    flow_id = response.json()["id"]
    # The canvas saves with PATCH, which recomputes the webhook flag.
    response = await client.patch(f"api/v1/flows/{flow_id}", json={"data": flow.data}, headers=logged_in_headers)
    assert response.status_code == 200
    assert response.json()["webhook"] is False

    response = await client.post(
        f"api/v1/webhook/{flow_id}", headers={"x-api-key": created_api_key.api_key}, json={"k": "v"}
    )
    assert response.status_code == 404


async def test_webhook_payload_goes_only_to_the_webhook_component(client, logged_in_headers):
    """With a Webhook component and an Inbound Webhook trigger, only the Webhook component gets the payload.

    The webhook route sends the payload to each node get_all_webhook_components_in_flow returns.
    """
    from langflow.services.database.models.flow.model import FlowCreate
    from langflow.services.database.models.flow.utils import get_all_webhook_components_in_flow
    from lfx.components.input_output import WebhookComponent
    from lfx.components.triggers import InboundWebhookTriggerComponent
    from lfx.graph import Graph

    webhook = WebhookComponent()
    graph = Graph(start=webhook, end=InboundWebhookTriggerComponent())
    flow = FlowCreate(**graph.dump(name="Webhook and Inbound Webhook trigger"))
    response = await client.post("api/v1/flows/", json=flow.model_dump(), headers=logged_in_headers)
    assert response.status_code == 201
    response = await client.patch(
        f"api/v1/flows/{response.json()['id']}", json={"data": flow.data}, headers=logged_in_headers
    )
    assert response.status_code == 200
    assert response.json()["webhook"] is True

    webhook_nodes = get_all_webhook_components_in_flow(response.json()["data"])
    assert [node["id"] for node in webhook_nodes] == [webhook.get_id()]


@pytest.mark.parametrize("webhook_auth_enable", [False, True])
async def test_webhook_runs_only_flows_with_a_webhook_component(
    client, added_webhook_test, flow_component, created_api_key, logged_in_headers, monkeypatch, webhook_auth_enable
):
    """A flow without a Webhook component gets the same 404 as a missing flow, and no run starts.

    An Inbound Webhook trigger doesn't count as a Webhook component: it has its own signed route.
    """
    from langflow.services.database.models.flow.model import FlowCreate
    from langflow.services.deps import get_settings_service
    from langflow.services.event_manager import webhook_event_manager
    from lfx.components.triggers import InboundWebhookTriggerComponent
    from lfx.graph import Graph

    monkeypatch.setattr(get_settings_service().auth_settings, "WEBHOOK_AUTH_ENABLE", webhook_auth_enable)
    headers = {"x-api-key": created_api_key.api_key}
    trigger = InboundWebhookTriggerComponent()
    trigger_flow = FlowCreate(**Graph(start=trigger, end=trigger).dump(name="Inbound Webhook trigger"))
    response = await client.post("api/v1/flows/", json=trigger_flow.model_dump(), headers=logged_in_headers)
    assert response.status_code == 201
    plain_flow_ids = [flow_component["id"], response.json()["id"]]
    webhook_flow_id = added_webhook_test["id"]
    # A run announces itself on its flow's event stream as soon as it starts.
    plain_events = [await webhook_event_manager.subscribe(flow_id) for flow_id in plain_flow_ids]
    webhook_events = await webhook_event_manager.subscribe(webhook_flow_id)

    try:
        for plain_flow_id in plain_flow_ids:
            response = await client.post(f"api/v1/webhook/{plain_flow_id}", headers=headers, json={"k": "v"})
            assert response.status_code == 404
            assert response.json()["detail"] == f"Flow identifier {plain_flow_id} not found"

        response = await client.post(f"api/v1/webhook/{webhook_flow_id}", headers=headers, json={"k": "v"})
        assert response.status_code == 202
        event = await asyncio.wait_for(webhook_events.get(), timeout=10)
        assert event["event"] == "vertices_sorted"
        # A run scheduled by an earlier call would have announced itself before this one.
        assert all(events.empty() for events in plain_events)
    finally:
        for plain_flow_id, events in zip(plain_flow_ids, plain_events, strict=True):
            await webhook_event_manager.unsubscribe(plain_flow_id, events)
        await webhook_event_manager.unsubscribe(webhook_flow_id, webhook_events)


# async def test_webhook_not_found_invalid_flow_id(client, created_api_key):
#     """Test that webhook returns 404 for invalid flow ID."""
#     endpoint = "api/v1/webhook/00000000-0000-0000-0000-000000000000"
#     payload = {"test": "data"}

#     response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json=payload)
#     assert response.status_code == 404


async def test_webhook_invalid_api_key(client, added_webhook_test):
    """Test that webhook returns 403 for invalid API key when auth is enabled."""
    from fastapi import HTTPException

    with patch(
        "langflow.api.v1.endpoints.get_webhook_user",
        side_effect=HTTPException(status_code=403, detail="Invalid API key"),
    ):
        endpoint_name = added_webhook_test["endpoint_name"]
        endpoint = f"api/v1/webhook/{endpoint_name}"
        payload = {"test": "data"}

        response = await client.post(endpoint, headers={"x-api-key": "invalid-api-key"}, json=payload)
        assert response.status_code == 403
        assert "api key" in response.json()["detail"].lower()


async def test_webhook_missing_api_key_when_required(client, added_webhook_test):
    """Test that webhook returns 403 when API key is missing and auth is enabled."""
    from fastapi import HTTPException

    with patch(
        "langflow.api.v1.endpoints.get_webhook_user",
        side_effect=HTTPException(status_code=403, detail="API key required when webhook authentication is enabled"),
    ):
        endpoint_name = added_webhook_test["endpoint_name"]
        endpoint = f"api/v1/webhook/{endpoint_name}"
        payload = {"test": "data"}

        response = await client.post(endpoint, json=payload)
        assert response.status_code == 403
        assert "API key required" in response.json()["detail"]


# =============================================================================
# EDGE CASE TESTS
# =============================================================================


async def test_webhook_with_empty_payload(client, added_webhook_test, created_api_key):
    """Test webhook with empty JSON payload."""
    endpoint_name = added_webhook_test["endpoint_name"]
    endpoint = f"api/v1/webhook/{endpoint_name}"

    response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json={})
    assert response.status_code == 202


async def test_webhook_with_string_payload(client, added_webhook_test, created_api_key):
    """Test webhook with string payload instead of JSON object."""
    endpoint_name = added_webhook_test["endpoint_name"]
    endpoint = f"api/v1/webhook/{endpoint_name}"

    response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json="plain string")
    assert response.status_code == 202


async def test_webhook_with_null_payload_returns_bad_request(client, added_webhook_test, created_api_key):
    """Test webhook with null payload returns 400 Bad Request."""
    endpoint_name = added_webhook_test["endpoint_name"]
    endpoint = f"api/v1/webhook/{endpoint_name}"

    response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json=None)
    # Null payload is not valid JSON body, returns 400
    assert response.status_code == 400


async def test_webhook_with_large_payload(client, added_webhook_test, created_api_key):
    """Test webhook with large payload."""
    endpoint_name = added_webhook_test["endpoint_name"]
    endpoint = f"api/v1/webhook/{endpoint_name}"

    # Create a large payload
    large_payload = {"data": "x" * 10000, "items": list(range(1000))}
    response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json=large_payload)
    assert response.status_code == 202


async def test_webhook_with_special_characters_in_payload(client, added_webhook_test, created_api_key):
    """Test webhook with special characters in payload."""
    endpoint_name = added_webhook_test["endpoint_name"]
    endpoint = f"api/v1/webhook/{endpoint_name}"

    payload = {
        "unicode": "こんにちは世界 🌍",
        "special": "<script>alert('xss')</script>",
        "quotes": 'He said "hello"',
        "newlines": "line1\nline2\rline3",
    }
    response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json=payload)
    assert response.status_code == 202


# =============================================================================
# VERTEX BUILD TESTS
# =============================================================================


@pytest.mark.usefixtures("administrator_user")
async def test_webhook_creates_vertex_builds(client, added_webhook_test, created_api_key):
    """Test that webhook execution creates vertex builds in the database."""
    flow_id = added_webhook_test["id"]
    endpoint_name = added_webhook_test["endpoint_name"]
    endpoint = f"api/v1/webhook/{endpoint_name}"

    # Execute the webhook
    payload = {"test": "vertex_build_test"}
    async with _wait_for_webhook_completion(flow_id):
        response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json=payload)
        assert response.status_code == 202

    # Check vertex builds were created
    builds_endpoint = f"api/v1/monitor/builds?flow_id={flow_id}"
    builds_response = await client.get(builds_endpoint, headers={"x-api-key": created_api_key.api_key})

    assert builds_response.status_code == 200
    builds_data = builds_response.json()
    assert "vertex_builds" in builds_data
    # Should have at least one vertex build (Webhook component)
    assert len(builds_data["vertex_builds"]) > 0


async def test_webhook_vertex_builds_contain_expected_data(client, added_webhook_test, created_api_key):
    """Test that vertex builds contain expected structure and data."""
    flow_id = added_webhook_test["id"]
    endpoint_name = added_webhook_test["endpoint_name"]
    endpoint = f"api/v1/webhook/{endpoint_name}"

    # Execute the webhook
    payload = {"verify": "structure"}
    response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json=payload)
    assert response.status_code == 202

    # Wait for background task to complete
    await asyncio.sleep(2)

    # Check vertex builds
    builds_endpoint = f"api/v1/monitor/builds?flow_id={flow_id}"
    builds_response = await client.get(builds_endpoint, headers={"x-api-key": created_api_key.api_key})

    assert builds_response.status_code == 200
    builds_data = builds_response.json()

    # Verify structure of vertex builds
    for builds in builds_data["vertex_builds"].values():
        assert isinstance(builds, list)
        for build in builds:
            assert "id" in build
            assert "valid" in build
            assert "timestamp" in build
            assert "flow_id" in build
            assert str(build["flow_id"]) == flow_id


@pytest.mark.usefixtures("administrator_user")
async def test_webhook_multiple_executions_create_multiple_builds(client, added_webhook_test, created_api_key):
    """Test that multiple webhook executions create multiple vertex builds."""
    flow_id = added_webhook_test["id"]
    endpoint_name = added_webhook_test["endpoint_name"]
    endpoint = f"api/v1/webhook/{endpoint_name}"

    async with _wait_for_webhook_completion(flow_id, expected_runs=3):
        for i in range(3):
            payload = {"execution": i}
            response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json=payload)
            assert response.status_code == 202

    # Check vertex builds
    builds_endpoint = f"api/v1/monitor/builds?flow_id={flow_id}"
    builds_response = await client.get(builds_endpoint, headers={"x-api-key": created_api_key.api_key})

    assert builds_response.status_code == 200
    builds_data = builds_response.json()

    # Should have vertex builds
    assert len(builds_data["vertex_builds"]) > 0


async def test_vertex_builds_endpoint_returns_empty_for_new_flow(client, logged_in_headers):
    """Test that vertex builds endpoint returns empty for a flow with no executions."""
    from langflow.services.database.models.flow.model import FlowCreate
    from lfx.components.input_output import ChatInput
    from lfx.graph import Graph

    # Create a new flow without executing it
    chat_input = ChatInput()
    graph = Graph(start=chat_input, end=chat_input)
    graph_dict = graph.dump(name="Empty Test Flow")
    flow = FlowCreate(**graph_dict)

    response = await client.post("api/v1/flows/", json=flow.model_dump(), headers=logged_in_headers)
    assert response.status_code == 201
    flow_id = response.json()["id"]

    try:
        # Check vertex builds - should be empty
        builds_endpoint = f"api/v1/monitor/builds?flow_id={flow_id}"
        builds_response = await client.get(builds_endpoint, headers=logged_in_headers)

        assert builds_response.status_code == 200
        builds_data = builds_response.json()
        assert builds_data["vertex_builds"] == {}
    finally:
        # Cleanup
        await client.delete(f"api/v1/flows/{flow_id}", headers=logged_in_headers)


# =============================================================================
# WEBHOOK EVENT MANAGER TESTS
# =============================================================================


async def test_webhook_event_manager_subscribe_unsubscribe():
    """Test subscribing and unsubscribing from webhook events."""
    manager = WebhookEventManager()
    flow_id = "test-flow-123"

    # Initially no listeners
    assert not manager.has_listeners(flow_id)

    # Subscribe
    queue = await manager.subscribe(flow_id)
    assert manager.has_listeners(flow_id)

    # Unsubscribe
    await manager.unsubscribe(flow_id, queue)
    assert not manager.has_listeners(flow_id)


async def test_webhook_event_manager_emit():
    """Test emitting events to subscribers."""
    manager = WebhookEventManager()
    flow_id = "test-flow-456"

    # Subscribe
    queue = await manager.subscribe(flow_id)

    # Emit event
    await manager.emit(flow_id, "test_event", {"key": "value"})

    # Check event was received
    event = await asyncio.wait_for(queue.get(), timeout=1.0)
    assert event["event"] == "test_event"
    assert event["data"] == {"key": "value"}
    assert "timestamp" in event

    # Cleanup
    await manager.unsubscribe(flow_id, queue)


async def test_webhook_event_manager_emit_no_listeners():
    """Test that emit with no listeners doesn't raise errors."""
    manager = WebhookEventManager()
    flow_id = "test-flow-789"

    # Should not raise any errors
    await manager.emit(flow_id, "test_event", {"key": "value"})


async def test_webhook_event_manager_duration_tracking():
    """Test build duration tracking."""
    manager = WebhookEventManager()
    flow_id = "test-flow-duration"
    vertex_id = "vertex-1"

    # Record start time
    manager.record_build_start(flow_id, vertex_id)

    # Wait a bit
    await asyncio.sleep(0.1)

    # Get duration
    duration = manager.get_build_duration(flow_id, vertex_id)
    assert duration is not None
    assert "ms" in duration  # Should be in milliseconds format

    # Duration should be cleared after getting it
    duration_again = manager.get_build_duration(flow_id, vertex_id)
    assert duration_again is None


async def test_webhook_event_manager_format_duration():
    """Test duration formatting."""
    # Test milliseconds
    assert WebhookEventManager._format_duration(0.5) == "500 ms"
    assert WebhookEventManager._format_duration(0.999) == "999 ms"

    # Test seconds
    assert WebhookEventManager._format_duration(1.0) == "1.0 s"
    assert WebhookEventManager._format_duration(30.5) == "30.5 s"

    # Test minutes
    assert WebhookEventManager._format_duration(60.0) == "1m 0.0s"
    assert WebhookEventManager._format_duration(90.5) == "1m 30.5s"


async def test_webhook_event_manager_multiple_subscribers():
    """Test multiple subscribers receive the same events."""
    manager = WebhookEventManager()
    flow_id = "test-flow-multi"

    # Subscribe multiple times
    queue1 = await manager.subscribe(flow_id)
    queue2 = await manager.subscribe(flow_id)

    # Emit event
    await manager.emit(flow_id, "broadcast", {"msg": "hello"})

    # Both should receive the event
    event1 = await asyncio.wait_for(queue1.get(), timeout=1.0)
    event2 = await asyncio.wait_for(queue2.get(), timeout=1.0)

    assert event1["data"] == {"msg": "hello"}
    assert event2["data"] == {"msg": "hello"}

    # Cleanup
    await manager.unsubscribe(flow_id, queue1)
    await manager.unsubscribe(flow_id, queue2)


# =============================================================================
# UNIT TESTS - PURE FUNCTIONS (NO DB, NO FIXTURES)
# =============================================================================


class TestGetVertexIdsFromFlow:
    """Unit tests for _get_vertex_ids_from_flow helper function."""

    def test_returns_empty_list_when_flow_data_is_none(self):
        """Should return empty list when flow.data is None."""
        from unittest.mock import Mock

        from langflow.api.v1.endpoints import _get_vertex_ids_from_flow

        flow = Mock()
        flow.data = None

        result = _get_vertex_ids_from_flow(flow)

        assert result == []

    def test_returns_empty_list_when_nodes_is_empty(self):
        """Should return empty list when nodes array is empty."""
        from unittest.mock import Mock

        from langflow.api.v1.endpoints import _get_vertex_ids_from_flow

        flow = Mock()
        flow.data = {"nodes": []}

        result = _get_vertex_ids_from_flow(flow)

        assert result == []

    def test_returns_empty_list_when_nodes_key_missing(self):
        """Should return empty list when nodes key is missing."""
        from unittest.mock import Mock

        from langflow.api.v1.endpoints import _get_vertex_ids_from_flow

        flow = Mock()
        flow.data = {"other_key": "value"}

        result = _get_vertex_ids_from_flow(flow)

        assert result == []

    def test_extracts_vertex_ids_from_nodes(self):
        """Should extract all vertex IDs from nodes."""
        from unittest.mock import Mock

        from langflow.api.v1.endpoints import _get_vertex_ids_from_flow

        flow = Mock()
        flow.data = {
            "nodes": [
                {"id": "vertex-1", "type": "ChatInput"},
                {"id": "vertex-2", "type": "ChatOutput"},
                {"id": "vertex-3", "type": "LLM"},
            ]
        }

        result = _get_vertex_ids_from_flow(flow)

        assert result == ["vertex-1", "vertex-2", "vertex-3"]

    def test_skips_nodes_without_id(self):
        """Should skip nodes that don't have an id field."""
        from unittest.mock import Mock

        from langflow.api.v1.endpoints import _get_vertex_ids_from_flow

        flow = Mock()
        flow.data = {
            "nodes": [
                {"id": "vertex-1", "type": "ChatInput"},
                {"type": "NoIdNode"},  # No id
                {"id": None, "type": "NullId"},  # None id
                {"id": "vertex-2", "type": "ChatOutput"},
            ]
        }

        result = _get_vertex_ids_from_flow(flow)

        assert result == ["vertex-1", "vertex-2"]


# =============================================================================
# UNIT TESTS - SIMPLE_RUN_FLOW_TASK (WITH MOCKS)
# =============================================================================


class TestSimpleRunFlowTask:
    """Unit tests for simple_run_flow_task function."""

    async def test_emits_vertices_sorted_event_when_emit_events_true(self):
        """Should emit vertices_sorted event when emit_events=True and has listeners."""
        from unittest.mock import AsyncMock, Mock, patch

        from langflow.api.v1.endpoints import simple_run_flow_task

        flow = Mock()
        flow.id = "test-flow-id"
        flow.data = {"nodes": [{"id": "v1"}, {"id": "v2"}]}

        input_request = Mock()

        with (
            patch("langflow.api.v1.endpoints.simple_run_flow", new_callable=AsyncMock) as mock_run,
            patch("langflow.api.v1.endpoints.webhook_event_manager") as mock_manager,
        ):
            mock_run.return_value = {"result": "success"}
            mock_manager.emit = AsyncMock()

            await simple_run_flow_task(
                flow=flow,
                input_request=input_request,
                emit_events=True,
                flow_id="test-flow-id",
                run_id="run-123",
            )

            # Should emit vertices_sorted
            mock_manager.emit.assert_any_call(
                "test-flow-id",
                "vertices_sorted",
                {"ids": ["v1", "v2"], "to_run": ["v1", "v2"], "run_id": "run-123"},
            )

            # Should emit end with success
            mock_manager.emit.assert_any_call(
                "test-flow-id",
                "end",
                {"run_id": "run-123", "success": True},
            )

    async def test_does_not_emit_events_when_emit_events_false(self):
        """Should not emit events when emit_events=False."""
        from unittest.mock import AsyncMock, Mock, patch

        from langflow.api.v1.endpoints import simple_run_flow_task

        flow = Mock()
        flow.id = "test-flow-id"
        flow.data = {"nodes": [{"id": "v1"}]}

        input_request = Mock()

        with (
            patch("langflow.api.v1.endpoints.simple_run_flow", new_callable=AsyncMock) as mock_run,
            patch("langflow.api.v1.endpoints.webhook_event_manager") as mock_manager,
        ):
            mock_run.return_value = {"result": "success"}
            mock_manager.emit = AsyncMock()

            await simple_run_flow_task(
                flow=flow,
                input_request=input_request,
                emit_events=False,
                flow_id="test-flow-id",
            )

            # Should NOT emit any events
            mock_manager.emit.assert_not_called()

    async def test_emits_error_event_on_exception(self):
        """Should emit end event with error when exception occurs."""
        from unittest.mock import AsyncMock, Mock, patch

        from langflow.api.v1.endpoints import simple_run_flow_task

        flow = Mock()
        flow.id = "test-flow-id"
        flow.data = {"nodes": [{"id": "v1"}]}

        input_request = Mock()

        with (
            patch("langflow.api.v1.endpoints.simple_run_flow", new_callable=AsyncMock) as mock_run,
            patch("langflow.api.v1.endpoints.webhook_event_manager") as mock_manager,
            patch("langflow.api.v1.endpoints.logger") as mock_logger,
        ):
            mock_run.side_effect = Exception("Test error")
            mock_manager.emit = AsyncMock()
            mock_logger.aexception = AsyncMock()

            result = await simple_run_flow_task(
                flow=flow,
                input_request=input_request,
                emit_events=True,
                flow_id="test-flow-id",
                run_id="run-456",
            )

            # Should return None on error
            assert result is None

            # Should emit end with error
            mock_manager.emit.assert_called_with(
                "test-flow-id",
                "end",
                {"run_id": "run-456", "success": False, "error": "Test error"},
            )

    async def test_logs_telemetry_on_success(self):
        """Should log telemetry on successful execution."""
        from unittest.mock import AsyncMock, Mock, patch

        from langflow.api.v1.endpoints import simple_run_flow_task

        flow = Mock()
        flow.id = "test-flow-id"
        flow.data = {"nodes": []}

        input_request = Mock()
        telemetry_service = Mock()
        telemetry_service.log_package_run = AsyncMock()

        with patch("langflow.api.v1.endpoints.simple_run_flow", new_callable=AsyncMock) as mock_run:
            mock_run.return_value = {"result": "success"}

            await simple_run_flow_task(
                flow=flow,
                input_request=input_request,
                telemetry_service=telemetry_service,
                start_time=0.0,
                run_id="run-789",
            )

            # Should log telemetry
            telemetry_service.log_package_run.assert_called_once()
            call_args = telemetry_service.log_package_run.call_args[0][0]
            assert call_args.run_is_webhook is True
            assert call_args.run_success is True


# =============================================================================
# UNIT TESTS - WEBHOOK_EVENTS_STREAM AUTHENTICATION (WITH MOCKS)
# =============================================================================


class TestWebhookEventsStreamAuth:
    """Tests for webhook_events_stream authentication."""

    async def test_raises_404_when_user_does_not_own_flow(self):
        """Should raise 404 when authenticated user doesn't own the flow."""
        from unittest.mock import Mock, patch

        from fastapi import HTTPException
        from langflow.api.v1.endpoints import get_flow_for_sse_user

        mock_user = Mock()
        mock_user.id = "different-user-id"

        # Mock get_flow_by_id_or_endpoint_name to raise 404 as it would if user doesn't own it
        with patch("langflow.api.v1.endpoints.get_flow_by_id_or_endpoint_name") as mock_get_flow:
            mock_get_flow.side_effect = HTTPException(status_code=404, detail="Flow identifier test-flow-id not found")

            with pytest.raises(HTTPException) as exc_info:
                await get_flow_for_sse_user(
                    flow_id_or_name="test-flow-id",
                    user=mock_user,
                )

        assert exc_info.value.status_code == 404
        assert "Flow identifier test-flow-id not found" in exc_info.value.detail

    async def test_webhook_events_stream_cross_user_access_returns_404(
        self, client, added_webhook_test, user_two_api_key
    ):
        """Regression test: cross-user access to /webhook-events/{id} returns 404, not 403.

        This ensures no existence oracle is exposed.
        """
        flow_id = added_webhook_test["id"]
        endpoint = f"api/v1/webhook-events/{flow_id}"

        # Clear cookies to ensure we don't use the identity from added_webhook_test/logged_in_headers
        client.cookies.clear()

        # Access with User 2's API key
        response = await client.get(endpoint, params={"x-api-key": user_two_api_key})

        # Should return 404 because the flow doesn't belong to User 2
        assert response.status_code == 404
        assert f"Flow identifier {flow_id} not found" in response.json()["detail"]

    async def test_webhook_events_stream_cross_user_endpoint_name_returns_404(
        self, client, added_webhook_test, user_two_api_key
    ):
        """Regression test: cross-user access to SSE via endpoint_name returns 404."""
        endpoint_name = added_webhook_test["endpoint_name"]
        endpoint = f"api/v1/webhook-events/{endpoint_name}"

        # Clear cookies to ensure we don't use the identity from added_webhook_test/logged_in_headers
        client.cookies.clear()

        # Access with User 2's API key
        response = await client.get(endpoint, params={"x-api-key": user_two_api_key})

        # Should return 404 because the flow doesn't belong to User 2
        assert response.status_code == 404
        assert f"Flow identifier {endpoint_name} not found" in response.json()["detail"]

    async def test_sse_route_calls_ensure_flow_permission_for_shared_flow(self):
        """Regression: webhook_events_stream must enforce flow:read before subscribing.

        The SSE dependency widens to share-aware lookup when an authz plugin is
        active, so a non-owner *could* resolve another user's flow.  The route
        guards against this by calling ``ensure_flow_permission`` before any
        event-bus subscription happens — without that, a non-owner with
        cross-user fetch enabled could exfiltrate webhook event payloads for
        another user's flow.
        """
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from uuid import uuid4

        from fastapi import HTTPException
        from langflow.api.v1 import endpoints as endpoints_module

        owner = SimpleNamespace(id=uuid4(), is_superuser=False)
        attacker = SimpleNamespace(id=uuid4(), is_superuser=False)
        flow = SimpleNamespace(
            id=uuid4(),
            name="shared-flow",
            user_id=owner.id,
            workspace_id=None,
            folder_id=None,
        )
        auth = endpoints_module.SseAuth(user=attacker, flow=flow)

        async def _deny(*_args, **_kwargs):
            raise HTTPException(status_code=403, detail="Permission denied")

        # Subscribe must NOT be reached when permission is denied — if the
        # route accidentally falls through to event_generator() and calls
        # subscribe(), this AsyncMock will fail the test.
        subscribe_mock = AsyncMock(side_effect=AssertionError("subscribe() must not be called when authz denies"))

        with (
            patch.object(endpoints_module, "ensure_flow_permission", side_effect=_deny),
            patch.object(endpoints_module.webhook_event_manager, "subscribe", subscribe_mock),
        ):
            request_stub = SimpleNamespace()
            with pytest.raises(HTTPException) as exc_info:
                # The deny raises before the session is touched; a mock satisfies
                # the transaction-release parameter added for #14445.
                await endpoints_module.webhook_events_stream(auth=auth, request=request_stub, session=AsyncMock())

        assert exc_info.value.status_code == 403
        subscribe_mock.assert_not_awaited()

    async def test_webhook_run_cross_user_uuid_returns_404(self, client, added_webhook_test, user_two_api_key):
        """Regression test: cross-user access to run webhook via UUID returns 404."""
        flow_id = added_webhook_test["id"]
        endpoint = f"api/v1/webhook/{flow_id}"

        # Clear cookies to ensure we don't use the identity from added_webhook_test/logged_in_headers
        client.cookies.clear()

        # Access with User 2's API key
        response = await client.post(endpoint, json={"test": "data"}, params={"x-api-key": user_two_api_key})

        # Should return 404 because the flow doesn't belong to User 2
        # If it returns 403, it's an existence oracle
        assert response.status_code == 404
        assert f"Flow identifier {flow_id} not found" in response.json()["detail"]

    async def test_webhook_run_cross_user_endpoint_name_returns_404(self, client, added_webhook_test, user_two_api_key):
        """Regression test: cross-user access to run webhook via endpoint_name returns 404."""
        endpoint_name = added_webhook_test["endpoint_name"]
        endpoint = f"api/v1/webhook/{endpoint_name}"

        # Clear cookies to ensure we don't use the identity from added_webhook_test/logged_in_headers
        client.cookies.clear()

        # Access with User 2's API key
        response = await client.post(endpoint, json={"test": "data"}, params={"x-api-key": user_two_api_key})

        # Should return 404 because the flow doesn't belong to User 2
        assert response.status_code == 404
        assert f"Flow identifier {endpoint_name} not found" in response.json()["detail"]


def _enable_serving_required(monkeypatch):
    """Turn on the serving end-user feature with identity REQUIRED, on the live settings."""
    from lfx.services.deps import get_settings_service

    settings = get_settings_service().settings
    monkeypatch.setattr(settings, "serving_end_user_header", "X-End-User-Id")
    monkeypatch.setattr(settings, "serving_trust_proxy_headers", True)
    monkeypatch.setattr(settings, "serving_end_user_required", True)


async def test_webhook_required_identity_absent_is_rejected_401(
    client, added_webhook_test, created_api_key, monkeypatch
):
    """I3: a webhook with no identity is a SYNCHRONOUS 401 when identity is required.

    The run executes in a fire-and-forget task that can't surface an error, so the gate must fire in
    the endpoint before scheduling — otherwise a required-but-absent identity would 202 and be
    silently dropped.
    """
    _enable_serving_required(monkeypatch)
    endpoint = f"api/v1/webhook/{added_webhook_test['endpoint_name']}"
    resp = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json={"k": "v"})
    assert resp.status_code == 401, resp.text
    assert resp.json()["detail"]["code"] == "END_USER_IDENTITY_REQUIRED"


async def test_webhook_required_identity_present_is_accepted(client, added_webhook_test, created_api_key, monkeypatch):
    # With the header present the gate passes and the run is scheduled as usual (202).
    _enable_serving_required(monkeypatch)
    endpoint = f"api/v1/webhook/{added_webhook_test['endpoint_name']}"
    resp = await client.post(
        endpoint,
        headers={"x-api-key": created_api_key.api_key, "X-End-User-Id": "alice"},
        json={"k": "v"},
    )
    assert resp.status_code == 202, resp.text


async def test_webhook_route_names_the_webhook_execution_family(
    client, added_webhook_test, created_api_key, monkeypatch
):
    """INT-6: the route, not the task's default, chooses the privileged family.

    ``simple_run_flow_task`` defaults to the actor family (``v1_run``) so an
    unconverted caller cannot silently inherit the flow owner's credentials;
    ``webhook`` -- the one genuinely unattended caller -- is named at the route.
    """
    import inspect

    from langflow.api.utils.execution_principal import FAMILY_V1_RUN, FAMILY_WEBHOOK
    from langflow.api.v1 import endpoints

    default_family = inspect.signature(endpoints.simple_run_flow_task).parameters["execution_family"].default
    assert default_family == FAMILY_V1_RUN

    captured: dict = {}
    started = asyncio.Event()

    async def _record_task(**kwargs):
        captured.update(kwargs)
        started.set()

    monkeypatch.setattr(endpoints, "simple_run_flow_task", _record_task)

    endpoint = f"api/v1/webhook/{added_webhook_test['endpoint_name']}"
    response = await client.post(endpoint, headers={"x-api-key": created_api_key.api_key}, json={"k": "v"})

    assert response.status_code == 202, response.text
    # asyncio.timeout() is 3.11+; this suite still runs on 3.10, so use wait_for.
    await asyncio.wait_for(started.wait(), timeout=10)
    assert captured["execution_family"] == FAMILY_WEBHOOK
