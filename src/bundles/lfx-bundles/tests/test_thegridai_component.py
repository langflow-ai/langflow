"""Exercise The Grid AI discovery, refresh failures, and chat requests without a live key."""

import json
from copy import deepcopy

import httpx
import pytest
from lfx_bundles.thegridai.thegridai import MODEL_INFO, MODELS_LOAD_FAILED, THEGRIDAI_API_BASE, TheGridAIComponent

API_KEY = "thegridai-test-key"  # pragma: allowlist secret


@pytest.fixture
def component() -> TheGridAIComponent:
    instance = TheGridAIComponent()
    instance.set(api_key=API_KEY, model_name="text-prime", temperature=0.7, max_tokens=None)
    return instance


@pytest.fixture
def build_config() -> dict:
    return {
        "model_name": {
            "value": "text-prime",
            "options": ["text-prime"],
            "tooltips": {"text-prime": "Existing context"},
            "info": MODEL_INFO,
        }
    }


def test_api_key_defaults_to_global_variable():
    api_key = next(i for i in TheGridAIComponent.inputs if i.name == "api_key")
    assert api_key.value == "THEGRID_API_KEY"
    assert api_key.load_from_db is True


def test_discovery_is_public_and_sorted(component, monkeypatch):
    def respond(request):
        assert request.url == f"{THEGRIDAI_API_BASE}/models"
        assert "Authorization" not in request.headers
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "text-prime", "name": "The Grid: Text Prime", "context_length": 196608},
                    {"id": "agent-max", "name": "The Grid: Agent Max", "context_length": 1000000},
                    {"id": "code-standard"},
                    {"name": "No id"},
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.thegridai.thegridai.httpx.get", client.get)
        assert component.fetch_models() == [
            {"id": "agent-max", "name": "The Grid: Agent Max", "context": 1000000},
            {"id": "code-standard", "name": "code-standard", "context": 0},
            {"id": "text-prime", "name": "The Grid: Text Prime", "context": 196608},
        ]


@pytest.mark.parametrize("failure", [404, 500, "timeout", "empty"])
def test_failed_refresh_preserves_selection(component, build_config, monkeypatch, failure):
    def respond(request):
        if failure == "timeout":
            message = "Timed out"
            raise httpx.ReadTimeout(message, request=request)
        return httpx.Response(200 if failure == "empty" else failure, json={"data": []})

    original = deepcopy(build_config["model_name"])
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.thegridai.thegridai.httpx.get", client.get)
        result = component.update_build_config(build_config, "text-prime", "model_name")

    for field in ("value", "options", "tooltips"):
        assert result["model_name"][field] == original[field]
    assert MODELS_LOAD_FAILED in result["model_name"]["info"]
    assert component.build_model().model_name == "text-prime"


def test_refresh_recovers_and_restores_info(component, build_config, monkeypatch):
    build_config["model_name"]["info"] = MODELS_LOAD_FAILED
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={"data": [{"id": "text-prime", "name": "The Grid: Text Prime", "context_length": 196608}]},
            )
        )
    ) as client:
        monkeypatch.setattr("lfx_bundles.thegridai.thegridai.httpx.get", client.get)
        result = component.update_build_config(build_config, "text-prime", "model_name")

    assert result["model_name"] == {
        "value": "text-prime",
        "options": ["text-prime"],
        "tooltips": {"text-prime": "The Grid: Text Prime (196,608 tokens)"},
        "info": MODEL_INFO,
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
    assert model.model_name == "text-prime"
    assert model.openai_api_base == THEGRIDAI_API_BASE
    assert model.openai_api_key.get_secret_value() == API_KEY
    assert model.temperature == temperature
    assert model.max_tokens == 42


def test_model_sends_chat_request(component, monkeypatch):
    def send(_client, request, **_kwargs):
        assert request.url == f"{THEGRIDAI_API_BASE}/chat/completions"
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        payload = json.loads(request.content)
        assert payload["model"] == "text-prime"
        assert payload["messages"] == [{"role": "user", "content": "Hello"}]
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "test-completion",
                "object": "chat.completion",
                "created": 0,
                "model": "text-prime",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "Hi"}, "finish_reason": "stop"}],
            },
        )

    monkeypatch.setattr(httpx.Client, "send", send)
    assert component.build_model().invoke("Hello").content == "Hi"
