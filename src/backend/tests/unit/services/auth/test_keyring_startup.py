"""Every startup path validates the keyring before it goes on: the API and the trigger listener alike.

Both paths call ``keyring.check_and_log``, so the checks themselves are tested through it.
"""

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from cryptography.fernet import Fernet
from langflow.services import utils
from langflow.services.auth import keyring
from langflow.services.auth.keyring import KeyringError, secret_key_id
from langflow.services.triggers.listeners import providers, runtime
from lfx.services.settings.auth import AuthSettings
from lfx.services.settings.constants import MINIMUM_SECRET_KEY_LENGTH, SHORT_SECRET_KEY_WARNING
from pydantic import SecretStr
from structlog import make_filtering_bound_logger, wrap_logger
from structlog.testing import LogCapture


def _new_key() -> str:
    return Fernet.generate_key().decode()


def _service(
    tmp_path,
    active: str,
    fallbacks: str = "",
    *,
    key_mode: str = "derived",
    signing_key: str = "",
    signing_fallbacks: str = "",
):
    settings = AuthSettings(CONFIG_DIR=str(tmp_path))
    settings.SECRET_KEY = SecretStr(active)
    settings.SECRET_KEY_FALLBACKS = SecretStr(fallbacks)
    settings.SECRET_KEY_MODE = key_mode
    settings.TOKEN_SIGNING_KEY = SecretStr(signing_key)
    settings.TOKEN_SIGNING_KEY_FALLBACKS = SecretStr(signing_fallbacks)
    return SimpleNamespace(auth_settings=settings)


def _capture_logs(monkeypatch) -> LogCapture:
    capture = LogCapture()
    test_logger = wrap_logger(
        logging.getLogger(__name__), processors=[capture], wrapper_class=make_filtering_bound_logger(logging.DEBUG)
    )
    monkeypatch.setattr("langflow.services.auth.keyring.logger", test_logger)
    return capture


@pytest.fixture
def refusing_keyring(monkeypatch):
    """A keyring check that refuses, recording the settings service it was given."""
    checked = []

    def refuse(settings_service):
        checked.append(settings_service)
        msg = "LANGFLOW_SECRET_KEY_FALLBACKS entry (fallback 1) is not a usable key."
        raise KeyringError(msg)

    monkeypatch.setattr(keyring, "check_and_log", refuse)
    return checked


async def test_initialize_services_refuses_a_bad_fallback(monkeypatch, refusing_keyring):
    register = Mock()
    adapters = Mock()
    monkeypatch.setattr(utils, "register_all_service_factories", register)
    monkeypatch.setattr(utils, "register_builtin_adapters", adapters)

    with pytest.raises(KeyringError, match="fallback 1"):
        await utils.initialize_services()

    register.assert_called_once_with()
    assert refusing_keyring == [utils.get_settings_service()]
    adapters.assert_not_called()


async def test_listener_boot_refuses_a_bad_fallback(monkeypatch, refusing_keyring):
    order = []
    monkeypatch.setattr(utils, "initialize_settings_service", lambda: order.append("settings"))
    monkeypatch.setattr(utils, "register_all_service_factories", lambda: order.append("factories"))
    trigger_providers = Mock()
    monkeypatch.setattr(providers, "load_installed_trigger_providers", trigger_providers)
    adapters = Mock()
    monkeypatch.setattr(runtime, "register_builtin_adapters", adapters)
    verify_schema = AsyncMock()
    monkeypatch.setattr(runtime, "verify_schema", verify_schema)

    with pytest.raises(KeyringError, match="fallback 1"):
        await runtime.boot_services()

    assert order == ["settings", "factories"]
    assert refusing_keyring == [utils.get_settings_service()]
    trigger_providers.assert_not_called()
    adapters.assert_not_called()
    verify_schema.assert_not_awaited()


def test_legacy_mode_with_a_signing_key_stops_startup(tmp_path):
    signing_key = _new_key()
    service = _service(tmp_path, _new_key(), key_mode="legacy", signing_key=signing_key)
    with pytest.raises(KeyringError) as error:
        keyring.check_and_log(service)
    assert error.value.setting == "LANGFLOW_SECRET_KEY_MODE"
    assert signing_key not in str(error.value)

    # Either one alone is fine.
    keyring.check_and_log(_service(tmp_path, _new_key(), key_mode="legacy"))
    keyring.check_and_log(_service(tmp_path, _new_key(), signing_key=signing_key))


@pytest.mark.parametrize("with_signing_key", [True, False], ids=["signing-key", "secret-key"])
def test_signing_fallback_equal_to_the_active_root_stops_startup(tmp_path, with_signing_key):
    secret, signing_key, other = _new_key(), _new_key(), _new_key()
    active_root = signing_key if with_signing_key else secret
    service = _service(
        tmp_path,
        secret,
        signing_key=signing_key if with_signing_key else "",
        signing_fallbacks=f"{other},,{active_root}",
    )
    with pytest.raises(KeyringError, match=r"\(fallback 2\)") as error:
        keyring.check_and_log(service)
    assert error.value.setting == "LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS"
    assert active_root not in str(error.value)


def test_startup_line_names_mode_and_signing_key_ids_and_no_key(tmp_path, monkeypatch):
    capture = _capture_logs(monkeypatch)
    secret, old_secret, signing_key, old_signing_key = _new_key(), _new_key(), _new_key(), _new_key()
    keyring.check_and_log(
        _service(tmp_path, secret, old_secret, signing_key=signing_key, signing_fallbacks=f"{old_signing_key},{secret}")
    )
    keyring.check_and_log(_service(tmp_path, secret, old_secret, key_mode="legacy"))

    infos = [entry["event"] for entry in capture.entries if entry["log_level"] == "info"]
    assert infos == [
        f"Secret keyring: mode derived; active key ID {secret_key_id(secret)}; "
        f"fallback key IDs: {secret_key_id(old_secret)}; token-signing active key ID {secret_key_id(signing_key)}; "
        f"token-signing fallback key IDs: {secret_key_id(old_signing_key)}, {secret_key_id(secret)}",
        # Without a token-signing key, the secret key and its fallbacks sign and verify tokens.
        f"Secret keyring: mode legacy; active key ID {secret_key_id(secret)}; "
        f"fallback key IDs: {secret_key_id(old_secret)}; token-signing active key ID {secret_key_id(secret)}; "
        f"token-signing fallback key IDs: {secret_key_id(old_secret)}",
    ]
    output = repr(capture.entries)
    for key in (secret, old_secret, signing_key, old_signing_key):
        assert key not in output
    assert not [entry for entry in capture.entries if entry["log_level"] == "warning"]


def test_short_signing_key_warns(tmp_path, monkeypatch):
    capture = _capture_logs(monkeypatch)
    short = "s" * (MINIMUM_SECRET_KEY_LENGTH - 1)
    keyring.check_and_log(_service(tmp_path, _new_key(), signing_key=short))
    warnings = [entry["event"] for entry in capture.entries if entry["log_level"] == "warning"]
    assert warnings == [
        "LANGFLOW_TOKEN_SIGNING_KEY is shorter than 32 characters. It still signs and verifies tokens, but a short "
        "key is easier to guess. Replace it with a longer key by following the token-signing key rotation steps."
    ]
    assert SHORT_SECRET_KEY_WARNING not in warnings
    assert short not in repr(capture.entries)

    capture.entries.clear()
    keyring.check_and_log(_service(tmp_path, _new_key(), signing_key="s" * MINIMUM_SECRET_KEY_LENGTH))
    assert not [entry for entry in capture.entries if entry["log_level"] == "warning"]


def test_signing_key_with_whitespace_warns_by_id(tmp_path, monkeypatch):
    capture = _capture_logs(monkeypatch)
    signing_key, old_signing_key = _new_key() + "\n", " " + _new_key()
    keyring.check_and_log(_service(tmp_path, _new_key(), signing_key=signing_key, signing_fallbacks=old_signing_key))
    warnings = [entry["event"] for entry in capture.entries if entry["log_level"] == "warning"]
    assert len(warnings) == 2
    assert secret_key_id(signing_key) in warnings[0]
    assert secret_key_id(old_signing_key) in warnings[1]
    output = repr(capture.entries)
    assert signing_key.strip() not in output
    assert old_signing_key.strip() not in output


_BLANK_SIGNING_KEY_WARNING = (
    "LANGFLOW_TOKEN_SIGNING_KEY is set but blank, so it is ignored and the secret key signs tokens."
)


@pytest.mark.parametrize("blank", [" ", "\n", " \t\n"], ids=["space", "newline", "mixed"])
def test_blank_signing_key_warns_that_it_is_ignored(tmp_path, monkeypatch, blank):
    capture = _capture_logs(monkeypatch)
    secret = _new_key()
    service = _service(tmp_path, secret, signing_key=blank)
    keyring.check_and_log(service)
    warnings = [entry["event"] for entry in capture.entries if entry["log_level"] == "warning"]
    assert warnings == [_BLANK_SIGNING_KEY_WARNING]
    # It is still treated as unset: the secret key signs.
    assert keyring.token_signing_roots(service) == (secret,)


def test_signing_key_equal_to_the_secret_key_warns_without_the_key(tmp_path, monkeypatch):
    capture = _capture_logs(monkeypatch)
    secret = _new_key()
    keyring.check_and_log(_service(tmp_path, secret, signing_key=secret))
    warnings = [entry["event"] for entry in capture.entries if entry["log_level"] == "warning"]
    assert warnings == [
        "LANGFLOW_TOKEN_SIGNING_KEY is the same as LANGFLOW_SECRET_KEY, so token signing is not separated from "
        "encryption. Give LANGFLOW_TOKEN_SIGNING_KEY a key of its own by following the token-signing key steps."
    ]
    assert secret not in repr(capture.entries)

    capture.entries.clear()
    keyring.check_and_log(_service(tmp_path, secret, signing_key=_new_key()))
    assert not [entry for entry in capture.entries if entry["log_level"] == "warning"]


def test_empty_signing_key_does_not_warn(tmp_path, monkeypatch):
    capture = _capture_logs(monkeypatch)
    keyring.check_and_log(_service(tmp_path, _new_key(), signing_key=""))
    assert not [entry for entry in capture.entries if entry["log_level"] == "warning"]


def test_startup_refuses_an_unusable_active_key(tmp_path):
    bad_key = "x" * 40
    with pytest.raises(KeyringError, match="LANGFLOW_SECRET_KEY is unusable") as error:
        keyring.check_and_log(_service(tmp_path, bad_key))
    assert bad_key not in str(error.value)
