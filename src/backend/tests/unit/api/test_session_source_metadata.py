"""Regression tests for server-selected session source metadata."""

from types import SimpleNamespace
from unittest.mock import patch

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
