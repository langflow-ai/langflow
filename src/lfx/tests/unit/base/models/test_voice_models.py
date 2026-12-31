import pytest
from lfx.base.models import voice_account, voice_provider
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


def test_an_unknown_account_keeps_the_shipped_voice_model(monkeypatch):
    monkeypatch.setattr(voice_account, "list_account_models", lambda _variables: None)
    models = [{"provider": "OpenAI", "models": [{"model_name": "gpt-live-1.2", "metadata": {"model_type": "voice"}}]}]
    listed = replace_with_live_models(models, "user", {"OpenAI"}, "voice")
    assert [row["model_name"] for row in listed[0]["models"]] == ["gpt-live-1.2"]


def test_no_account_is_asked_while_the_catalog_shows_no_voice_model(monkeypatch):
    monkeypatch.setattr(voice_account, "list_account_models", lambda _variables: pytest.fail("asked"))
    models = [{"provider": "OpenAI", "models": [{"model_name": "gpt-x", "metadata": {"model_type": "llm"}}]}]
    voice_account.add_account_voice_models(models, "user", {"OpenAI"})


@pytest.mark.parametrize(
    ("chosen", "account", "blocked", "expected"),
    [
        ("gpt-6.1-terra", None, set(), "gpt-6.1-terra"),
        ("gpt-6.1-terra", {"gpt-6.1-terra": None, "gpt-7-terra": None}, set(), "gpt-6.1-terra"),
        (
            "gpt-6.1-terra",
            {"gpt-6.10-terra": None, "gpt-6.9-terra": None},
            set(),
            "gpt-6.10-terra",
        ),
        ("gpt-6.1-terra", {"gpt-9-astra": None, "gpt-6-sol": None}, set(), "gpt-6-sol"),
        ("gpt-6.1-terra", {"gpt-6.1-terra": None, "gpt-6-sol": None}, {"gpt-6.1-terra"}, "gpt-6-sol"),
        ("gpt-6.1-terra", None, {"gpt-6.1-terra"}, None),
        ("gpt-6.1-terra", {}, set(), "gpt-6.1-terra"),
    ],
)
def test_the_closest_action_model_takes_over(chosen, account, blocked, expected):
    assert voice_account.usable_action_model(account, chosen, lambda name: name not in blocked) == expected


@pytest.mark.parametrize(
    "name", ["gpt-live-1", "gpt-live-1.1", "gpt-live-transcribe", "gpt-live-1.2-mini", "gpt-realtime-2"]
)
def test_other_speech_models_are_not_voice_models(name):
    assert not voice_account.is_voice_model(name)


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
