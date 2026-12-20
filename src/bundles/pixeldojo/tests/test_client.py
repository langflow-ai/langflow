from functools import partial
from http.client import HTTPMessage, IncompleteRead
from io import BytesIO
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError

import pytest
from lfx_pixeldojo.client import PixelDojo, PixelDojoError


@pytest.mark.parametrize("key", ["", "   "])
def test_blank_key(key):
    with pytest.raises(PixelDojoError, match="Supply a PixelDojo key"):
        PixelDojo(key)


@pytest.mark.parametrize("job_id", ["", ".", ".."])
def test_invalid_job_id_rejected_before_read(job_id):
    client = PixelDojo("fixture")
    with patch.object(client.http, "open") as send:
        with pytest.raises(ValueError, match="Invalid job ID"):
            client.status(job_id)
        send.assert_not_called()


def test_status_retries_only_transient_failures():
    client = PixelDojo("fixture")
    responses = [OSError(), IncompleteRead(b"{"), BytesIO(b'{"status":"completed"}')]
    with (
        patch.object(client.http, "open", side_effect=responses) as send,
        patch("lfx_pixeldojo.client.time.sleep") as wait,
    ):
        assert client.status("job_test") == {"status": "completed"}
        assert send.call_count == 3
        assert wait.call_args_list == [call(1), call(3)]


def test_status_stops_after_two_retries():
    client = PixelDojo("fixture")
    with patch.object(client.http, "open", side_effect=OSError), patch("lfx_pixeldojo.client.time.sleep") as wait:
        with pytest.raises(PixelDojoError, match="connection error"):
            client.status("job_test")
        assert wait.call_args_list == [call(1), call(3)]


@pytest.mark.parametrize("exc", [OSError(), IncompleteRead(b"{")])
def test_paid_submission_never_retries(exc):
    client = PixelDojo("fixture")
    with patch.object(client.http, "open", side_effect=exc) as send:
        with pytest.raises(PixelDojoError, match="connection error"):
            client.submit("p-image", prompt="boat")
        send.assert_called_once()


@pytest.mark.parametrize("status", [401, 502])
@pytest.mark.parametrize("action", ["submit", "status"])
def test_http_errors_show_status_without_exposing_body(status, action):
    client = PixelDojo("fixture")
    body = BytesIO(b'{"error":"private details"}')
    failure = HTTPError(client.origin, status, "failure", HTTPMessage(), body)
    operation = (
        partial(client.submit, "p-image", prompt="boat") if action == "submit" else partial(client.status, "job_test")
    )
    with patch.object(client.http, "open", side_effect=failure) as send:
        with pytest.raises(PixelDojoError, match=f"HTTP {status}") as caught:
            operation()
        send.assert_called_once()
    assert "private details" not in str(caught.value)
    assert body.closed


def test_redirects_refused_by_configured_opener():
    client = PixelDojo("fixture")
    headers = HTTPMessage()
    headers["Location"] = "https://example.org/other"
    redirect = Mock(code=302, msg="Found")
    redirect.info.return_value = headers
    with patch("urllib.request.HTTPSHandler.https_open", return_value=redirect) as send:
        with pytest.raises(PixelDojoError, match="HTTP 302"):
            client.status("job_test")
        send.assert_called_once()


def test_submission_keys_are_unique_unless_explicitly_supplied():
    client = PixelDojo("  fixture ")
    with patch.object(client, "_read") as read:
        client.submit("p-image", prompt="boat")
        client.submit("p-image", prompt="boat")
        client.submit("p-image", prompt="boat", idempotency_key="resume-123")
    requests = [entry.args[0] for entry in read.call_args_list]
    first, second, supplied = [req.get_header("Idempotency-key") for req in requests]
    assert first
    assert second
    assert first != second
    assert supplied == "resume-123"
    assert all(req.get_header("Authorization") == "Bearer fixture" for req in requests)
