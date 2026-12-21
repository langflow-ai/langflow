"""Exercise IBM Bob through Langflow's model picker, credential resolver, and Agent."""

import json
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from langchain_core.tools import tool
from lfx.base.models import provider_registry
from lfx.base.models.unified_models import (
    get_language_model_options,
    get_llm,
    get_provider_secret_variable_key,
    validate_model_provider_key,
)
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.extension import load_extension
from openai import AuthenticationError

BOB_KEY = "fixture-bob-inference-key"  # pragma: allowlist secret
BOB_CHAT_URL = "https://api.us-east.bob.ibm.com/inference/v1/chat/completions"


@pytest.fixture(scope="module", autouse=True)
def registered_bundle():
    already_registered = provider_registry.is_registered("IBM Bob")
    try:
        result = load_extension(Path(__file__).resolve().parents[1] / "src" / "lfx_ibm")
        assert result.ok, (result.errors, result.warnings)
        assert provider_registry.provider_id_for("IBM Bob") == "ibm-bob"
        yield
    finally:
        if not already_registered:
            provider_registry.unregister_provider("IBM Bob")


@pytest.fixture
def bob_selection(monkeypatch):
    # Model settings are persisted by the backend. Supply an enabled account and let
    # the real picker resolve the bundle catalog, filtering and model metadata.
    from lfx.base.models.unified_models import model_catalog

    monkeypatch.setattr(model_catalog, "_get_model_status", AsyncMock(return_value=(set(), set())))
    monkeypatch.setattr(model_catalog, "_fetch_enabled_providers_for_user", AsyncMock(return_value={"IBM Bob"}))

    def reject_discovery(*_args, **_kwargs):
        pytest.fail("Listing Bob models must not contact a provider.")

    with monkeypatch.context() as no_http:
        no_http.setattr(httpx.Client, "send", reject_discovery)
        no_http.setattr(httpx.AsyncClient, "send", reject_discovery)
        options = get_language_model_options(user_id=uuid4(), filters={"tool_calling": True})
    assert [(row["provider"], row["name"], row["icon"]) for row in options] == [("IBM Bob", "premium", "IBMBob")]
    assert get_provider_secret_variable_key("IBM Bob") == "BOB_API_KEY"
    return options


@pytest.mark.parametrize(
    ("status", "payload", "error"),
    [
        (200, {"data": [{"model_name": "premium"}]}, None),
        (200, {"data": [{"model_name": "different"}]}, "does not list the premium model"),
        (200, {"error": "private response body"}, "unexpected model catalog"),
        (401, {"error": "private response body"}, "denied access"),
        (302, {"error": "private response body"}, "HTTP 302"),
    ],
)
def test_configure_provider_checks_model_access_without_inference(monkeypatch, status, payload, error):
    from lfx_ibm import bob_provider

    requests = []

    def fetch(url, *, headers, follow_redirects, timeout):
        requests.append(url)
        assert headers["Authorization"] == f"Apikey {BOB_KEY}"
        assert headers["User-Agent"] == "langflow-ibm-bob"
        assert follow_redirects is False
        assert timeout > 0
        return httpx.Response(status, json=payload)

    monkeypatch.setattr(bob_provider, "ssrf_safe_httpx_get", fetch)
    if error is None:
        validate_model_provider_key("IBM Bob", {"BOB_API_KEY": BOB_KEY})
    else:
        with pytest.raises(ValueError, match=error) as caught:
            validate_model_provider_key("IBM Bob", {"BOB_API_KEY": BOB_KEY})
        assert BOB_KEY not in str(caught.value)
        assert "private response body" not in str(caught.value)
    assert requests == ["https://api.us-east.bob.ibm.com/inference/v1/model/info"]


def test_missing_bob_key_does_not_fall_back_to_other_credentials(monkeypatch, bob_selection):
    monkeypatch.delenv("BOB_API_KEY", raising=False)
    monkeypatch.delenv("LANGFLOW_BOB_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "other-provider-fixture")
    monkeypatch.setenv("WATSONX_API_KEY", "another-provider-fixture")
    with pytest.raises(ValueError, match="BOB_API_KEY"):
        get_llm(bob_selection, user_id=None)


def test_non_streaming_chat_parses_json_and_sends_only_bob_credentials(monkeypatch, bob_selection):
    monkeypatch.setenv("BOB_API_KEY", BOB_KEY)
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "X-Other-Account: unrelated-key")
    monkeypatch.setenv("OPENAI_ORG_ID", "unrelated-organization")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "unrelated-project")

    def respond(_transport, request):
        assert str(request.url) == BOB_CHAT_URL
        assert request.headers["Authorization"] == f"Apikey {BOB_KEY}"
        assert {"x-other-account", "openai-organization", "openai-project"}.isdisjoint(request.headers)
        body = json.loads(request.content)
        assert body["model"] == "premium"
        assert body.get("stream", False) is False
        assert body["max_completion_tokens"] == 32
        return httpx.Response(
            200,
            json={
                "id": "chat-1",
                "object": "chat.completion",
                "model": "premium",
                "created": 1,
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": "Hello"}, "finish_reason": "stop"}
                ],
            },
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    answer = get_llm(bob_selection, user_id=None, stream=False, max_tokens=32).invoke("Greet me.")
    assert answer.content == "Hello"


def test_chat_reports_authentication_failure(monkeypatch, bob_selection):
    monkeypatch.setenv("BOB_API_KEY", BOB_KEY)
    monkeypatch.setenv("OPENAI_BASE_URL", "https://unrelated-provider.example/v1")
    monkeypatch.setenv("OPENAI_ORG_ID", "unrelated-account")
    requests = []

    def deny(_transport, request):
        requests.append(request)
        return httpx.Response(401, json={"error": {"message": "Invalid IBM Bob key"}})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", deny)
    with pytest.raises(AuthenticationError, match="Invalid IBM Bob key"):
        get_llm(bob_selection, user_id=None).invoke("Hello")
    assert [str(request.url) for request in requests] == [BOB_CHAT_URL]
    assert requests[0].headers["Authorization"] == f"Apikey {BOB_KEY}"
    assert "openai-organization" not in requests[0].headers


def _sse(*deltas, finish_reason):
    events = [{"delta": delta, "index": 0, "finish_reason": None} for delta in deltas]
    events.append({"delta": {}, "index": 0, "finish_reason": finish_reason})
    body = ""
    for choice in events:
        chunk = {"id": "chat-1", "object": "chat.completion.chunk", "model": "premium", "choices": [choice]}
        body += f"data: {json.dumps(chunk)}\n\n"
    return httpx.Response(200, text=body + "data: [DONE]\n\n", headers={"content-type": "text/event-stream"})


@pytest.mark.asyncio
async def test_agent_calls_a_tool_and_streams_its_result(monkeypatch, bob_selection):
    monkeypatch.setenv("BOB_API_KEY", BOB_KEY)
    monkeypatch.setenv("OPENAI_API_KEY", "other-provider-fixture")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://unrelated-provider.example/v1")
    tool_results = []
    requests = []

    @tool
    def lookup(build: int) -> str:
        """Look up the receipt for a build."""
        assert build == 27
        receipt = str(uuid4())
        tool_results.append(receipt)
        return receipt

    async def respond(_transport, request):
        assert request.method == "POST"
        assert str(request.url) == BOB_CHAT_URL
        assert request.headers["Authorization"] == f"Apikey {BOB_KEY}"
        body = json.loads(request.content)
        assert body["stream"] is True
        assert body["model"] == "premium"
        requests.append(body)
        if len(requests) == 1:
            assert [spec["function"]["name"] for spec in body["tools"]] == ["lookup"]
            return _sse(
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "lookup", "arguments": '{"build":'},
                        }
                    ],
                },
                {"tool_calls": [{"index": 0, "function": {"arguments": "27}"}}]},
                finish_reason="tool_calls",
            )
        assert len(requests) == 2
        result = body["messages"][-1]
        assert result["role"] == "tool"
        assert result["tool_call_id"] == "call_1"
        return _sse(
            {"role": "assistant", "content": "Receipt "},
            {"content": result["content"]},
            finish_reason="stop",
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    # Keep chat persistence outside this provider test.
    monkeypatch.setattr(AgentComponent, "send_message", AsyncMock(side_effect=lambda message, **_kwargs: message))
    monkeypatch.setattr(AgentComponent, "get_memory_data", AsyncMock(return_value=[]))
    agent = AgentComponent(
        model=bob_selection,
        api_key=get_provider_secret_variable_key("IBM Bob"),
        tools=[lookup],
        input_value="Look up the receipt for build 27.",
        add_current_date_tool=False,
        add_calculator_tool=False,
    )
    answer = await agent.message_response()
    assert len(requests) == 2
    assert len(tool_results) == 1
    assert answer.text == f"Receipt {tool_results[0]}"
