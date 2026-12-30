"""Offline checks for Xindu model discovery and routing through ChatOpenAI."""

import json
from unittest.mock import patch

import httpx
import pytest
from lfx_bundles.xindu import XinduComponent
from lfx_bundles.xindu import xindu as provider
from pydantic import SecretStr

TEST_KEY = "xindu-fixture"  # pragma: allowlist secret


@pytest.fixture
def component(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-fixture")
    instance = XinduComponent()
    instance.set(xindu_api_key=TEST_KEY, model_name="gpt-6.3-astra")
    return instance


def test_component_links_to_the_setup_guide(component):
    assert component.documentation == "https://docs.langflow.org/bundles-xindu"


@pytest.mark.parametrize("key", ["", "  ", SecretStr("")])
def test_no_discovery_or_sdk_fallback_without_a_key(component, key):
    component.set(xindu_api_key=key)
    config = {"model_name": {"value": "gpt-6.3-astra", "options": ["gpt-6.3-astra"]}}
    with patch.object(provider, "ssrf_safe_httpx_get") as get, patch.object(provider, "ChatOpenAI") as sdk:
        assert component.fetch_models() == []
        component.update_build_config(config, "", "model_name")
        assert config["model_name"]["options"] == ["gpt-6.3-astra"]
        with pytest.raises(ValueError, match="Xindu API key"):
            component.build_model()
        get.assert_not_called()
        sdk.assert_not_called()


def test_refresh_uses_only_the_supplied_key_and_preserves_the_selection(component):
    component.set(xindu_api_key=SecretStr(TEST_KEY))
    config = {"model_name": {"value": "gpt-6.3-astra", "options": ["gpt-6.3-astra"], "info": "Previous error"}}
    rows = [{"id": "gemini-4-argon"}, None, {}, {"id": "  "}, {"id": 42}, {"id": "claude-opus-5-6"}]
    response = httpx.Response(200, request=httpx.Request("GET", "https://xindu.xyz/v1/models"), json={"data": rows})
    with patch.object(provider, "ssrf_safe_httpx_get", return_value=response) as get:
        result = component.update_build_config(config, "gpt-6.3-astra", "model_name")
    get.assert_called_once_with(
        "https://xindu.xyz/v1/models",
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        timeout=10,
        follow_redirects=False,
    )
    assert result["model_name"] == {
        "value": "gpt-6.3-astra",
        "options": ["gpt-6.3-astra", "claude-opus-5-6", "gemini-4-argon"],
        "info": "",
    }


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (401, {}),
        (200, {"error": {"message": "private detail"}, "data": [{"id": "stale"}]}),
        (200, {"data": []}),
        (200, {"data": "unexpected"}),
        (200, None),
    ],
)
def test_failed_refresh_keeps_choices_and_does_not_expose_the_response(component, status, body):
    config = {"model_name": {"value": "gemini-4-argon", "options": ["gemini-4-argon"]}}
    response = httpx.Response(status, request=httpx.Request("GET", "https://xindu.xyz/v1/models"), json=body)
    with patch.object(provider, "ssrf_safe_httpx_get", return_value=response):
        field = component.update_build_config(config, "gemini-4-argon", "model_name")["model_name"]
    assert field["value"] == "gemini-4-argon"
    assert field["options"] == ["gemini-4-argon"]
    assert "No models" in field["info"]
    assert "private detail" not in field["info"]


@pytest.mark.parametrize(
    ("model", "path"),
    [
        ("gpt-6.3-astra", "/v1/responses"),
        ("claude-opus-5-6", "/v1/chat/completions"),
        ("gemini-4-argon", "/v1/chat/completions"),
    ],
)
def test_inference_uses_the_selected_protocol_and_xindu_key(component, model, path):
    component.set(model_name=model)
    requests = []

    def respond(request):
        requests.append(request)
        if path == "/v1/responses":
            data = {
                "id": "resp_fixture",
                "object": "response",
                "created_at": 1,
                "model": model,
                "status": "completed",
                "output": [
                    {
                        "id": "msg_fixture",
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": "Hello", "annotations": []}],
                    }
                ],
            }
        else:
            data = {
                "id": "chatcmpl-fixture",
                "object": "chat.completion",
                "created": 1,
                "model": model,
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": "Hello"}, "finish_reason": "stop"}
                ],
            }
        return httpx.Response(200, json=data)

    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
        patch.object(provider, "ssrf_protected_openai_clients_for_url", return_value={"http_client": client}),
    ):
        reply = component.build_model().invoke("Hello")
    assert "Hello" in str(reply.content)
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert request.url == f"https://xindu.xyz{path}"
    assert request.headers["Authorization"] == f"Bearer {TEST_KEY}"
    payload = json.loads(request.content)
    assert payload["model"] == model
    assert ("input" if path == "/v1/responses" else "messages") in payload
