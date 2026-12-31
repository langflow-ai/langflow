"""Exercise the AI API (aiapi.network) component against a local HTTP server, without a live key."""

import asyncio
import json
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from lfx_bundles.aiapi_network import aiapi_network
from lfx_bundles.aiapi_network.aiapi_network import (
    AIAPI_NETWORK_API_BASE,
    MODELS_LOAD_FAILED,
    AIAPINetworkComponent,
)

API_KEY = "aiapi-network-test-key"  # pragma: allowlist secret
MODELS = {
    "object": "list",
    "data": [
        {"id": "z-text", "type": "text", "context_length": 128000},
        {"id": "image-model", "type": "image"},
        {"id": "a-text", "type": "text"},
        {"id": "embedding-model", "type": "embeddings"},
    ],
}
COMPLETION = {
    "id": "test-completion",
    "object": "chat.completion",
    "created": 0,
    "model": "a-text",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "Hi"}, "finish_reason": "stop"}],
}


@pytest.fixture
def server(monkeypatch):
    """Serve the two endpoints the component calls and record each request."""

    class Handler(BaseHTTPRequestHandler):
        def _answer(self, payload):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            httpd.headers = self.headers
            httpd.requests.append((self.path, self.headers["Authorization"], json.loads(body) if body else None))
            content = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self.send_response(httpd.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            self._answer(httpd.models)

        def do_POST(self):
            self._answer(COMPLETION)

        def log_message(self, *_args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.status, httpd.models, httpd.requests = 200, MODELS, []
    Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(aiapi_network, "AIAPI_NETWORK_API_BASE", f"http://127.0.0.1:{httpd.server_port}/v1")
    yield httpd
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def component() -> AIAPINetworkComponent:
    instance = AIAPINetworkComponent()
    instance.set(api_key=API_KEY, model_name="a-text", temperature=0.7, max_tokens=None)
    return instance


@pytest.fixture
def build_config() -> dict:
    return {"model_name": {"value": "a-text", "options": ["a-text"], "tooltips": {}, "info": ""}}


def test_refresh_lists_only_text_models(component, build_config, server):
    build_config["model_name"]["info"] = MODELS_LOAD_FAILED

    result = component.update_build_config(build_config, "a-text", "model_name")

    assert server.requests == [("/v1/models", f"Bearer {API_KEY}", None)]
    assert result["model_name"] == {
        "value": "a-text",
        "options": ["a-text", "z-text"],
        "tooltips": {"z-text": "128,000 tokens"},
        "info": "",
    }


def test_text_context_length_has_no_tooltip(component, build_config, server):
    server.models = {"data": [{"id": "b-text", "type": "text", "context_length": "128000"}, *MODELS["data"]]}

    result = component.update_build_config(build_config, "a-text", "model_name")["model_name"]

    assert result["options"] == ["a-text", "b-text", "z-text"]
    assert result["tooltips"] == {"z-text": "128,000 tokens"}
    assert result["info"] == ""


def test_missing_key_skips_discovery(component, build_config, server):
    component.set(api_key="")
    original = deepcopy(build_config)

    assert component.update_build_config(build_config, "", "model_name") == original
    assert server.requests == []


@pytest.mark.parametrize(
    ("status", "models"),
    [
        (401, MODELS),
        (500, MODELS),
        (200, {"data": []}),
        (200, {}),
        (200, b"not json"),
        (200, []),
        (200, {"data": None}),
        (200, {"data": [None]}),
    ],
)
def test_failed_refresh_keeps_selection(component, build_config, server, status, models):
    server.status, server.models = status, models
    original = deepcopy(build_config["model_name"])

    result = component.update_build_config(build_config, "a-text", "model_name")["model_name"]

    assert MODELS_LOAD_FAILED in result.pop("info")
    original.pop("info")
    assert result == original


def test_key_field_has_its_own_label(component):
    # Global variables fill empty fields by label, so a shared "API Key" label would take another provider's key.
    template = component.to_frontend_node()["data"]["node"]["template"]

    assert template["api_key"]["display_name"] == "AI API (aiapi.network) API Key"


@pytest.mark.parametrize(
    ("field", "message"), [("api_key", "API key is required"), ("model_name", "Please select a model")]
)
def test_build_requires_key_and_model(component, field, message):
    component.set(**{field: ""})
    with pytest.raises(ValueError, match=message):
        component.build_model()


@pytest.mark.parametrize("temperature", [0, 0.7, 2])
def test_build_keeps_generation_settings(component, temperature):
    component.set(temperature=temperature, max_tokens=42)
    model = component.build_model()
    assert model.openai_api_base == AIAPI_NETWORK_API_BASE
    assert model.temperature == temperature
    assert model.max_tokens == 42


def test_model_sends_chat_request(component, server):
    assert component.build_model().invoke("Hello").content == "Hi"

    [(path, authorization, payload)] = server.requests
    assert path == "/v1/chat/completions"
    assert authorization == f"Bearer {API_KEY}"
    assert payload["model"] == "a-text"
    assert payload["messages"] == [{"role": "user", "content": "Hello"}]


@pytest.mark.parametrize("use_async", [False, True])
def test_openai_account_settings_are_not_sent(component, server, monkeypatch, use_async):
    monkeypatch.setenv("OPENAI_API_KEY", "other-key")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "Authorization: Bearer other-key\nX-Other-Service: other")
    monkeypatch.setenv("OPENAI_ORG_ID", "other-org")
    monkeypatch.setenv("OPENAI_ORGANIZATION", "other-org")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "other-project")

    model = component.build_model()
    result = asyncio.run(model.ainvoke("Hello")) if use_async else model.invoke("Hello")

    assert result.content == "Hi"
    assert server.headers.get_all("Authorization") == [f"Bearer {API_KEY}"]
    assert not {"openai-organization", "openai-project", "x-other-service"} & {h.lower() for h in server.headers}
