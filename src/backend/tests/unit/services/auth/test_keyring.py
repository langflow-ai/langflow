"""Tests for the encryption keyring: active key, fallbacks, key IDs, and startup checks."""

import base64
import hashlib
import hmac
import logging
import os
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from langflow.services.auth.keyring import (
    KeyringError,
    check_and_log,
    decryptor,
    encryptor,
    mode,
    parse_secret_fallbacks,
    secret_key_id,
    secret_keys,
    validate,
)
from langflow.services.auth.utils import (
    _ensure_legacy_fernet_key,
    ensure_fernet_key,
    get_fernet,
    get_fernet_for_decryption,
)
from langflow.services.secrets import formats
from lfx.services.settings.auth import AuthSettings
from pydantic import SecretStr
from structlog import make_filtering_bound_logger, wrap_logger
from structlog.testing import LogCapture


def _settings_service(tmp_path, active: str, fallbacks: str = "", *, key_mode: str | None = None):
    settings = AuthSettings(CONFIG_DIR=str(tmp_path))
    settings.SECRET_KEY = SecretStr(active)
    settings.SECRET_KEY_FALLBACKS = SecretStr(fallbacks)
    if key_mode is not None:
        settings.SECRET_KEY_MODE = key_mode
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


def test_mode_defaults_to_derived(tmp_path):
    assert mode(_settings_service(tmp_path, _new_key())) == "derived"
    # Auth settings without the attribute are derived too.
    assert mode(SimpleNamespace(auth_settings=SimpleNamespace())) == "derived"


def test_mode_reads_legacy(tmp_path):
    assert mode(_settings_service(tmp_path, _new_key(), key_mode="legacy")) == "legacy"


def test_encryptor_writes_v2_in_derived_mode(tmp_path):
    active = _new_key()
    value = encryptor(_settings_service(tmp_path, active)).encrypt(b"x")
    assert value.startswith(b"lf:v2:" + secret_key_id(active).encode() + b":")
    assert formats.value_format(value.decode()) == formats.AES_256_GCM
    assert formats.decrypt_v2(value.decode(), (active,)) == (b"x", 0)


def test_encryptor_writes_fernet_in_legacy_mode(tmp_path):
    active = _new_key()
    token = encryptor(_settings_service(tmp_path, active, key_mode="legacy")).encrypt(b"x")
    assert formats.value_format(token.decode()) == "fernet"
    assert Fernet(ensure_fernet_key(active)).decrypt(token) == b"x"


def test_encryptor_uses_active_key_only_in_legacy_mode(tmp_path):
    active, old = _new_key(), _new_key()
    token = encryptor(_settings_service(tmp_path, active, old, key_mode="legacy")).encrypt(b"value")
    assert Fernet(ensure_fernet_key(active)).decrypt(token) == b"value"
    with pytest.raises(InvalidToken):
        Fernet(ensure_fernet_key(old)).decrypt(token)


def test_encryptor_never_uses_a_fallback(tmp_path):
    active, old = _new_key(), _new_key()
    value = encryptor(_settings_service(tmp_path, active, old)).encrypt(b"value")
    assert formats.v2_key_id(value.decode()) == secret_key_id(active)
    # A keyring that holds only the fallback cannot open it.
    with pytest.raises(InvalidToken):
        decryptor(_settings_service(tmp_path, old)).decrypt(value)


@pytest.mark.parametrize(("writer", "reader"), [("derived", "legacy"), ("legacy", "derived")])
def test_each_mode_reads_what_the_other_wrote(tmp_path, writer, reader):
    active = _new_key()
    value = encryptor(_settings_service(tmp_path, active, key_mode=writer)).encrypt(b"value")
    assert decryptor(_settings_service(tmp_path, active, key_mode=reader)).decrypt(value) == b"value"


@pytest.mark.parametrize("key_mode", ["derived", "legacy"])
def test_encryptor_raises_value_error_for_an_unusable_key(tmp_path, key_mode):
    bad = "x" * 40
    with pytest.raises(ValueError, match="Fernet key must be") as excinfo:
        encryptor(_settings_service(tmp_path, bad, key_mode=key_mode))
    assert bad not in str(excinfo.value)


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


def test_decryptor_opens_a_v2_value_under_the_active_key(tmp_path):
    active = _new_key()
    value = formats.encrypt_v2(b"sk-123", active)
    assert decryptor(_settings_service(tmp_path, active, _new_key())).decrypt(value) == b"sk-123"


def test_decryptor_opens_a_v2_value_under_a_fallback(tmp_path):
    old_one, old_two = _new_key(), _new_key()
    service = _settings_service(tmp_path, _new_key(), f"{old_one},{old_two}")
    for key in (old_one, old_two):
        assert decryptor(service).decrypt(formats.encrypt_v2(b"sk-123", key)) == b"sk-123"


def test_decryptor_still_opens_fernet_under_active_fallback_and_legacy_short_key(tmp_path):
    active, old = _new_key(), _new_key()
    service = _settings_service(tmp_path, active, f"{old},short-old")
    tokens = (
        Fernet(ensure_fernet_key(active)).encrypt(b"value"),
        Fernet(ensure_fernet_key(old)).encrypt(b"value"),
        Fernet(ensure_fernet_key("short-old")).encrypt(b"value"),
        Fernet(_ensure_legacy_fernet_key("short-old")).encrypt(b"value"),
    )
    for token in tokens:
        assert decryptor(service).decrypt(token) == b"value"


def test_decryptor_accepts_str_and_bytes(tmp_path):
    active = _new_key()
    service = _settings_service(tmp_path, active)
    value = formats.encrypt_v2(b"sk-123", active)
    token = Fernet(ensure_fernet_key(active)).encrypt(b"sk-123")
    for stored in (value, value.encode(), token, token.decode()):
        assert decryptor(service).decrypt(stored) == b"sk-123"


@pytest.mark.parametrize(
    "token",
    [
        b"\xff\xfe" + b"lf:v2:",
        b"lf:v2:" + b"\xff\xfe",
        # Text that is not ASCII is neither format, whether it arrives as str or as UTF-8 bytes.
        "gAAAAA" + "é",
        ("gAAAAA" + "é").encode(),
        "lf:v2:" + "é",
    ],
)
def test_decryptor_raises_invalid_token_for_non_utf8_bytes(tmp_path, token):
    service = _settings_service(tmp_path, _new_key())
    with pytest.raises(InvalidToken):
        decryptor(service).decrypt(token)


def test_decryptor_unknown_key_id_raises_and_logs_the_id_and_no_key(tmp_path, monkeypatch):
    retired, active, old = _new_key(), _new_key(), _new_key()
    value = formats.encrypt_v2(b"sk-123", retired)
    capture = LogCapture()
    test_logger = wrap_logger(
        logging.getLogger(__name__), processors=[capture], wrapper_class=make_filtering_bound_logger(logging.DEBUG)
    )
    monkeypatch.setattr("langflow.services.auth.keyring.logger", test_logger)
    with pytest.raises(InvalidToken) as excinfo:
        decryptor(_settings_service(tmp_path, active, old)).decrypt(value)
    assert isinstance(excinfo.value, formats.UnknownKeyIdError)
    assert excinfo.value.key_id == secret_key_id(retired)
    warnings = [e for e in capture.entries if e["log_level"] == "warning"]
    assert len(warnings) == 1
    assert f"Stored value names key ID {secret_key_id(retired)}, which is not in the keyring" in warnings[0]["event"]
    output = repr(capture.entries)
    for secret in (retired, active, old, value):
        assert secret not in output


def test_short_root_reads_v2_and_pre_1_10_1_fernet(tmp_path):
    service = _settings_service(tmp_path, "short")
    assert decryptor(service).decrypt(formats.encrypt_v2(b"sk-123", "short")) == b"sk-123"
    assert decryptor(service).decrypt(Fernet(ensure_fernet_key("short")).encrypt(b"value")) == b"value"
    assert decryptor(service).decrypt(Fernet(_ensure_legacy_fernet_key("short")).encrypt(b"value")) == b"value"
    # An lf:v2: value under a short fallback opens too.
    as_fallback = _settings_service(tmp_path, _new_key(), "short")
    assert decryptor(as_fallback).decrypt(formats.encrypt_v2(b"sk-123", "short")) == b"sk-123"
    # The pre-1.10.1 derivation never applies to lf:v2:, so a value sealed with that key does not open.
    header = f"{formats.V2_PREFIX}{secret_key_id('short')}"
    nonce = os.urandom(12)
    legacy_key = base64.urlsafe_b64decode(_ensure_legacy_fernet_key("short"))
    sealed = AESGCM(legacy_key).encrypt(nonce, b"sk-123", header.encode())
    forged = f"{header}:{base64.urlsafe_b64encode(nonce + sealed).rstrip(b'=').decode()}"
    with pytest.raises(InvalidToken):
        decryptor(service).decrypt(forged)


def test_decryptor_raises_value_error_for_an_unusable_key(tmp_path):
    bad = "x" * 40
    with pytest.raises(ValueError, match="Fernet key must be") as excinfo:
        decryptor(_settings_service(tmp_path, bad))
    assert bad not in str(excinfo.value)


_GETTERS = pytest.mark.parametrize(
    "getter", [get_fernet, get_fernet_for_decryption], ids=["get_fernet", "get_fernet_for_decryption"]
)


@_GETTERS
@pytest.mark.parametrize(("key_mode", "written_format"), [("derived", formats.AES_256_GCM), ("legacy", formats.FERNET)])
def test_each_getter_encrypts_and_decrypts_like_the_released_fernet(tmp_path, getter, key_mode, written_format):
    # A released get_fernet returned a Fernet, which has both methods, so either getter's result must too.
    active, old = _new_key(), _new_key()
    cipher = getter(_settings_service(tmp_path, active, old, key_mode=key_mode))
    value = cipher.encrypt(b"sk-123")
    assert formats.value_format(value.decode()) == written_format
    assert cipher.decrypt(value) == b"sk-123"
    assert cipher.decrypt(value.decode()) == b"sk-123"
    # It writes under the active key only: a keyring that holds only the fallback cannot open the value.
    with pytest.raises(InvalidToken):
        decryptor(_settings_service(tmp_path, old)).decrypt(value)
    # It reads what the full decryptor reads: both formats, under the active key and each fallback.
    for key in (active, old):
        for stored in (formats.encrypt_v2(b"v", key), Fernet(ensure_fernet_key(key)).encrypt(b"v")):
            assert cipher.decrypt(stored) == b"v"
    with pytest.raises(InvalidToken):
        cipher.decrypt(formats.encrypt_v2(b"v", _new_key()))


@_GETTERS
def test_getters_refuse_fernets_ttl_keyword(tmp_path, getter):
    cipher = getter(_settings_service(tmp_path, _new_key()))
    token = cipher.encrypt(b"x")
    with pytest.raises(TypeError):
        cipher.decrypt(token, ttl=60)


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
