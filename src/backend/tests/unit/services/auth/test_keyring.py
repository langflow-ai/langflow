"""Tests for the encryption keyring: active key, fallbacks, key IDs, and startup checks."""

import hashlib
import hmac
import logging
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet, InvalidToken
from langflow.services.auth.keyring import (
    KeyringError,
    check_and_log,
    decryptor,
    encryptor,
    parse_secret_fallbacks,
    secret_key_id,
    secret_keys,
    validate,
)
from langflow.services.auth.utils import _ensure_legacy_fernet_key, ensure_fernet_key
from lfx.services.settings.auth import AuthSettings
from pydantic import SecretStr
from structlog import make_filtering_bound_logger, wrap_logger
from structlog.testing import LogCapture


def _settings_service(tmp_path, active: str, fallbacks: str = ""):
    settings = AuthSettings(CONFIG_DIR=str(tmp_path))
    settings.SECRET_KEY = SecretStr(active)
    settings.SECRET_KEY_FALLBACKS = SecretStr(fallbacks)
    return SimpleNamespace(auth_settings=settings, settings=SimpleNamespace(config_dir=str(tmp_path)))


def _new_key() -> str:
    return Fernet.generate_key().decode()


def test_parse_keeps_entries_verbatim_and_drops_blank_ones():
    assert parse_secret_fallbacks("a,b, c,,\n") == ("a", "b", " c")


def test_secret_key_id_is_hmac_prefix():
    expected = hmac.new(b"langflow/keyring/key-id/v1", b"k" * 40, hashlib.sha256).hexdigest()[:16]
    assert secret_key_id("k" * 40) == expected


def test_secret_keys_active_first_then_fallbacks(tmp_path):
    active, old = _new_key(), _new_key()
    assert secret_keys(_settings_service(tmp_path, active, old)) == (active, old)


def test_encryptor_uses_active_key_only(tmp_path):
    active, old = _new_key(), _new_key()
    token = encryptor(_settings_service(tmp_path, active, old)).encrypt(b"value")
    assert Fernet(ensure_fernet_key(active)).decrypt(token) == b"value"
    with pytest.raises(InvalidToken):
        Fernet(ensure_fernet_key(old)).decrypt(token)


def test_decryptor_opens_values_under_each_fallback(tmp_path):
    active, old_one, old_two = _new_key(), _new_key(), _new_key()
    service = _settings_service(tmp_path, active, f"{old_one},{old_two}")
    for key in (active, old_one, old_two):
        token = Fernet(ensure_fernet_key(key)).encrypt(b"value")
        assert decryptor(service).decrypt(token) == b"value"


def test_decryptor_opens_pre_1_10_1_value_under_short_fallback(tmp_path):
    token = Fernet(_ensure_legacy_fernet_key("short-old")).encrypt(b"value")
    service = _settings_service(tmp_path, _new_key(), "short-old")
    assert decryptor(service).decrypt(token) == b"value"


def test_decryptor_rejects_unknown_key(tmp_path):
    token = Fernet(Fernet.generate_key()).encrypt(b"value")
    service = _settings_service(tmp_path, _new_key(), _new_key())
    with pytest.raises(InvalidToken):
        decryptor(service).decrypt(token)


def test_validate_accepts_valid_fallbacks(tmp_path):
    validate(_settings_service(tmp_path, _new_key(), f"{_new_key()},{_new_key()}"))


def test_validate_rejects_fallback_equal_to_active(tmp_path):
    active = _new_key()
    with pytest.raises(KeyringError, match="fallback 1"):
        validate(_settings_service(tmp_path, active, active))


def test_validate_rejects_unusable_fallback(tmp_path):
    bad = "x" * 40
    with pytest.raises(KeyringError) as excinfo:
        validate(_settings_service(tmp_path, _new_key(), bad))
    assert "fallback 1" in str(excinfo.value)
    assert bad not in str(excinfo.value)


def test_same_key_with_newline_matches_as_active_and_fallback(tmp_path):
    base = _new_key()
    key = base + "\n"
    as_active = _settings_service(tmp_path, key)
    token = encryptor(as_active).encrypt(b"value")
    as_fallback = _settings_service(tmp_path, _new_key(), key)
    assert decryptor(as_fallback).decrypt(token) == b"value"
    assert secret_key_id(secret_keys(as_active)[0]) == secret_key_id(secret_keys(as_fallback)[1])


def test_check_and_log_names_key_ids_only(tmp_path, monkeypatch):
    active, old = _new_key(), _new_key()
    capture = LogCapture()
    test_logger = wrap_logger(
        logging.getLogger(__name__), processors=[capture], wrapper_class=make_filtering_bound_logger(logging.DEBUG)
    )
    monkeypatch.setattr("langflow.services.auth.keyring.logger", test_logger)
    check_and_log(_settings_service(tmp_path, active, old))
    output = repr(capture.entries)
    assert secret_key_id(active) in output
    assert secret_key_id(old) in output
    assert active not in output
    assert old not in output
    assert not [e for e in capture.entries if e["log_level"] == "warning"]


def test_check_and_log_warns_on_whitespace_key_without_printing_it(tmp_path, monkeypatch):
    base = _new_key()
    key = base + "\n"
    capture = LogCapture()
    test_logger = wrap_logger(
        logging.getLogger(__name__), processors=[capture], wrapper_class=make_filtering_bound_logger(logging.DEBUG)
    )
    monkeypatch.setattr("langflow.services.auth.keyring.logger", test_logger)
    check_and_log(_settings_service(tmp_path, _new_key(), key))
    warnings = [e for e in capture.entries if e["log_level"] == "warning"]
    assert len(warnings) == 1
    assert secret_key_id(key) in repr(warnings)
    assert base not in repr(capture.entries)
