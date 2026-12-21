"""Wire-level checks for the User-Agent sent by OpenAI SDK-based model clients.

The unit tests inspect the kwargs passed to ``ChatOpenAI``. These tests build a
real ``openai.OpenAI`` client with an ``httpx.MockTransport`` and assert the
header that actually goes out: a caller-supplied User-Agent must be the only
value, whatever casing the caller used.
"""

from __future__ import annotations

import httpx
from lfx.base.models.unified_models.instantiation import _apply_user_agent
from openai import OpenAI


def _capture_user_agent(default_headers: dict[str, str]) -> list[str]:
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
    kwargs: dict = {
        "default_headers": {"User-Agent": "exact/1.0", "user-agent": "lower/1.0"}
    }

    _apply_user_agent(kwargs, model_class_name="ChatOpenAI")

    assert _capture_user_agent(kwargs["default_headers"]) == ["exact/1.0"]


def test_default_langflow_user_agent_is_sent_on_the_wire() -> None:
    kwargs: dict = {}

    _apply_user_agent(kwargs, model_class_name="ChatOpenAI")

    values = _capture_user_agent(kwargs["default_headers"])
    assert len(values) == 1
    assert values[0].startswith("langflow OpenAI/Python ")
