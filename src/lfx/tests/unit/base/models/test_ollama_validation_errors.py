"""Credential checks should explain transport and response failures without leaking URLs."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
import requests
from lfx.base.models.unified_models import credentials, model_catalog
from lfx.services import model_provider_policy
from lfx.utils.ssrf_protection import SSRFProtectionError


@pytest.fixture(autouse=True)
def isolate_catalog_and_policy(monkeypatch):
    monkeypatch.setattr(model_catalog, "get_unified_models_detailed", lambda **_: [])
    monkeypatch.setattr(
        model_provider_policy,
        "resolve_model_provider_policy",
        lambda **_: SimpleNamespace(allows_model=lambda *_args, **_kwargs: True),
    )


@contextmanager
def serve_response(status, body):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_real_local_server_with_valid_model_list():
    with serve_response(200, b'{"models": []}') as url:
        credentials.validate_model_provider_key("Ollama", {"OLLAMA_BASE_URL": url})


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (503, b"service unavailable", "Ollama server returned HTTP 503"),
        (200, b"not JSON", "Ollama server returned invalid JSON"),
        (200, b"{}", "Ollama server response does not contain a models list"),
        (200, b'{"models": null}', "Ollama server response does not contain a models list"),
    ],
)
def test_server_failures_are_not_reported_as_invalid_urls(status, body, message):
    with serve_response(status, body) as url, pytest.raises(ValueError, match=message):
        credentials.validate_model_provider_key("Ollama", {"OLLAMA_BASE_URL": url})


@pytest.mark.parametrize("exception", [requests.ConnectionError, requests.Timeout])
def test_network_errors_are_useful_and_do_not_expose_url(monkeypatch, exception):
    def fail(*_args, **_kwargs):
        msg = "secret-token in http://example.test"
        raise exception(msg)

    monkeypatch.setattr(credentials, "validate_connector_url_for_ssrf", lambda _url: None)
    monkeypatch.setattr(requests, "get", fail)
    with pytest.raises(ValueError, match="Could not reach the Ollama server") as exc:
        credentials.validate_model_provider_key("Ollama", {"OLLAMA_BASE_URL": "http://example.test"})
    assert "secret-token" not in str(exc.value)
    assert "example.test" not in str(exc.value)


@pytest.mark.parametrize("url", ["ollama.local", "ftp://example.test", "http://[invalid"])
def test_malformed_url_is_not_reported_as_a_network_failure(monkeypatch, url):
    # Operators may disable connector validation; requests must still classify malformed URLs correctly.
    monkeypatch.setattr(credentials, "validate_connector_url_for_ssrf", lambda _url: None)
    with pytest.raises(ValueError, match="Invalid Ollama base URL"):
        credentials.validate_model_provider_key("Ollama", {"OLLAMA_BASE_URL": url})


def test_ssrf_rejection_is_not_hidden_or_bypassed(monkeypatch):
    def reject(_url):
        msg = "blocked by connector policy"
        raise SSRFProtectionError(msg)

    monkeypatch.setattr(credentials, "validate_connector_url_for_ssrf", reject)
    with pytest.raises(SSRFProtectionError, match="blocked by connector policy"):
        credentials.validate_model_provider_key("Ollama", {"OLLAMA_BASE_URL": "http://example.test"})
