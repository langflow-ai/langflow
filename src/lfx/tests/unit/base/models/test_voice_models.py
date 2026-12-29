import pytest
from lfx.base.models import voice_provider
from lfx.base.models.model_utils import replace_with_live_models
from lfx.base.models.unified_models import get_unified_models_detailed, model_catalog
from lfx.base.models.voice_constants import VOICE_MODELS_DETAILED

VARIABLES = {"OPENAI_API_KEY": "sk-own"}  # pragma: allowlist secret


def _rows(monkeypatch, *, enabled, **filters):
    monkeypatch.setattr(model_catalog, "voice_assistant_enabled", lambda: enabled)
    return [
        (provider["provider"], model)
        for provider in get_unified_models_detailed(**filters)
        for model in provider["models"]
    ]


def _voice(rows):
    return [model for _, model in rows if model["metadata"].get("model_type") == "voice"]


def test_voice_models_are_listed_only_while_the_assistant_is_on(monkeypatch):
    assert _voice(_rows(monkeypatch, enabled=False, model_type="voice")) == []
    listed = _voice(_rows(monkeypatch, enabled=True, model_type="voice"))
    assert [model["model_name"] for model in listed] == [row["name"] for row in VOICE_MODELS_DETAILED]


def test_a_voice_model_never_joins_language_models_or_defaults(monkeypatch):
    assert _voice(_rows(monkeypatch, enabled=True, model_type="llm")) == []
    assert _voice(_rows(monkeypatch, enabled=True, only_defaults=True)) == []


def test_turning_the_assistant_on_changes_no_other_model(monkeypatch):
    off = _rows(monkeypatch, enabled=False)
    on = [row for row in _rows(monkeypatch, enabled=True) if row[1]["metadata"].get("model_type") != "voice"]
    assert on == off


def test_a_live_listing_never_answers_for_voice_models():
    models = [{"provider": "OpenAI", "models": [{"model_name": "gpt-live-1.2", "metadata": {"model_type": "voice"}}]}]
    assert replace_with_live_models(models, "user", {"OpenAI"}, "voice") == models


def test_an_endpoint_needs_a_key():
    with pytest.raises(ValueError, match="API key"):
        voice_provider.resolve_voice_endpoint({})


def test_an_endpoint_hides_the_key_from_logs():
    assert "sk-own" not in repr(voice_provider.resolve_voice_endpoint(VARIABLES))


def test_a_private_base_url_is_refused(monkeypatch):
    monkeypatch.setenv("LANGFLOW_SSRF_PROTECTION_ENABLED", "true")
    monkeypatch.delenv("LANGFLOW_SSRF_ALLOWED_HOSTS", raising=False)
    with pytest.raises(ValueError, match="SSRF"):
        voice_provider.resolve_voice_endpoint({**VARIABLES, "OPENAI_BASE_URL": "https://169.254.169.254/v1"})


def test_an_unknown_voice_model_is_refused_before_any_request():
    with pytest.raises(ValueError, match="no voice model"):
        voice_provider.validate_voice_model_key("OpenAI", VARIABLES, "gpt-realtime-2.1")
