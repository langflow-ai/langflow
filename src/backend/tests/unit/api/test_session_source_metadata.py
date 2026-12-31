"""Regression tests for server-selected session source metadata."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest


@pytest.mark.parametrize(
    ("protocol", "api_key", "editor", "expected"),
    [
        ("v2", True, False, "api"),
        ("v2.background", True, True, "api"),
        ("v2", False, False, "api"),
        ("v2", False, True, "playground"),
        ("v2.background", False, True, "playground"),
        ("v2.public", True, False, "playground"),
    ],
)
def test_v2_session_source_comes_from_server_execution_context(protocol, api_key, editor, expected):
    """Request metadata cannot change the source selected by the server path."""
    from langflow.api.v2.workflow_execution import _playground_request, _session_source_for_protocol

    token = _playground_request.set(editor)
    try:
        with patch("langflow.api.v2.workflow_execution.current_auth_is_api_key", return_value=api_key):
            assert _session_source_for_protocol(protocol) == expected
    finally:
        _playground_request.reset(token)


def test_monitor_message_edits_cannot_change_server_session_source():
    from langflow.api.v1.monitor import _preserve_server_session_source

    db_message = SimpleNamespace(session_metadata={"source": "api", "tenant": "one"})
    message_dict = {"session_metadata": {"source": "playground", "tenant": "two"}}

    _preserve_server_session_source(db_message, message_dict)

    assert message_dict["session_metadata"] == {"source": "api", "tenant": "two"}


def test_monitor_message_edits_cannot_introduce_unclassified_source():
    from langflow.api.v1.monitor import _preserve_server_session_source

    db_message = SimpleNamespace(session_metadata={"tenant": "one"})
    message_dict = {"session_metadata": {"source": "api", "tenant": "two"}}

    _preserve_server_session_source(db_message, message_dict)

    assert message_dict["session_metadata"] == {"tenant": "two"}


@pytest.mark.parametrize("api_key", [False, True])
async def test_v1_http_build_is_api_independent_of_credentials(monkeypatch, api_key):
    from uuid import uuid4

    from langflow.api.v1 import chat

    dispatch = AsyncMock(return_value={"job_id": "job"})
    monkeypatch.setattr(chat, "_build_flow_impl", dispatch)
    monkeypatch.setattr(chat, "current_auth_is_api_key", lambda: api_key)
    await chat.build_flow(
        flow_id=uuid4(),
        background_tasks=SimpleNamespace(),
        current_user=SimpleNamespace(),
        queue_service=SimpleNamespace(),
    )
    assert dispatch.await_args.kwargs["session_source"] == "api"


@pytest.mark.parametrize(
    ("request_data", "expected"),
    [
        ({}, None),
        ({"session_source": None}, None),
        ({"session_source": "playground"}, "playground"),
        ({"session_source": "api"}, "api"),
        ({"execution_family": "trigger_push"}, "api"),
    ],
)
def test_background_session_source_preserves_unknown_provenance(request_data, expected):
    from langflow.api.v2.workflow import _persisted_session_source
    from langflow.api.v2.workflow_execution import _resolve_stream_session_source

    source = _persisted_session_source(request_data)
    assert source == expected
    assert _resolve_stream_session_source("v2.background", source) == expected


def test_stream_source_defaults_to_request_context():
    from langflow.api.v2.workflow_execution import _SESSION_SOURCE_FROM_REQUEST, _resolve_stream_session_source

    with patch("langflow.api.v2.workflow_execution.current_auth_is_api_key", return_value=True):
        assert _resolve_stream_session_source("v2", _SESSION_SOURCE_FROM_REQUEST) == "api"
