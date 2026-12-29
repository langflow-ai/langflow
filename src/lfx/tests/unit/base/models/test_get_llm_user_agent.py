"""User-Agent identification for OpenAI SDK-based unified models.

``get_llm`` / ``get_embeddings`` set ``default_headers["User-Agent"]`` on
``ChatOpenAI`` / ``OpenAIEmbeddings`` from the existing ``user_agent`` setting
(``LANGFLOW_USER_AGENT``), keeping the ``OpenAI/Python <version>`` token. A
caller-supplied User-Agent wins, and other model classes are left alone.
"""

from __future__ import annotations

import sys
import types
from unittest.mock import patch

import pytest
from lfx.base.models import unified_models as unified_models_module
from lfx.base.models.unified_models import instantiation

FAKE_OPENAI_VERSION = "9.9.9"


@pytest.fixture(autouse=True)
def fake_openai_version(monkeypatch):
    """Pin the reported SDK version; lfx unit tests do not install ``openai``."""
    fake_openai = types.ModuleType("openai")
    fake_openai.__version__ = FAKE_OPENAI_VERSION
    monkeypatch.setitem(sys.modules, "openai", fake_openai)


@pytest.fixture(autouse=True)
def no_custom_headers_env(monkeypatch):
    monkeypatch.delenv("OPENAI_CUSTOM_HEADERS", raising=False)


@pytest.fixture
def user_agent_setting(monkeypatch):
    from lfx.services.deps import get_settings_service

    settings = get_settings_service().settings

    def _set(value: str) -> None:
        monkeypatch.setattr(settings, "user_agent", value)

    _set("langflow")
    return _set


def _capture_factory():
    captured: dict = {}

    class FakeModel:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    return FakeModel, captured


def _model_selection(provider: str, model_class: str) -> list[dict]:
    return [
        {
            "name": "test-model",
            "provider": provider,
            "metadata": {
                "model_class": model_class,
                "model_name_param": "model",
                "api_key_param": "api_key",  # pragma: allowlist secret
            },
        }
    ]


def _get_llm(provider: str, model_class: str, **kwargs) -> dict:
    fake_cls, captured = _capture_factory()
    with (
        patch.object(unified_models_module, "get_api_key_for_provider", return_value="test-key"),
        patch.object(unified_models_module, "get_model_class", return_value=fake_cls),
        patch.object(unified_models_module, "get_all_variables_for_provider", return_value={}),
    ):
        instantiation.get_llm(_model_selection(provider, model_class), user_id="user-1", **kwargs)
    return captured


def test_get_llm_sets_langflow_user_agent_for_chat_openai(user_agent_setting):
    user_agent_setting("langflow")

    captured = _get_llm("OpenAI", "ChatOpenAI")

    assert captured["default_headers"] == {"User-Agent": f"langflow OpenAI/Python {FAKE_OPENAI_VERSION}"}


def test_get_llm_uses_configured_user_agent_setting(user_agent_setting):
    """``LANGFLOW_USER_AGENT`` is the same setting the URL and web search components send."""
    user_agent_setting("acme-langflow/2.0")

    captured = _get_llm("OpenAI", "ChatOpenAI")

    assert captured["default_headers"]["User-Agent"] == f"acme-langflow/2.0 OpenAI/Python {FAKE_OPENAI_VERSION}"


def test_get_llm_omits_sdk_token_when_openai_is_not_importable(monkeypatch, user_agent_setting):
    user_agent_setting("langflow")
    monkeypatch.setitem(sys.modules, "openai", None)

    captured = _get_llm("OpenAI", "ChatOpenAI")

    assert captured["default_headers"]["User-Agent"] == "langflow"


@pytest.mark.parametrize("header_name", ["User-Agent", "user-agent"])
def test_get_llm_keeps_caller_supplied_user_agent(header_name, user_agent_setting):
    user_agent_setting("langflow")

    captured = _get_llm(
        "OpenAI",
        "ChatOpenAI",
        overrides={"default_headers": {header_name: "my-client/1.0", "X-Trace": "abc"}},
    )

    assert captured["default_headers"] == {"User-Agent": "my-client/1.0", "X-Trace": "abc"}


def test_get_llm_merges_user_agent_with_openrouter_attribution_headers(user_agent_setting):
    user_agent_setting("langflow")
    fake_cls, captured = _capture_factory()

    with (
        patch.object(unified_models_module, "get_api_key_for_provider", return_value="test-key"),
        patch.object(unified_models_module, "get_model_class", return_value=fake_cls),
        patch.object(
            unified_models_module,
            "get_all_variables_for_provider",
            return_value={"OPENROUTER_SITE_URL": "https://example.com", "OPENROUTER_APP_NAME": "My App"},
        ),
    ):
        instantiation.get_llm(_model_selection("OpenRouter", "ChatOpenAI"), user_id="user-1")

    assert captured["default_headers"] == {
        "HTTP-Referer": "https://example.com",
        "X-Title": "My App",
        "User-Agent": f"langflow OpenAI/Python {FAKE_OPENAI_VERSION}",
    }


def test_get_llm_does_not_mutate_caller_headers(user_agent_setting):
    user_agent_setting("langflow")
    caller_headers = {"X-Trace": "abc"}

    captured = _get_llm("OpenAI", "ChatOpenAI", overrides={"default_headers": caller_headers})

    assert caller_headers == {"X-Trace": "abc"}
    assert captured["default_headers"]["User-Agent"].startswith("langflow ")


@pytest.mark.parametrize(
    ("provider", "model_class"),
    [
        ("Anthropic", "ChatAnthropic"),
        ("Ollama", "ChatOllama"),
        ("Google Generative AI", "ChatGoogleGenerativeAIFixed"),
    ],
)
def test_get_llm_leaves_non_openai_sdk_models_unchanged(provider, model_class, user_agent_setting):
    user_agent_setting("langflow")

    captured = _get_llm(provider, model_class)

    assert "default_headers" not in captured


@pytest.mark.parametrize(
    "custom_headers",
    ["User-Agent: operator/1.0", "user-agent: operator/1.0", "X-Trace: abc\n User-Agent : operator/1.0"],
)
def test_user_agent_in_openai_custom_headers_is_not_overridden(custom_headers, monkeypatch, user_agent_setting):
    """The SDK applies ``OPENAI_CUSTOM_HEADERS`` itself, so Langflow adds nothing."""
    user_agent_setting("langflow")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", custom_headers)

    assert "default_headers" not in _get_llm("OpenAI", "ChatOpenAI")
    assert "default_headers" not in _get_embeddings("OpenAI", "OpenAIEmbeddings")


@pytest.mark.parametrize("custom_headers", ["", "X-Trace: abc", "User-Agent", "X-Note: User-Agent: other/1.0"])
def test_openai_custom_headers_without_user_agent_keep_langflow_value(custom_headers, monkeypatch, user_agent_setting):
    user_agent_setting("langflow")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", custom_headers)

    captured = _get_llm("OpenAI", "ChatOpenAI")

    assert captured["default_headers"] == {"User-Agent": f"langflow OpenAI/Python {FAKE_OPENAI_VERSION}"}


def test_openai_custom_headers_are_ignored_when_env_fallback_is_disabled(monkeypatch, user_agent_setting):
    """Langflow's User-Agent still applies when env fallback is disabled."""
    user_agent_setting("langflow")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "User-Agent: operator/1.0")
    monkeypatch.setattr(instantiation, "is_env_fallback_disabled", lambda: True)

    captured = _get_llm("OpenAI", "ChatOpenAI")

    assert captured["default_headers"]["User-Agent"].startswith("langflow ")


def _embedding_selection(provider: str, embedding_class: str) -> list[dict]:
    return [
        {
            "name": "test-embedding",
            "provider": provider,
            "metadata": {
                "embedding_class": embedding_class,
                "param_mapping": {"model": "model", "api_key": "api_key"},  # pragma: allowlist secret
            },
        }
    ]


def _get_embeddings(provider: str, embedding_class: str) -> dict:
    fake_cls, captured = _capture_factory()
    with (
        patch.object(unified_models_module, "get_api_key_for_provider", return_value="test-key"),
        patch.object(unified_models_module, "get_embedding_class", return_value=fake_cls),
        patch.object(unified_models_module, "get_all_variables_for_provider", return_value={}),
        patch.object(instantiation, "_build_available_embedding_models", return_value={}),
    ):
        instantiation.get_embeddings(_embedding_selection(provider, embedding_class), user_id="user-1")
    return captured


def test_get_embeddings_sets_langflow_user_agent_for_openai_embeddings(user_agent_setting):
    user_agent_setting("acme-langflow/2.0")

    captured = _get_embeddings("OpenAI", "OpenAIEmbeddings")

    assert captured["default_headers"] == {"User-Agent": f"acme-langflow/2.0 OpenAI/Python {FAKE_OPENAI_VERSION}"}


def test_get_embeddings_leaves_non_openai_sdk_embeddings_unchanged(user_agent_setting):
    user_agent_setting("langflow")

    captured = _get_embeddings("Ollama", "OllamaEmbeddings")

    assert "default_headers" not in captured
