"""Exercise Morse discovery, refresh failures, and chat requests without a live key."""

import json
from copy import deepcopy

import httpx
import pytest
from lfx_bundles.morse.morse import MODELS_LOAD_FAILED, MORSE_API_BASE, MorseComponent

API_KEY = "morse-test-key"  # pragma: allowlist secret
MODEL_ID = "deepseek/deepseek-v4.1-flash"


@pytest.fixture
def component() -> MorseComponent:
    instance = MorseComponent()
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


def test_discovery_is_public_and_reads_catalog_fields(component, monkeypatch):
    def respond(request):
        assert request.url == f"{MORSE_API_BASE}/models"
        assert "Authorization" not in request.headers
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [
                    {
                        "id": "z-ai/glm-5.3",
                        "type": "chat",
                        "label": "GLM 5.3",
                        "tiers": [{"tier": "private", "context_tokens": 1048576}],
                    },
                    {
                        "id": MODEL_ID,
                        "type": "chat",
                        "label": "DeepSeek V4.1 Flash",
                        "tiers": [{"tier": "private", "context_tokens": 1048576}],
                    },
                    {"id": "image-model", "type": "image"},
                    {"id": "bare-model"},
                    {"type": "chat"},
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.morse.morse.httpx.get", client.get)
        assert component.fetch_models() == [
            {"id": "bare-model", "name": "bare-model", "context": 0},
            {"id": MODEL_ID, "name": "DeepSeek V4.1 Flash", "context": 1048576},
            {"id": "z-ai/glm-5.3", "name": "GLM 5.3", "context": 1048576},
        ]


def test_discovery_skips_malformed_entries(component, monkeypatch):
    payload = {
        "data": [
            "not-a-model",
            {"id": 42, "type": "chat"},
            {"id": "z-ai/glm-5.3", "type": "chat", "label": None, "tiers": {"context_tokens": 1}},
            {
                "id": MODEL_ID,
                "type": "chat",
                "label": "DeepSeek V4.1 Flash",
                "tiers": ["bad", {"context_tokens": "1048576"}, {"context_tokens": 1048576}],
            },
        ]
    }
    with httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=payload))) as client:
        monkeypatch.setattr("lfx_bundles.morse.morse.httpx.get", client.get)
        assert component.fetch_models() == [
            {"id": MODEL_ID, "name": "DeepSeek V4.1 Flash", "context": 1048576},
            {"id": "z-ai/glm-5.3", "name": "z-ai/glm-5.3", "context": 0},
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
        monkeypatch.setattr("lfx_bundles.morse.morse.httpx.get", client.get)
        result = component.update_build_config(build_config, MODEL_ID, "model_name")

    for field in ("value", "options", "tooltips"):
        assert result["model_name"][field] == original[field]
    assert MODELS_LOAD_FAILED in result["model_name"]["info"]
    assert component.build_model().model_name == MODEL_ID


def test_refresh_recovers_and_clears_error(component, build_config, monkeypatch):
    build_config["model_name"]["info"] = MODELS_LOAD_FAILED
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": MODEL_ID,
                            "type": "chat",
                            "label": "DeepSeek V4.1 Flash",
                            "tiers": [{"tier": "private", "context_tokens": 1048576}],
                        }
                    ]
                },
            )
        )
    ) as client:
        monkeypatch.setattr("lfx_bundles.morse.morse.httpx.get", client.get)
        result = component.update_build_config(build_config, MODEL_ID, "model_name")

    assert result["model_name"] == {
        "value": MODEL_ID,
        "options": [MODEL_ID],
        "tooltips": {MODEL_ID: "DeepSeek V4.1 Flash (1,048,576 tokens)"},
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
    assert model.openai_api_base == MORSE_API_BASE
    assert model.openai_api_key.get_secret_value() == API_KEY
    assert model.temperature == temperature
    assert model.max_tokens == 42


def test_model_sends_chat_request(component, monkeypatch):
    def send(_client, request, **_kwargs):
        assert request.url == f"{MORSE_API_BASE}/chat/completions"
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        payload = json.loads(request.content)
        assert payload["model"] == MODEL_ID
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
