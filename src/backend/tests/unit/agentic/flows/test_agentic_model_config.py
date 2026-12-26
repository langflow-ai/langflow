"""Bug #1 (PR-12575): Gemini died with "Unknown model class: ChatGoogleGenerativeAI".

The agentic ``build_model_config`` hardcoded model-class names in a dict that
drifted from the central model registry: Google Generative AI mapped to
``ChatGoogleGenerativeAI``, but the registry only knows
``ChatGoogleGenerativeAIFixed`` — so selecting any Gemini model and sending a
prompt died at the run with ``ValueError: Unknown model class:
ChatGoogleGenerativeAI``. Groq / Azure OpenAI were latent variants of the same
gap (their class names were absent from the registry entirely).

These tests assert the EXACT failing contract: the model class
``build_model_config`` emits must be one the central registry can resolve.
"""

from __future__ import annotations

import pytest
from langflow.agentic.flows.model_config import build_model_config
from lfx.base.models.unified_models.class_registry import get_model_class


def _model_class_is_resolvable(class_name: str) -> None:
    """Fail only on the bug's exact error — ValueError('Unknown model class').

    A missing optional provider package raises ImportError (with an install
    hint), which is a different, acceptable failure mode — not the registry gap
    this bug is about.
    """
    try:
        get_model_class(class_name)
    except ValueError as exc:  # the exact bug: "Unknown model class: ..."
        pytest.fail(f"model class not registered: {exc}")
    except ImportError:
        pass


class TestBuildModelConfigUsesRegisteredClassNames:
    def test_should_use_registered_class_when_provider_is_google(self):
        config = build_model_config("Google Generative AI", "gemini-2.5-pro")
        # The stale alias "ChatGoogleGenerativeAI" is what broke Gemini.
        assert config[0]["metadata"]["model_class"] == "ChatGoogleGenerativeAIFixed"

    def test_should_emit_a_resolvable_class_when_provider_is_google(self):
        # Exact error path: the run resolved the class via get_model_class,
        # which raised "Unknown model class: ChatGoogleGenerativeAI".
        config = build_model_config("Google Generative AI", "gemini-2.5-pro")
        _model_class_is_resolvable(config[0]["metadata"]["model_class"])

    @pytest.mark.parametrize(
        ("provider", "expected"),
        [("OpenAI", "ChatOpenAI"), ("Anthropic", "ChatAnthropic")],
    )
    def test_should_keep_openai_and_anthropic_class_names(self, provider, expected):
        assert build_model_config(provider, "m")[0]["metadata"]["model_class"] == expected


class TestBuildModelConfigUsesCorrectModelParamName:
    """WatsonX died with 400 "model <id> not found" (GitHub #13735 follow-up).

    ``build_model_config`` read the non-existent key ``model_name_param`` from
    ``get_provider_param_mapping`` (which only emits ``model_param``), so it fell
    back to "model" for every provider and explicitly set metadata["model_name_param"]="model".
    That truthy value defeats the #13684 fallback in get_llm, so for WatsonX it passes
    ``model=`` instead of ``model_id=`` — routing ChatWatsonx through the OpenAI-compatible
    AI Gateway (400 "model not found") instead of native ModelInference. OpenAI/Anthropic
    were unaffected because their ``model_param`` is already "model".
    """

    def test_should_use_model_id_param_when_provider_is_watsonx(self):
        config = build_model_config("IBM WatsonX", "mistral-large-2512")
        assert config[0]["metadata"]["model_name_param"] == "model_id"

    @pytest.mark.parametrize("provider", ["OpenAI", "Anthropic"])
    def test_should_keep_model_param_for_openai_and_anthropic(self, provider):
        assert build_model_config(provider, "m")[0]["metadata"]["model_name_param"] == "model"


class TestRegistryKnowsGroqAndAzure:
    """Latent variant of Bug #1 — Groq / Azure class names must be registered.

    Their class names were missing from the registry entirely, so selecting
    either provider raised "Unknown model class" the same way Gemini did.
    """

    @pytest.mark.parametrize("class_name", ["ChatGroq", "AzureChatOpenAI"])
    def test_should_resolve_groq_and_azure_without_unknown_class_error(self, class_name):
        _model_class_is_resolvable(class_name)


class TestBuildModelConfigPropagatesReasoningMetadata:
    """Reasoning models must propagate metadata so get_llm drops temperature."""

    @pytest.mark.parametrize("model_name", ["gpt-5.4", "gpt-5.4-mini"])
    def test_should_mark_openai_reasoning_models(self, model_name):
        config = build_model_config("OpenAI", model_name)
        metadata = config[0]["metadata"]
        assert metadata["reasoning"] is True
        assert metadata["reasoning_models"] == [model_name]

    @pytest.mark.parametrize(
        ("provider", "model_name"),
        [("OpenAI", "gpt-4o"), ("OpenAI", "gpt-4o-mini"), ("CustomProvider", "custom-model")],
    )
    def test_should_not_mark_non_reasoning_or_unknown_models(self, provider, model_name):
        metadata = build_model_config(provider, model_name)[0]["metadata"]
        assert "reasoning" not in metadata
        assert "reasoning_models" not in metadata

    @pytest.mark.parametrize("model_name", ["gpt-5.4", "gpt-5.4-mini"])
    def test_get_llm_should_omit_temperature_for_reasoning_config(self, model_name, monkeypatch):
        from lfx.base.models import unified_models
        from lfx.base.models.unified_models import get_llm

        captured: dict = {}

        class _DummyModel:
            def __init__(self, **kwargs):
                captured.update(kwargs)

        monkeypatch.setattr(unified_models, "get_model_class", lambda _name: _DummyModel)
        monkeypatch.setattr(unified_models, "get_api_key_for_provider", lambda *_args, **_kwargs: "dummy-key")
        monkeypatch.setattr(unified_models, "get_all_variables_for_provider", lambda *_args, **_kwargs: {})

        get_llm(
            model=build_model_config("OpenAI", model_name),
            user_id=None,
            api_key="dummy-key",
            temperature=0.1,
            stream=False,
        )

        assert captured["model"] == model_name
        assert "temperature" not in captured

    def test_get_llm_should_keep_temperature_for_non_reasoning_config(self, monkeypatch):
        from lfx.base.models import unified_models
        from lfx.base.models.unified_models import get_llm

        captured: dict = {}

        class _DummyModel:
            def __init__(self, **kwargs):
                captured.update(kwargs)

        monkeypatch.setattr(unified_models, "get_model_class", lambda _name: _DummyModel)
        monkeypatch.setattr(unified_models, "get_api_key_for_provider", lambda *_args, **_kwargs: "dummy-key")
        monkeypatch.setattr(unified_models, "get_all_variables_for_provider", lambda *_args, **_kwargs: {})

        get_llm(
            model=build_model_config("OpenAI", "gpt-4o"),
            user_id=None,
            api_key="dummy-key",
            temperature=0.1,
            stream=False,
        )

        assert captured["model"] == "gpt-4o"
        assert captured["temperature"] == 0.1
