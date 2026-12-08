from __future__ import annotations

import json

import httpx
import pytest
from lfx.base.models import acedatacloud as provider
from lfx.base.models import model_utils, unified_models


def row(name: str, protocol: str = "chat_completions") -> dict:
    return {
        "id": name,
        "type": "chat",
        "endpoints": [
            {
                "protocol": protocol,
                "base_url": "https://api.acedata.cloud" if protocol == "messages" else provider.API_BASE,
                "path": {
                    "messages": "/v1/messages",
                    "responses": "/v1/responses",
                    "chat_completions": "/v1/chat/completions",
                }[protocol],
                "auth": "bearer",
            }
        ],
    }


@pytest.fixture(autouse=True)
def catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [row("chat-model"), row("messages-model", "messages"), row("responses-model", "responses")]
    monkeypatch.setitem(provider._catalog_state, "rows", {item["id"]: item for item in rows})
    monkeypatch.setitem(provider._catalog_state, "expires", float("inf"))


def test_factory_uses_each_published_protocol_and_preserves_settings() -> None:
    chat_class = pytest.importorskip("langchain_openai").ChatOpenAI
    from lfx.base.models.acedatacloud_messages import AceMessages

    chat = provider.ChatAceDataCloud(model="chat-model", api_key="test-only", max_tokens=41)
    assert isinstance(chat, chat_class)
    assert chat.max_tokens == 41
    assert chat.profile == {}
    responses = provider.ChatAceDataCloud(model="responses-model", api_key="test-only")
    assert isinstance(responses, chat_class)
    assert responses.use_responses_api is True
    messages = provider.ChatAceDataCloud(model="messages-model", api_key="test-only", max_completion_tokens=42)
    assert isinstance(messages, AceMessages)
    assert messages.max_tokens == 42
    assert messages.profile == {}
    with pytest.raises(ValueError, match="does not publish a Responses"):
        provider.ChatAceDataCloud(model="messages-model", api_key="test-only", use_responses_api=True)


def test_factory_enforces_ace_endpoint_and_explicit_key(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("langchain_openai")
    monkeypatch.setenv("OPENAI_API_KEY", "other-provider")
    with pytest.raises(ValueError, match="API key"):
        provider.ChatAceDataCloud(model="chat-model")
    with pytest.raises(ValueError, match="base URL"):
        provider.ChatAceDataCloud(model="chat-model", api_key="test-only", base_url="https://custom.example")


def test_native_messages_uses_bearer_and_existing_tool_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("langchain_openai")
    anthropic = pytest.importorskip("anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ambient-must-not-be-sent")
    seen = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": "messages-model",
                "content": [{"type": "tool_use", "id": "call_test", "name": "lookup", "input": {"q": "hello"}}],
                "stop_reason": "tool_use",
                "stop_sequence": None,
                "usage": {"input_tokens": 8, "output_tokens": 4},
            },
        )

    model = provider.ChatAceDataCloud(model="messages-model", api_key="ace-test-key", max_tokens=32)
    model.__dict__["_client"] = anthropic.Anthropic(
        **model._client_params, http_client=httpx.Client(transport=httpx.MockTransport(handle))
    )
    result = model.bind_tools(
        [
            {
                "name": "lookup",
                "description": "Look up a value",
                "input_schema": {"type": "object", "properties": {"q": {"type": "string"}}},
            }
        ]
    ).invoke("hello")
    assert result.tool_calls[0]["name"] == "lookup"
    assert result.usage_metadata["input_tokens"] == 8
    request = seen[0]
    assert str(request.url) == "https://api.acedata.cloud/v1/messages"
    assert request.headers["Authorization"] == "Bearer ace-test-key"
    assert "x-api-key" not in request.headers
    body = json.loads(request.content)
    assert body["model"] == "messages-model"
    assert body["max_tokens"] == 32
    assert body["tools"][0]["name"] == "lookup"


def test_default_provider_appears_without_an_sdk() -> None:
    from lfx.base.models.provider_registry import get_provider_descriptor
    from lfx.services.settings.constants import VARIABLES_TO_GET_FROM_ENVIRONMENT

    descriptor = get_provider_descriptor("acedatacloud")
    assert descriptor is not None
    assert descriptor.name == "Ace Data Cloud"
    assert provider.PROVIDER in unified_models.get_model_providers()
    assert "ACEDATACLOUD_API_KEY" in VARIABLES_TO_GET_FROM_ENVIRONMENT
    assert any(
        item["provider"] == provider.PROVIDER for group in unified_models.get_models_detailed() for item in group
    )


def test_selector_constructs_configured_chat_model(monkeypatch: pytest.MonkeyPatch) -> None:
    chat_class = pytest.importorskip("langchain_openai").ChatOpenAI
    monkeypatch.setattr(unified_models, "get_api_key_for_provider", lambda *_args, **_kwargs: "test-only")
    model = unified_models.get_llm([{"name": "responses-model", "provider": provider.PROVIDER}], user_id=None)
    assert isinstance(model, chat_class)
    assert model.use_responses_api
    assert str(model.openai_api_base).rstrip("/") == provider.API_BASE


def test_live_model_intersection_and_key_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    from lfx.base.models.unified_models.credentials import validate_model_provider_key

    monkeypatch.setattr(model_utils, "get_provider_variable_value", lambda *_: "test-only")

    def get(url: str, **kwargs: object) -> httpx.Response:
        assert url == f"{provider.API_BASE}/models"
        assert kwargs["headers"] == {"Authorization": "Bearer test-only"}
        return httpx.Response(
            200, request=httpx.Request("GET", url), json={"data": [{"id": "chat-model"}, {"id": "image-only"}]}
        )

    monkeypatch.setattr(provider.httpx, "get", get)
    live = model_utils.get_live_models_for_provider("user-1", provider.PROVIDER, "llm")
    assert [entry["name"] for entry in live] == ["chat-model"]
    assert not model_utils.get_live_models_for_provider("user-1", provider.PROVIDER, "embeddings")
    validate_model_provider_key(provider.PROVIDER, {"ACEDATACLOUD_API_KEY": "test-only"})

    def denied(url: str, **_kwargs: object) -> httpx.Response:
        return httpx.Response(401, request=httpx.Request("GET", url))

    monkeypatch.setattr(provider.httpx, "get", denied)
    with pytest.raises(ValueError, match="verify"):
        validate_model_provider_key(provider.PROVIDER, {"ACEDATACLOUD_API_KEY": "invalid"})


def test_live_catalog_keeps_last_valid_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(provider._catalog_state, "expires", 0)
    monkeypatch.setitem(provider._catalog_state, "rows", {})
    calls = []

    def get(url: str, **kwargs: object) -> httpx.Response:
        calls.append((url, kwargs))
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={"data": [row("future-model"), {**row("gpt-4o-image"), "capabilities": ["image_generation"]}]},
        )

    monkeypatch.setattr(provider.httpx, "get", get)
    assert sorted(provider._public_catalog()) == ["future-model", "gpt-4o-image"]
    assert "headers" not in calls[0][1]
    provider._public_catalog()
    assert len(calls) == 1
    monkeypatch.setitem(provider._catalog_state, "expires", 0)
    monkeypatch.setattr(
        provider.httpx, "get", lambda *_args, **_kwargs: (_ for _ in ()).throw(httpx.ConnectError("unavailable"))
    )
    assert sorted(provider._public_catalog()) == ["future-model", "gpt-4o-image"]
