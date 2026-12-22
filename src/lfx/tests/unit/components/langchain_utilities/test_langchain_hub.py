"""Prompt Hub pulls through the real langchain_classic.hub and LangSmith client; only HTTP is stubbed."""

import json
import uuid

import pytest
import requests
from langchain_core.load import dumpd
from langchain_core.prompts import ChatPromptTemplate
from langsmith.utils import LangSmithAuthError, LangSmithNotFoundError
from lfx.components.langchain_utilities.langchain_hub import LangChainHubPromptComponent


def _response(request: requests.PreparedRequest, status: int, body: dict) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()
    response.headers["Content-Type"] = "application/json"
    response.request = request
    response.url = request.url
    return response


@pytest.fixture
def hub_http(monkeypatch):
    """Answer LangSmith prompt-commit calls with (status, body) and record them; /info gets an empty 200."""
    calls: list[requests.PreparedRequest] = []
    reply = {"status": 200, "body": {}}

    def send(_adapter, request, **_kwargs):
        if "/commits/" not in request.url:
            return _response(request, 200, {})
        calls.append(request)
        return _response(request, reply["status"], reply["body"])

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return calls, reply


def _component(prompt_name: str, api_key: str = "lsv2-test-key") -> LangChainHubPromptComponent:
    return LangChainHubPromptComponent(langchain_api_key=api_key, langchain_hub_prompt=prompt_name)


def _own_prompt_name() -> str:
    # A unique name per test so the LangSmith prompt cache never answers in place of the stub.
    return f"greeting-{uuid.uuid4().hex[:8]}"


async def test_should_build_prompt_from_pulled_template_when_hub_returns_it(hub_http):
    calls, reply = hub_http
    template = ChatPromptTemplate.from_messages([("human", "Write a haiku about {topic}")])
    reply["body"] = {"commit_hash": "abc123", "manifest": dumpd(template), "examples": []}
    name = _own_prompt_name()
    component = _component(name)
    component.param_topic = "rivers"

    message = await component.build_prompt()

    assert "Write a haiku about rivers" in message.text
    assert calls[0].method == "GET"
    assert f"/commits/-/{name}/latest" in calls[0].url
    assert calls[0].headers["x-api-key"] == "lsv2-test-key"


def test_should_add_a_field_per_template_variable_when_prompt_is_refreshed(hub_http):
    _, reply = hub_http
    template = ChatPromptTemplate.from_messages([("system", "You are {persona}"), ("human", "{question}")])
    reply["body"] = {"commit_hash": "abc123", "manifest": dumpd(template), "examples": []}
    name = _own_prompt_name()
    build_config = {"langchain_hub_prompt": {"info": ""}, "param_stale": {}}

    result = _component(name).update_build_config(build_config, name, "langchain_hub_prompt")

    assert {key for key in result if key.startswith("param_")} == {"param_persona", "param_question"}
    assert result["param_persona"]["display_name"] == "persona"
    assert "You are {persona}" in result["langchain_hub_prompt"]["info"]


def test_should_raise_not_found_when_hub_has_no_such_prompt(hub_http):
    calls, reply = hub_http
    reply["status"], reply["body"] = 404, {"detail": "Prompt not found"}
    name = _own_prompt_name()

    with pytest.raises(LangSmithNotFoundError, match=name):
        _component(name)._fetch_langchain_hub_template()

    assert len(calls) == 1


def test_should_raise_auth_error_when_api_key_is_rejected(hub_http):
    _, reply = hub_http
    reply["status"], reply["body"] = 401, {"detail": "Invalid token"}

    with pytest.raises(LangSmithAuthError):
        _component(_own_prompt_name(), api_key="bad-key")._fetch_langchain_hub_template()


def test_should_refuse_without_calling_hub_when_api_key_is_empty(hub_http):
    calls, _ = hub_http

    with pytest.raises(ValueError, match="Please provide a LangChain API Key"):
        _component(_own_prompt_name(), api_key="")._fetch_langchain_hub_template()

    assert calls == []


def test_should_refuse_public_owner_prompt_without_calling_hub(hub_http):
    calls, _ = hub_http

    with pytest.raises(ValueError, match="public prompt"):
        _component("efriis/my-first-prompt")._fetch_langchain_hub_template()

    assert calls == []
