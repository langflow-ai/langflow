from lfx.services.settings.auth import AuthSettings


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
