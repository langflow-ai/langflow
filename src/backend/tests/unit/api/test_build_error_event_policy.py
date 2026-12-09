from __future__ import annotations

import asyncio
import contextlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks, HTTPException
from langflow.api.v1.schemas import FlowDataRequest
from langflow.events.event_manager import create_default_event_manager
from langflow.services.job_queue.service import JobQueueService
from lfx.schema.schema import InputValueRequest


async def test_generate_flow_events_sanitizes_cooperative_and_queue_fallback_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both generate-flow error paths obey the caller-visible policy."""
    from langflow.api import build

    sensitive_detail = "owner-provider-secret"

    @contextlib.asynccontextmanager
    async def fake_session_scope():
        yield SimpleNamespace()

    monkeypatch.setattr(build, "session_scope", fake_session_scope)
    monkeypatch.setattr(build, "get_chat_service", lambda: SimpleNamespace())
    monkeypatch.setattr(
        build,
        "get_telemetry_service",
        lambda: SimpleNamespace(log_package_playground=AsyncMock()),
    )
    monkeypatch.setattr(
        build,
        "build_graph_from_data",
        AsyncMock(side_effect=RuntimeError(sensitive_detail)),
    )

    queue: asyncio.Queue = asyncio.Queue()
    event_manager = create_default_event_manager(queue)
    producer = build.generate_flow_events(
        flow_id=uuid4(),
        background_tasks=BackgroundTasks(),
        event_manager=event_manager,
        inputs=InputValueRequest(input_value="hello", session="delegate-session"),
        data=FlowDataRequest(nodes=[], edges=[]),
        files=None,
        stop_component_id=None,
        start_component_id=None,
        log_builds=False,
        current_user=SimpleNamespace(id=uuid4()),
        flow_name="shared-flow",
        expose_error_details=False,
    )

    with pytest.raises(HTTPException, match="Workflow execution failed") as exc_info:
        await JobQueueService._guarded_task("job-id", producer, event_manager, queue)
    assert exc_info.value.status_code == 500

    payloads: list[dict] = []
    saw_sentinel = False
    while not queue.empty():
        _event_id, value, _timestamp = queue.get_nowait()
        if value is None:
            saw_sentinel = True
            continue
        payloads.append(json.loads(value))

    error_payloads = [payload for payload in payloads if payload["event"] == "error"]
    assert error_payloads
    assert saw_sentinel
    assert all("Workflow execution failed." in json.dumps(payload) for payload in error_payloads)
    assert sensitive_detail not in json.dumps(payloads)


@pytest.mark.no_blockbuster
async def test_anonymous_public_policy_error_stream_hides_policy_key_and_traceback(
    client, json_memory_chatbot_no_llm, logged_in_headers, monkeypatch
):
    from lfx.services.integration_policy import IntegrationPolicyService
    from lfx.services.policy_bundle import PolicyBundleService, PolicyBundleSnapshot

    flow_data = json.loads(json_memory_chatbot_no_llm)
    flow_data["access_type"] = "PUBLIC"
    created = await client.post("api/v1/flows/", json=flow_data, headers=logged_in_headers)
    assert created.status_code == 201, created.text
    policy_key = "integrations.qaprobe.doc.search"
    bundle = PolicyBundleService()
    bundle.publish(PolicyBundleSnapshot(revision=1, blocked_integration_action_keys={policy_key}))
    service = IntegrationPolicyService(policy_bundle_service=bundle)
    monkeypatch.setattr("lfx.services.deps.get_integration_policy_service", lambda: service)
    integration = SimpleNamespace(
        provider_id="qaprobe",
        capability_manifest=SimpleNamespace(
            capabilities=(
                SimpleNamespace(
                    id="qaprobe.doc.search",
                    policy_keys=(policy_key,),
                    component_ref="ChatInput",
                ),
            )
        ),
    )
    from lfx.extension.bundle_registry import get_default_registry

    monkeypatch.setattr(get_default_registry(), "list_integrations", lambda: [integration])
    client.cookies.clear()
    client.cookies.set("client_id", str(uuid4()))
    response = await client.post(f"api/v1/build_public_tmp/{created.json()['id']}/flow", json={})
    assert response.status_code == 200, response.text
    job_id = response.json()["job_id"]
    events = await client.get(f"api/v1/build_public_tmp/{job_id}/events")
    assert events.status_code == 200, events.text
    payloads = [json.loads(line) for line in events.text.splitlines() if line.strip()]
    errors = [payload for payload in payloads if payload.get("event") == "error"]
    assert errors, events.text
    assert "policy-blocked" in events.text
    assert policy_key not in events.text
    assert "Traceback" not in events.text
    assert "/lfx/" not in events.text


# What Chat Output raises when nothing is connected to it.
_RAW_COMPONENT_ERROR = "Input data cannot be None"
# What a caller without detailed errors sees in place of a component's own error.
_COMPONENT_ERROR_SENTENCE = "A component reported an error."


async def _create_public_flow_with_failing_component(client, json_memory_chatbot_no_llm, headers) -> str:
    """A public flow whose lone Chat Output has nothing connected, so its build fails."""
    flow_data = json.loads(json_memory_chatbot_no_llm)
    flow_data["data"]["nodes"] = [node for node in flow_data["data"]["nodes"] if node["data"]["type"] == "ChatOutput"]
    flow_data["data"]["edges"] = []
    flow_data["access_type"] = "PUBLIC"
    created = await client.post("api/v1/flows/", json=flow_data, headers=headers)
    assert created.status_code == 201, created.text
    return created.json()["id"]


def _component_error_events(events_text: str) -> list[dict]:
    """The error events the failing component sends itself, not the build's terminal error."""
    payloads = [json.loads(line) for line in events_text.splitlines() if line.strip()]
    return [
        payload["data"]
        for payload in payloads
        if payload.get("event") == "error" and ((payload["data"].get("properties") or {}).get("source") or {}).get("id")
    ]


def _error_details(error: dict) -> dict:
    """The error content of an error event, wherever its block sits."""
    return next(
        content
        for block in error["content_blocks"]
        for content in block.get("contents") or []
        if content.get("type") == "error"
    )


def _assert_component_error_is_redacted(events_text: str) -> None:
    errors = _component_error_events(events_text)
    assert errors, events_text
    for error in errors:
        assert error["text"].strip() == _COMPONENT_ERROR_SENTENCE
        details = _error_details(error)
        assert details["traceback"] == ""
        assert _COMPONENT_ERROR_SENTENCE in details["reason"]
    assert _RAW_COMPONENT_ERROR not in events_text
    assert "Traceback" not in events_text
    assert "/lfx/" not in events_text


@pytest.mark.no_blockbuster
async def test_anonymous_public_component_error_stream_hides_traceback(
    client, json_memory_chatbot_no_llm, logged_in_headers
):
    flow_id = await _create_public_flow_with_failing_component(client, json_memory_chatbot_no_llm, logged_in_headers)
    client.cookies.clear()
    client.cookies.set("client_id", str(uuid4()))

    response = await client.post(f"api/v1/build_public_tmp/{flow_id}/flow", json={})
    assert response.status_code == 200, response.text
    events = await client.get(f"api/v1/build_public_tmp/{response.json()['job_id']}/events")
    assert events.status_code == 200, events.text

    _assert_component_error_is_redacted(events.text)


@pytest.mark.no_blockbuster
async def test_logged_in_non_owner_component_error_stream_hides_traceback(
    client, json_memory_chatbot_no_llm, logged_in_headers, user_two
):
    flow_id = await _create_public_flow_with_failing_component(client, json_memory_chatbot_no_llm, logged_in_headers)
    login = await client.post(
        "api/v1/login",
        data={"username": user_two.username, "password": "hashed_password"},  # pragma: allowlist secret
    )
    assert login.status_code == 200, login.text
    visitor_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    # A public flow stays buildable by any signed-in user through the ordinary build route.
    response = await client.post(f"api/v1/build/{flow_id}/flow", json={}, headers=visitor_headers)
    assert response.status_code == 200, response.text
    events = await client.get(f"api/v1/build/{response.json()['job_id']}/events", headers=visitor_headers)
    assert events.status_code == 200, events.text

    _assert_component_error_is_redacted(events.text)


@pytest.mark.no_blockbuster
async def test_signed_in_visitor_cannot_read_the_component_error_back_from_shared_history(
    client, json_memory_chatbot_no_llm, logged_in_headers, user_two
):
    """A signed-in visitor's public run stores its messages under the visitor's own flow ID.

    The shared playground reads that history back, so the stored copy must be as redacted as the stream.
    """
    flow_id = await _create_public_flow_with_failing_component(client, json_memory_chatbot_no_llm, logged_in_headers)
    login = await client.post(
        "api/v1/login",
        data={"username": user_two.username, "password": "hashed_password"},  # pragma: allowlist secret
    )
    assert login.status_code == 200, login.text
    visitor_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    client.cookies.set("client_id", str(uuid4()))

    response = await client.post(f"api/v1/build_public_tmp/{flow_id}/flow", json={}, headers=visitor_headers)
    assert response.status_code == 200, response.text
    events = await client.get(f"api/v1/build_public_tmp/{response.json()['job_id']}/events")
    assert events.status_code == 200, events.text
    _assert_component_error_is_redacted(events.text)

    history = await client.get(
        "api/v1/monitor/messages/shared", params={"source_flow_id": flow_id}, headers=visitor_headers
    )
    assert history.status_code == 200, history.text
    assert history.json(), "the failed run should leave its error message in the visitor's history"
    assert _COMPONENT_ERROR_SENTENCE in history.text
    assert _RAW_COMPONENT_ERROR not in history.text
    assert "Traceback" not in history.text
    assert "/lfx/" not in history.text


@pytest.mark.no_blockbuster
async def test_owner_component_error_stream_keeps_traceback(client, json_memory_chatbot_no_llm, logged_in_headers):
    flow_id = await _create_public_flow_with_failing_component(client, json_memory_chatbot_no_llm, logged_in_headers)

    response = await client.post(f"api/v1/build/{flow_id}/flow", json={}, headers=logged_in_headers)
    assert response.status_code == 200, response.text
    events = await client.get(f"api/v1/build/{response.json()['job_id']}/events", headers=logged_in_headers)
    assert events.status_code == 200, events.text

    errors = _component_error_events(events.text)
    assert errors, events.text
    assert all(_RAW_COMPONENT_ERROR in error["text"] for error in errors)
    assert all("Traceback" in _error_details(error)["traceback"] for error in errors)


def test_shared_vertex_event_hides_restored_credential_params() -> None:
    """The raw V1 end_vertex payload must not echo the owner key used at runtime."""
    from langflow.api.build import _vertex_build_data_for_event

    response = SimpleNamespace(
        model_dump_json=lambda: json.dumps(
            {"params": {"api_key": "owner-secret"}, "data": {"results": "visible-output"}}  # pragma: allowlist secret
        )
    )

    shared_event = _vertex_build_data_for_event(response, redact_build_params=True)
    owner_event = _vertex_build_data_for_event(response, redact_build_params=False)

    assert shared_event == {"params": None, "data": {"results": "visible-output"}}
    assert owner_event["params"]["api_key"] == "owner-secret"  # pragma: allowlist secret
