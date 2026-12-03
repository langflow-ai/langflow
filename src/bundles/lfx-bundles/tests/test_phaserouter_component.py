"""Exercise Phase Router discovery, refresh failures, and chat requests without a live key."""

import json
from copy import deepcopy

import httpx
import pytest
from lfx_bundles.phaserouter.phaserouter import (
    DEFAULT_MODEL,
    MODELS_LOAD_FAILED,
    PHASE_ROUTER_API_BASE,
    PhaseRouterComponent,
)

API_KEY = "phase-test-key"  # pragma: allowlist secret
MODEL_ID = "gpt-oss-120b"


def chat(model_id, name=None, context=None):
    meta = {"kind": "chat"}
    if name is not None:
        meta["display_name"] = name
    if context is not None:
        meta["context_window"] = context
    return {"id": model_id, "object": "model", "phase": meta}


@pytest.fixture
def component() -> PhaseRouterComponent:
    instance = PhaseRouterComponent()
    instance.set(api_key=API_KEY, model_name=MODEL_ID, temperature=0.7, max_tokens=None)
    return instance


@pytest.fixture
def build_config() -> dict:
    return {
        "model_name": {
            "value": MODEL_ID,
            "options": [MODEL_ID],
            "tooltips": {MODEL_ID: "Existing context"},
        }
    }


def test_default_model_is_auto():
    component = PhaseRouterComponent()
    model_input = next(i for i in component.inputs if i.name == "model_name")
    assert model_input.value == DEFAULT_MODEL
    assert model_input.options == [DEFAULT_MODEL]


def test_discovery_is_public_and_keeps_chat_models(component, monkeypatch):
    def respond(request):
        assert request.url == f"{PHASE_ROUTER_API_BASE}/models"
        assert "Authorization" not in request.headers
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [
                    chat("qwen3-235b", "Qwen3 235B", 131072),
                    chat(MODEL_ID, "GPT-OSS 120B", 131072),
                    chat(DEFAULT_MODEL, "Auto (balanced, default)", 262144),
                    {"id": "flux-schnell", "phase": {"kind": "image"}},
                    {"id": "bge-m3", "phase": {"kind": "embeddings"}},
                    {"id": "no-meta"},
                    {"phase": {"kind": "chat"}},
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.phaserouter.phaserouter.httpx.get", client.get)
        assert component.fetch_models() == [
            {"id": DEFAULT_MODEL, "name": "Auto (balanced, default)", "context": 262144},
            {"id": MODEL_ID, "name": "GPT-OSS 120B", "context": 131072},
            {"id": "qwen3-235b", "name": "Qwen3 235B", "context": 131072},
        ]


def test_discovery_skips_malformed_entries(component, monkeypatch):
    payload = {
        "data": [
            "not-a-model",
            {"id": 42, "phase": {"kind": "chat"}},
            {"id": "bad-meta", "phase": "chat"},
            {"id": "z-model", "phase": {"kind": "chat", "display_name": None, "context_window": "131072"}},
            chat(MODEL_ID, "GPT-OSS 120B", 131072),
        ]
    }
    with httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=payload))) as client:
        monkeypatch.setattr("lfx_bundles.phaserouter.phaserouter.httpx.get", client.get)
        assert component.fetch_models() == [
            {"id": MODEL_ID, "name": "GPT-OSS 120B", "context": 131072},
            {"id": "z-model", "name": "z-model", "context": 0},
        ]


MALFORMED = {
    "data-null": {"data": None},
    "top-level-list": [{"id": MODEL_ID}],
    "data-object": {"data": {"id": MODEL_ID}},
}


@pytest.mark.parametrize("failure", [401, 500, "timeout", "empty", "not-json", *MALFORMED])
def test_failed_refresh_preserves_selection(component, build_config, monkeypatch, failure):
    def respond(request):
        if failure == "timeout":
            message = "Timed out"
            raise httpx.ReadTimeout(message, request=request)
        if failure == "not-json":
            return httpx.Response(200, content=b"<html>not json</html>")
        if failure in MALFORMED:
            return httpx.Response(200, json=MALFORMED[failure])
        return httpx.Response(200 if failure == "empty" else failure, json={"data": []})

    original = deepcopy(build_config["model_name"])
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.phaserouter.phaserouter.httpx.get", client.get)
        result = component.update_build_config(build_config, MODEL_ID, "model_name")

    for field in ("value", "options", "tooltips"):
        assert result["model_name"][field] == original[field]
    assert MODELS_LOAD_FAILED in result["model_name"]["info"]
    assert component.build_model().model_name == MODEL_ID


def test_refresh_recovers_and_clears_error(component, build_config, monkeypatch):
    build_config["model_name"]["info"] = MODELS_LOAD_FAILED
    payload = {"data": [chat(MODEL_ID, "GPT-OSS 120B", 131072)]}
    with httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=payload))) as client:
        monkeypatch.setattr("lfx_bundles.phaserouter.phaserouter.httpx.get", client.get)
        result = component.update_build_config(build_config, MODEL_ID, "model_name")

    assert result["model_name"] == {
        "value": MODEL_ID,
        "options": [MODEL_ID],
        "tooltips": {MODEL_ID: "GPT-OSS 120B (131,072 tokens)"},
        "info": "",
    }


def test_build_requires_key(component):
    component.set(api_key="")
    with pytest.raises(ValueError, match="API key is required"):
        component.build_model()


@pytest.mark.parametrize("model_name", ["", "Loading...", MODELS_LOAD_FAILED])
def test_build_requires_valid_selection(component, model_name):
    component.set(model_name=model_name)
    with pytest.raises(ValueError, match="Please select a model"):
        component.build_model()


@pytest.mark.parametrize("temperature", [0, 0.7, 2])
def test_build_preserves_generation_settings(component, temperature):
    component.set(temperature=temperature, max_tokens=42)
    model = component.build_model()
    assert model.model_name == MODEL_ID
    assert model.openai_api_base == PHASE_ROUTER_API_BASE
    assert model.openai_api_key.get_secret_value() == API_KEY
    assert model.temperature == temperature
    assert model.max_tokens == 42


def test_model_sends_chat_request(component, monkeypatch):
    component.set(model_name=DEFAULT_MODEL)

    def send(_client, request, **_kwargs):
        assert request.url == f"{PHASE_ROUTER_API_BASE}/chat/completions"
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        payload = json.loads(request.content)
        assert payload["model"] == DEFAULT_MODEL
        assert payload["messages"] == [{"role": "user", "content": "Hello"}]
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "test-completion",
                "object": "chat.completion",
                "created": 0,
                "model": MODEL_ID,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "Hi"}, "finish_reason": "stop"}],
            },
        )

    monkeypatch.setattr(httpx.Client, "send", send)
    assert component.build_model().invoke("Hello").content == "Hi"
