import pytest
from lfx.services.settings.auth import AuthSettings
from pydantic import ValidationError


def test_fallbacks_default_empty(tmp_path, monkeypatch):
    monkeypatch.delenv("LANGFLOW_SECRET_KEY_FALLBACKS", raising=False)
    monkeypatch.delenv("LANGFLOW_PUBLIC_KEY_FALLBACKS", raising=False)
    settings = AuthSettings(CONFIG_DIR=str(tmp_path))
    assert settings.SECRET_KEY_FALLBACKS.get_secret_value() == ""
    assert settings.PUBLIC_KEY_FALLBACKS == ""


def test_secret_fallbacks_read_from_env_verbatim(tmp_path, monkeypatch):
    monkeypatch.setenv("LANGFLOW_SECRET_KEY_FALLBACKS", "a,b")
    settings = AuthSettings(CONFIG_DIR=str(tmp_path))
    assert settings.SECRET_KEY_FALLBACKS.get_secret_value() == "a,b"


def test_fallbacks_never_written_to_config_dir(tmp_path, monkeypatch):
    secret_fallbacks = ",".join(["fallback-secret-" + "one", "fallback-secret-" + "two"])
    public_fallbacks = "fallback-public-marker"
    monkeypatch.setenv("LANGFLOW_SECRET_KEY_FALLBACKS", secret_fallbacks)
    monkeypatch.setenv("LANGFLOW_PUBLIC_KEY_FALLBACKS", public_fallbacks)
    AuthSettings(CONFIG_DIR=str(tmp_path))
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert files, "the active key is still persisted"
    for path in files:
        content = path.read_text(errors="ignore")
        assert "fallback-secret" not in content
        assert "fallback-public-marker" not in content


def test_secret_key_mode_defaults_to_derived(tmp_path, monkeypatch):
    monkeypatch.delenv("LANGFLOW_SECRET_KEY_MODE", raising=False)
    settings = AuthSettings(CONFIG_DIR=str(tmp_path))
    assert settings.SECRET_KEY_MODE == "derived"  # noqa: S105  # pragma: allowlist secret


def test_secret_key_mode_reads_legacy_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("LANGFLOW_SECRET_KEY_MODE", "legacy")
    settings = AuthSettings(CONFIG_DIR=str(tmp_path))
    assert settings.SECRET_KEY_MODE == "legacy"  # noqa: S105  # pragma: allowlist secret


def test_secret_key_mode_rejects_other_values(tmp_path, monkeypatch):
    monkeypatch.setenv("LANGFLOW_SECRET_KEY_MODE", "fernet")  # pragma: allowlist secret
    with pytest.raises(ValidationError):
        AuthSettings(CONFIG_DIR=str(tmp_path))


def test_token_signing_settings_default_empty(tmp_path, monkeypatch):
    monkeypatch.delenv("LANGFLOW_TOKEN_SIGNING_KEY", raising=False)
    monkeypatch.delenv("LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS", raising=False)
    settings = AuthSettings(CONFIG_DIR=str(tmp_path))
    assert settings.TOKEN_SIGNING_KEY.get_secret_value() == ""
    assert settings.TOKEN_SIGNING_KEY_FALLBACKS.get_secret_value() == ""


def test_token_signing_settings_read_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("LANGFLOW_TOKEN_SIGNING_KEY", " signing key ")
    monkeypatch.setenv("LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS", "old-one,old-two")
    settings = AuthSettings(CONFIG_DIR=str(tmp_path))
    assert settings.TOKEN_SIGNING_KEY.get_secret_value() == " signing key "
    assert settings.TOKEN_SIGNING_KEY_FALLBACKS.get_secret_value() == "old-one,old-two"


def test_token_signing_key_is_not_written_to_config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("LANGFLOW_TOKEN_SIGNING_KEY", "token-signing-" + "marker-one")
    monkeypatch.setenv("LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS", "token-signing-" + "marker-two")
    AuthSettings(CONFIG_DIR=str(tmp_path))
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert files, "the active key is still persisted"
    for path in files:
        content = path.read_text(errors="ignore")
        assert "token-signing-marker" not in content


def test_token_signing_key_repr_hides_value(tmp_path, monkeypatch):
    monkeypatch.setenv("LANGFLOW_TOKEN_SIGNING_KEY", "repr-hidden-" + "marker-one")
    monkeypatch.setenv("LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS", "repr-hidden-" + "marker-two")
    settings = AuthSettings(CONFIG_DIR=str(tmp_path))
    assert "repr-hidden-marker" not in repr(settings)
