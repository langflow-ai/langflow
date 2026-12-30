"""Wire-level checks for the User-Agent sent by OpenAI SDK-based model clients.

The unit tests inspect the kwargs passed to ``ChatOpenAI``. These tests build a
real ``openai.OpenAI`` client with an ``httpx.MockTransport`` and assert the
header that actually goes out: a caller-supplied User-Agent must be the only
value, whatever casing the caller used.
"""

from __future__ import annotations

import httpx
import pytest
from lfx.base.models.unified_models.instantiation import _apply_user_agent
from openai import OpenAI


@pytest.fixture(autouse=True)
def no_custom_headers_env(monkeypatch) -> None:
    monkeypatch.delenv("OPENAI_CUSTOM_HEADERS", raising=False)


def _capture_user_agent(default_headers: dict[str, str] | None) -> list[str]:
    seen: dict[str, list[str]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["user_agent"] = request.headers.get_list("user-agent")
        return httpx.Response(
            200,
            json={
                "id": "x",
                "object": "chat.completion",
                "created": 0,
                "model": "m",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    client = OpenAI(
        api_key="test-key",
        base_url="https://example.com/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        default_headers=default_headers,
    )
    client.chat.completions.create(model="m", messages=[{"role": "user", "content": "hi"}])
    return seen["user_agent"]


def test_lowercase_caller_user_agent_wins_on_the_wire() -> None:
    kwargs: dict = {"default_headers": {"user-agent": "caller/1.0"}}

    _apply_user_agent(kwargs, model_class_name="ChatOpenAI")

    assert _capture_user_agent(kwargs["default_headers"]) == ["caller/1.0"]


def test_both_casings_of_caller_user_agent_leave_one_value() -> None:
    kwargs: dict = {"default_headers": {"User-Agent": "exact/1.0", "user-agent": "lower/1.0"}}

    _apply_user_agent(kwargs, model_class_name="ChatOpenAI")

    assert _capture_user_agent(kwargs["default_headers"]) == ["exact/1.0"]


def test_default_langflow_user_agent_is_sent_on_the_wire() -> None:
    kwargs: dict = {}

    _apply_user_agent(kwargs, model_class_name="ChatOpenAI")

    values = _capture_user_agent(kwargs["default_headers"])
    assert len(values) == 1
    assert values[0].startswith("langflow OpenAI/Python ")


def test_user_agent_from_openai_custom_headers_wins_on_the_wire(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "X-Trace: abc\nUser-Agent: operator/1.0")
    kwargs: dict = {"default_headers": {"X-Title": "My App"}}

    _apply_user_agent(kwargs, model_class_name="ChatOpenAI")

    assert _capture_user_agent(kwargs["default_headers"]) == ["operator/1.0"]


def test_caller_user_agent_wins_over_openai_custom_headers_on_the_wire(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "User-Agent: operator/1.0")
    kwargs: dict = {"default_headers": {"User-Agent": "caller/1.0"}}

    _apply_user_agent(kwargs, model_class_name="ChatOpenAI")

    assert _capture_user_agent(kwargs["default_headers"]) == ["caller/1.0"]
