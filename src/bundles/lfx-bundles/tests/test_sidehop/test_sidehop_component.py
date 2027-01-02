"""Unit tests for the Sidehop component with mocked HTTP calls."""

from __future__ import annotations

import json
from importlib import import_module
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from langchain_openai import ChatOpenAI
from lfx_bundles.sidehop.sidehop import SIDEHOP_API_BASE, SidehopComponent
from pydantic import SecretStr

# Placeholder credential for the mocked API (not a real key).
API_KEY = "test-sidehop-api-key-placeholder"  # pragma: allowlist secret
MODEL = "gpt-oss-20b"
CATALOG = {
    "object": "list",
    "data": [
        {"id": "qwen3.5-9b", "context_length": 262144, "endpoint": "/v1/chat/completions"},
        {"id": MODEL, "context_length": 131072, "endpoint": "/v1/chat/completions"},
        {"id": "venice-uncensored-1.2", "endpoint": "/v1/chat/completions"},
        {"id": "jev-1.14", "context_length": 65536, "endpoint": "/v1/decisions"},
    ],
}


def _make(**values: Any) -> SidehopComponent:
    component = SidehopComponent()
    component.set(**{"api_key": API_KEY, "model_name": MODEL, **values})
    return component


def _response(status_code: int = 200, **kwargs: Any) -> httpx.Response:
    return httpx.Response(status_code, request=httpx.Request("GET", f"{SIDEHOP_API_BASE}/models"), **kwargs)


def _build_config(component: SidehopComponent) -> dict:
    return {"model_name": component.to_frontend_node()["data"]["node"]["template"]["model_name"]}


def test_component_is_exported_by_the_bundle():
    bundle = import_module("lfx_bundles.sidehop")

    assert bundle.SidehopComponent is SidehopComponent
    assert dir(bundle) == ["SidehopComponent"]
    with pytest.raises(AttributeError, match="has no attribute 'Missing'"):
        _ = bundle.Missing


def test_refresh_lists_chat_models_without_a_key():
    component = SidehopComponent()
    with patch("httpx.get", return_value=_response(json=CATALOG)) as get:
        config = component.update_build_config(_build_config(component), "", "model_name")

    get.assert_called_once_with(f"{SIDEHOP_API_BASE}/models", timeout=10.0)
    assert config["model_name"]["options"] == [MODEL, "qwen3.5-9b", "venice-uncensored-1.2"]
    assert config["model_name"]["tooltips"] == {
        MODEL: "131,072 tokens of context",
        "qwen3.5-9b": "262,144 tokens of context",
    }


@pytest.mark.parametrize(
    "result",
    [
        httpx.ConnectError("no route"),
        _response(503, text="unavailable"),
        _response(text="not json"),
        _response(json={"error": "unexpected"}),
        _response(json=["unexpected"]),
    ],
    ids=["network", "status", "not-json", "no-data", "wrong-shape"],
)
def test_failed_refresh_keeps_the_selected_model(result: httpx.Response | Exception):
    component = _make()
    config = _build_config(component)
    config["model_name"].update(options=[MODEL], value=MODEL)

    kwargs = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
    with patch("httpx.get", **kwargs):
        updated = component.update_build_config(config, MODEL, "model_name")

    assert updated["model_name"]["options"] == [MODEL]
    assert updated["model_name"]["value"] == MODEL


def test_build_model_configures_the_openai_client():
    model = _make(temperature=0.2, stream=True).build_model()

    assert isinstance(model, ChatOpenAI)
    assert model.model_name == MODEL
    assert model.openai_api_base == SIDEHOP_API_BASE
    assert isinstance(model.openai_api_key, SecretStr)
    assert model.openai_api_key.get_secret_value() == API_KEY
    assert model.temperature == 0.2
    assert model.streaming is True


@pytest.mark.parametrize(
    ("values", "message"),
    [({"api_key": ""}, "API key is required"), ({"model_name": ""}, "Select a Sidehop model")],
)
def test_build_model_requires_a_key_and_a_model(values: dict, message: str):
    with pytest.raises(ValueError, match=message):
        _make(**values).build_model()


@pytest.mark.parametrize(("max_tokens", "limit"), [(16, {"max_tokens": 16}), (0, {})])
def test_chat_request_reaches_sidehop(max_tokens: int, limit: dict):
    requests: list[httpx.Request] = []

    def send(_client: httpx.Client, request: httpx.Request, **_kwargs: Any) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "created": 0,
                "model": MODEL,
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "pong"}}],
            },
        )

    model = _make(max_tokens=max_tokens).build_model()
    with patch("httpx.Client.send", send):
        reply = model.invoke("ping")

    assert reply.content == "pong"
    [request] = requests
    assert str(request.url) == f"{SIDEHOP_API_BASE}/chat/completions"
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    body = json.loads(request.content)
    assert body["model"] == MODEL
    assert {key: value for key, value in body.items() if key.startswith("max_")} == limit
