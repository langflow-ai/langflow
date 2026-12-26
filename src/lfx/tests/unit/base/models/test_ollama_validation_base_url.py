"""Ollama credential validation must accept the base URLs the Ollama components accept.

Regression for #16769 (``Invalid Ollama base URL`` for valid URLs): ``ChatOllamaComponent``,
``OllamaEmbeddingsComponent``, ``is_valid_ollama_url`` and ``get_ollama_models`` all strip a
trailing ``/v1`` (the OpenAI-compatible base URL) before calling the native Ollama API at
``/api/tags``, while ``validate_model_provider_key`` requested ``{base_url}/v1/api/tags`` and
answered ``Invalid Ollama base URL`` for the same value.
"""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from lfx.base.models.unified_models import credentials
from lfx.base.models.unified_models.credentials import validate_model_provider_key


@contextmanager
def _ollama_tags_server(payload: dict):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/tags":
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.parametrize("suffix", ["/v1", "/v1/"])
def test_validate_ollama_base_url_accepts_v1_suffix(suffix):
    """A /v1-suffixed base URL is valid: the Ollama components strip the suffix."""
    with _ollama_tags_server({"models": [{"name": "llama3:latest"}]}) as base_url:
        validate_model_provider_key("Ollama", {"OLLAMA_BASE_URL": f"{base_url}{suffix}"})


def test_validate_ollama_base_url_strips_v1_before_requesting_tags(monkeypatch):
    requested = {}

    def fake_get(url, **_kwargs):
        requested["url"] = url
        return httpx.Response(200, json={"models": [{"name": "llama3:latest"}]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(credentials, "ssrf_safe_httpx_get", fake_get)

    validate_model_provider_key("Ollama", {"OLLAMA_BASE_URL": "http://ollama.example:11434/v1"})

    assert requested["url"] == "http://ollama.example:11434/api/tags"


def test_validate_ollama_base_url_without_suffix_is_requested_as_is(monkeypatch):
    requested = {}

    def fake_get(url, **_kwargs):
        requested["url"] = url
        return httpx.Response(200, json={"models": []}, request=httpx.Request("GET", url))

    monkeypatch.setattr(credentials, "ssrf_safe_httpx_get", fake_get)

    validate_model_provider_key("Ollama", {"OLLAMA_BASE_URL": "http://ollama.example:11434/"})

    assert requested["url"] == "http://ollama.example:11434/api/tags"
