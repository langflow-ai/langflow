from __future__ import annotations

import inspect
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING
from uuid import uuid4

from fastapi import HTTPException, Request
from langflow.api.utils.execution_errors import (
    SAFE_WORKFLOW_ERROR_MESSAGE,
    error_details_for_client,
    error_for_client,
)

if TYPE_CHECKING:
    import pytest


def test_delegated_error_details_hide_message_and_traceback() -> None:
    sensitive_detail = "owner-provider-sensitive-value"

    details = error_details_for_client(
        RuntimeError(sensitive_detail),
        expose_details=False,
        stack_trace=f"Traceback: provider value={sensitive_detail}",
    )

    assert details.message == "Workflow execution failed."
    assert details.stack_trace == ""
    assert sensitive_detail not in repr(details)


def test_owner_error_details_preserve_debugging_context() -> None:
    message = "owner-visible component failure"
    stack_trace = "Traceback: owner debugging context"

    details = error_details_for_client(
        RuntimeError(message),
        expose_details=True,
        stack_trace=stack_trace,
    )

    assert details.message == message
    assert details.stack_trace == stack_trace


def test_execution_helpers_fail_closed_by_default() -> None:
    from langflow.api import build
    from langflow.api.v1 import endpoints
    from langflow.api.v2 import workflow_execution

    helpers = (
        build.start_flow_build,
        build.generate_flow_events,
        endpoints.simple_run_flow,
        endpoints.run_flow_generator,
        workflow_execution._stream_event_frames,
    )

    for helper in helpers:
        assert inspect.signature(helper).parameters["expose_error_details"].default is False


def test_delegated_http_error_preserves_status_while_redacting_detail() -> None:
    error = HTTPException(status_code=422, detail="sensitive validation detail")

    sanitized = error_for_client(error, expose_details=False)

    assert isinstance(sanitized, HTTPException)
    assert sanitized.status_code == 422
    assert sanitized.detail == SAFE_WORKFLOW_ERROR_MESSAGE


def _policy_failure_as_a_run_raises_it() -> Exception:
    """A blocked model as `/run` sees it: the policy error inside the vertex and graph wrappers."""
    from lfx.exceptions.component import ComponentBuildError
    from lfx.services.model_provider_policy import ModelProviderPolicyError, ModelProviderPolicyPurpose

    try:
        try:
            try:
                provider = "openai"
                raise ModelProviderPolicyError(provider, ModelProviderPolicyPurpose.USE, model_name="gpt-4.1-mini")
            except ModelProviderPolicyError as policy:
                msg = "Error building Component Language Model"
                raise ComponentBuildError(msg, "tb") from policy
        except ComponentBuildError as build:
            msg = "Error running graph"
            raise ValueError(msg) from build
    except ValueError as run:
        return run


def test_delegated_caller_gets_a_typed_model_policy_denial_without_the_model() -> None:
    from langflow.api.utils.execution_errors import (
        MODEL_POLICY_HINT,
        SAFE_MODEL_POLICY_MESSAGE,
        integration_http_error,
    )

    error = _policy_failure_as_a_run_raises_it()

    details = error_details_for_client(error, expose_details=False, stack_trace="Traceback: gpt-4.1-mini")
    typed = error_for_client(error, expose_details=False)

    assert (details.code, details.provider, details.hint) == ("policy-blocked", "openai", MODEL_POLICY_HINT)
    assert details.message == SAFE_MODEL_POLICY_MESSAGE
    assert details.stack_trace == ""
    assert "gpt-4.1-mini" not in repr(details)
    assert isinstance(typed, HTTPException)
    assert typed.status_code == 403
    assert typed.detail == details.as_client_body()
    assert integration_http_error(error, expose_details=False).detail["error_code"] == "policy-blocked"


def test_v2_sync_error_entry_carries_the_typed_model_policy_fields() -> None:
    from langflow.api.utils.execution_errors import MODEL_POLICY_HINT, SAFE_MODEL_POLICY_MESSAGE
    from lfx.workflow.converters import create_error_response

    client_error = error_for_client(_policy_failure_as_a_run_raises_it(), expose_details=False)

    entry = create_error_response(flow_id="f1", job_id=str(uuid4()), inputs={}, error=client_error).errors[0]

    assert entry.code == "policy-blocked"
    assert entry.error == SAFE_MODEL_POLICY_MESSAGE
    assert entry.details["provider"] == "openai"
    assert entry.details["hint"] == MODEL_POLICY_HINT
    assert entry.details["status_code"] == 403
    assert "gpt-4.1-mini" not in entry.model_dump_json()


def test_v2_sync_error_entry_for_an_untyped_failure_is_unchanged() -> None:
    from lfx.workflow.converters import create_error_response

    entry = create_error_response(
        flow_id="f1", job_id=str(uuid4()), inputs={}, error=RuntimeError(SAFE_WORKFLOW_ERROR_MESSAGE)
    ).errors[0]

    assert (entry.code, entry.error) == ("EXECUTION_ERROR", SAFE_WORKFLOW_ERROR_MESSAGE)
    assert entry.details == {"flow_id": "f1", "error_type": "RuntimeError"}


def test_owner_keeps_the_untyped_model_policy_message() -> None:
    from langflow.api.utils.execution_errors import integration_http_error

    error = _policy_failure_as_a_run_raises_it()

    assert integration_http_error(error, expose_details=True) is None
    assert error_for_client(error, expose_details=True) is error
    assert error_details_for_client(error, expose_details=True).code is None


def test_an_http_translation_still_hides_a_model_policy_cause() -> None:
    error = HTTPException(status_code=404, detail="Flow not found")
    error.__cause__ = _policy_failure_as_a_run_raises_it()

    sanitized = error_for_client(error, expose_details=False)

    assert isinstance(sanitized, HTTPException)
    assert (sanitized.status_code, sanitized.detail) == (404, SAFE_WORKFLOW_ERROR_MESSAGE)


async def test_delegated_run_stream_exposes_structured_model_policy_denial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langflow.api.v1 import endpoints
    from langflow.api.v1.schemas import SimplifiedAPIRequest

    async def fail_run(**_kwargs):
        raise _policy_failure_as_a_run_raises_it()

    monkeypatch.setattr(endpoints, "simple_run_flow", fail_run)
    monkeypatch.setattr(endpoints, "get_telemetry_service", lambda: None)

    response = await endpoints._run_flow_internal(
        flow=SimpleNamespace(id=uuid4(), user_id=uuid4()),
        input_request=SimplifiedAPIRequest(input_value="hello"),
        stream=True,
        api_key_user=SimpleNamespace(id=uuid4()),
        context=None,
        http_request=Request({"type": "http", "headers": []}),
    )
    assert response.status_code == 200
    [event] = [json.loads(chunk) async for chunk in response.body_iterator]
    if response.background is not None:
        await response.background()

    assert event["event"] == "error"
    assert "gpt-4.1-mini" not in json.dumps(event)
    data = event["data"]
    assert "This flow uses a model that is not enabled here." in data.pop("error")
    assert data == {
        "error_code": "policy-blocked",
        "message": "This flow uses a model that is not enabled here.",
        "hint": "Ask an administrator to enable the model.",
        "provider": "openai",
        "retryable": False,
    }
