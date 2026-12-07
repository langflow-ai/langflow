"""The Ollama component's System, Template and Timeout inputs reach the real ChatOllama request.

ChatOllama (pydantic ``extra="ignore"``) silently dropped ``system``, ``template`` and ``timeout``
when the component passed them as constructor kwargs, so the request had no system message and the
client never timed out. These tests build the real ChatOllama and stub only the HTTP transport.
"""

from __future__ import annotations

import json
import sys
from unittest.mock import MagicMock

import httpx
import pytest
from langchain_ollama import ChatOllama
from lfx.testing.call_signatures import find_rejected_kwargs
from lfx.testing.mock_interception import install, record_violations
from lfx_ollama.components.ollama.ollama import ChatOllamaComponent
from pydantic import ConfigDict

BASE_URL = "http://localhost:11434"
CHAT_REPLY = {
    "model": "llama3",
    "created_at": "2024-01-01T00:00:00Z",
    "message": {"role": "assistant", "content": "ok"},
    "done": True,
    "done_reason": "stop",
}


def _component(**overrides) -> ChatOllamaComponent:
    component = ChatOllamaComponent()
    component.set_attributes({"base_url": BASE_URL, "model_name": "llama3", "input_value": "hi", **overrides})
    return component


class _StrictChatOllama(ChatOllama):
    """The real ChatOllama, except an undeclared constructor field fails instead of being dropped."""

    model_config = ConfigDict(extra="forbid")


def test_should_pass_only_declared_fields_when_system_template_and_timeout_are_set(monkeypatch):
    monkeypatch.setattr(sys.modules[ChatOllamaComponent.__module__], "ChatOllama", _StrictChatOllama)

    model = _component(system="Be brief.", template="{{ .Prompt }}", timeout=7).build_model()

    assert isinstance(model, ChatOllama)


@pytest.mark.parametrize(("timeout", "expected"), [(7, 7.0), (0, None), ("", None), (None, None), (-3, None)])
def test_should_set_client_timeout_only_when_timeout_is_positive(timeout, expected):
    model = _component(timeout=timeout).build_model()

    assert model._client._client.timeout == httpx.Timeout(expected)
    assert model._async_client._client.timeout == httpx.Timeout(expected)


def test_should_keep_auth_headers_when_timeout_is_set():
    model = _component(api_key="secret-key", timeout=5).build_model()

    for client in (model._client._client, model._async_client._client):
        assert client.timeout == httpx.Timeout(5)
        assert client.headers["Authorization"] == "Bearer secret-key"


def _mock_transport(monkeypatch, handler) -> None:
    """Route the component's async Ollama client through ``handler`` instead of the network."""
    module = sys.modules[ChatOllamaComponent.__module__]
    monkeypatch.setattr(
        module,
        "ssrf_protected_httpx_client_kwargs_for_url",
        lambda _url: ({}, {"transport": httpx.MockTransport(handler)}),
    )


async def _sent_messages(monkeypatch, component: ChatOllamaComponent) -> list[dict]:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=json.dumps(CHAT_REPLY) + "\n")

    _mock_transport(monkeypatch, handler)
    result = await component.text_response()

    assert result.text == "ok"
    assert [str(r.url) for r in requests] == [f"{BASE_URL}/api/chat"]
    payload = json.loads(requests[0].content)
    assert "template" not in payload
    return payload["messages"]


async def test_should_send_system_as_system_message_when_system_message_is_empty(monkeypatch):
    messages = await _sent_messages(monkeypatch, _component(system="Be brief.", system_message=""))

    assert messages[0] == {"role": "system", "content": "Be brief."}


async def test_should_prefer_system_message_when_both_system_fields_are_set(monkeypatch):
    messages = await _sent_messages(monkeypatch, _component(system="Be brief.", system_message="Answer in French."))

    assert [m for m in messages if m["role"] == "system"] == [{"role": "system", "content": "Answer in French."}]


async def test_should_send_no_system_message_when_both_system_fields_are_empty(monkeypatch):
    messages = await _sent_messages(monkeypatch, _component(system="", system_message=""))

    assert all(m["role"] != "system" for m in messages)


def test_should_describe_ignored_template_and_system_precedence_in_help_text():
    inputs = {i.name: i for i in ChatOllamaComponent().inputs}

    assert "ignores" in inputs["template"].info
    assert "System Message wins" in inputs["system"].info


async def test_should_name_timeout_and_remedy_when_ollama_request_times_out(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        message = ""  # httpx timeouts often carry no message; the component must still explain itself
        raise httpx.ReadTimeout(message, request=request)

    _mock_transport(monkeypatch, handler)

    with pytest.raises(ValueError, match="timed out after 7 seconds") as exc_info:
        await _component(timeout=7).text_response()

    assert "set it to 0 for no timeout" in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, httpx.ReadTimeout)


async def test_should_keep_original_error_when_ollama_fails_without_timeout(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        message = "connection refused"
        raise httpx.ConnectError(message, request=request)

    _mock_transport(monkeypatch, handler)

    with pytest.raises(ValueError, match="connection refused") as exc_info:
        await _component(timeout=7).text_response()

    assert "timed out" not in str(exc_info.value)


def test_should_report_kwargs_the_real_chat_ollama_drops():
    rejected = find_rejected_kwargs(ChatOllama, ["model", "temperature", "base_url", "system", "timeout", "template"])

    assert rejected == ["system", "timeout", "template"]


def test_should_flag_mocked_chat_ollama_built_without_its_required_model(monkeypatch):
    langchain_ollama = sys.modules[ChatOllama.__module__]
    install()

    with record_violations() as violations:
        monkeypatch.setattr(langchain_ollama, "ChatOllama", MagicMock())
        langchain_ollama.ChatOllama(base_url=BASE_URL)
        langchain_ollama.ChatOllama(model="llama3", base_url=BASE_URL)

    assert len(violations) == 1
    assert "requires fields the call omits ['model']" in violations[0].problem
