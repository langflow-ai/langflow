"""Exercise ToolGuard continuations through LangChain and the OpenAI HTTP client."""

import json
from unittest.mock import AsyncMock

import httpx
import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from lfx_toolguard.components.models_and_agents.policies.llm_wrapper import LangchainModelWrapper, _prefill_options

_PROMPT = [{"role": "user", "content": "Write a policy."}]


@pytest.fixture
async def chat():
    chat_openai = pytest.importorskip("langchain_openai").ChatOpenAI
    requests = []
    responses = []

    def handle(request):
        assert request.url.path == "/v1/chat/completions"
        requests.append(json.loads(request.content))
        response = responses.pop(0)
        if isinstance(response, httpx.Response):
            return response
        content, reason = response
        choice = {"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": reason}
        return httpx.Response(200, json={"id": "test", "model": "test", "created": 0, "choices": [choice]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:

        def make_model(host="localhost", **kwargs):
            return chat_openai(base_url=f"http://{host}/v1", api_key="test", http_async_client=client, **kwargs)

        yield make_model, responses, requests


def _assert_nudge(request):
    assert request["messages"][-1]["role"] == "user"
    assert request["messages"][-1]["content"].startswith("Continue the previous answer")
    assert "continue_final_message" not in request
    assert "add_generation_prompt" not in request


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]", "host.docker.internal", "llm.local", "10.0.0.8"])
async def test_continues_one_assistant_turn(chat, host):
    make_model, responses, requests = chat
    model = make_model(host, extra_body={"top_k": 3})
    first, second = "def check():\n    ", "if allowed:\n        "
    responses.extend([(first, "length"), (second, "length"), ("return True", "stop")])

    assert await LangchainModelWrapper(model).generate(_PROMPT) == first + second + "return True"
    initial, middle, last = requests
    assert initial["messages"] == _PROMPT
    assert "continue_final_message" not in initial
    for request, partial in [(middle, first), (last, first + second)]:
        assert request["messages"] == [*_PROMPT, {"role": "assistant", "content": partial}]
        assert request["continue_final_message"] is True
        assert request["add_generation_prompt"] is False
        assert request["top_k"] == 3
    assert model.extra_body == {"top_k": 3}


@pytest.mark.parametrize(
    ("host", "text"),
    [
        ("api.openai.com", "a"),
        ("openrouter.ai", "a"),
        ("localhost.example.com", "a"),
        ("example.org", "a"),
        ("localhost", ""),
        ("localhost", None),
        ("localhost", "   "),
    ],
)
async def test_uses_nudge_for_public_endpoints_or_no_visible_text(chat, host, text):
    make_model, responses, requests = chat
    responses.extend([(text, "length"), ("b", "stop")])
    assert await LangchainModelWrapper(make_model(host)).generate(_PROMPT) == (text or "") + "b"
    _assert_nudge(requests[1])


async def test_mixed_content_blocks_use_nudge(chat, monkeypatch):
    make_model, _, _ = chat
    model = make_model()
    calls = []

    async def fake_agenerate(_self, messages, **kwargs):
        calls.append((messages, kwargs))
        if len(calls) == 1:
            msg = AIMessage(
                content=[
                    {"type": "text", "text": "partial"},
                    {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}},
                ]
            )
            return LLMResult(generations=[[ChatGeneration(message=msg, generation_info={"finish_reason": "length"})]])
        return LLMResult(
            generations=[
                [ChatGeneration(message=AIMessage(content=" rest"), generation_info={"finish_reason": "stop"})]
            ]
        )

    monkeypatch.setattr(type(model), "agenerate", fake_agenerate)
    assert await LangchainModelWrapper(model).generate(_PROMPT) == "partial rest"
    messages, kwargs = calls[1]
    assert "extra_body" not in kwargs
    assert [message.type for message in messages[0]] == ["human", "ai", "human"]


@pytest.mark.parametrize("options", [{"use_responses_api": True}, {"reasoning": {"effort": "low"}}])
async def test_local_responses_api_excluded(chat, options):
    make_model, _, _ = chat
    assert _prefill_options(make_model(**options)) == {}


async def test_non_openai_model_uses_nudge():
    model = AsyncMock(spec=BaseChatModel)
    model.openai_api_base = "http://localhost:8000/v1"
    model.agenerate.side_effect = [
        LLMResult(
            generations=[[ChatGeneration(message=AIMessage(content=text), generation_info={"finish_reason": reason})]]
        )
        for text, reason in [("a", "length"), ("b", "stop")]
    ]
    assert await LangchainModelWrapper(model).generate(_PROMPT) == "ab"
    kwargs = model.agenerate.call_args.kwargs
    assert "extra_body" not in kwargs
    assert [message.type for message in kwargs["messages"][0]] == ["human", "ai", "human"]


@pytest.mark.parametrize("status", [400, 422])
async def test_prefill_rejection_retries_and_disables_only_this_wrapper(chat, status):
    make_model, responses, requests = chat
    model = make_model()
    wrapper = LangchainModelWrapper(model)
    error = httpx.Response(status, json={"error": {"message": "unsupported field"}})
    responses.extend([("a", "length"), ("b", "length"), error, ("c", "stop")])
    assert await wrapper.generate(_PROMPT) == "abc"
    assert requests[2]["continue_final_message"] is True
    assert requests[3]["messages"][:-1] == [*_PROMPT, {"role": "assistant", "content": "ab"}]
    _assert_nudge(requests[3])

    responses.extend([("d", "length"), ("e", "stop")] * 2)
    assert await wrapper.generate(_PROMPT) == "de"
    _assert_nudge(requests[-1])
    assert await LangchainModelWrapper(model).generate(_PROMPT) == "de"
    assert requests[-1]["continue_final_message"] is True


@pytest.mark.parametrize(
    "message", ["context_length_exceeded", "Maximum context length is 8192 tokens", "exceed_context_size_error"]
)
async def test_context_overflow_propagates_without_disabling_prefill(chat, message):
    make_model, responses, requests = chat
    wrapper = LangchainModelWrapper(make_model())
    responses.extend([("a", "length"), httpx.Response(400, json={"error": {"message": message}})])
    with pytest.raises(RuntimeError, match=message):
        await wrapper.generate(_PROMPT)
    assert len(requests) == 2

    responses.extend([("b", "length"), ("c", "stop")])
    assert await wrapper.generate(_PROMPT) == "bc"
    assert requests[-1]["continue_final_message"] is True
