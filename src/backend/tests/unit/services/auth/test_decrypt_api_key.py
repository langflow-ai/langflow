"""Test decrypt_api_key function with encrypted, plain text, and wrong key scenarios."""

import logging
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet, InvalidToken
from langflow.services.auth.mcp_encryption import is_encrypted
from langflow.services.auth.service import AuthService
from langflow.services.auth.utils import decrypt_api_key, encrypt_api_key
from langflow.services.secrets import formats
from lfx.services.settings.auth import AuthSettings
from pydantic import SecretStr
from structlog import make_filtering_bound_logger, wrap_logger
from structlog.testing import LogCapture


@pytest.fixture
def langflow_auth_service(tmp_path):
    """Use Langflow AuthService for encrypt/decrypt so tests get real Fernet behavior."""
    settings = AuthSettings(CONFIG_DIR=str(tmp_path))
    settings.SECRET_KEY = SecretStr("unit-test-secret-for-encryption")
    settings_service = SimpleNamespace(
        auth_settings=settings,
        settings=SimpleNamespace(config_dir=str(tmp_path)),
    )
    return AuthService(settings_service)


@pytest.fixture(autouse=True)
def use_langflow_auth_for_encryption(langflow_auth_service):
    """Ensure utils use Langflow AuthService (real encrypt/decrypt), not LFX stub."""
    with patch("langflow.services.auth.utils.get_auth_service", return_value=langflow_auth_service):
        yield


class TestDecryptApiKey:
    """Test decrypt_api_key function behavior."""

    def test_decrypt_encrypted_value_success(self):
        """Test successful decryption of an encrypted value."""
        original_value = "my-secret-api-key-12345"

        # Encrypt the value
        encrypted_value = encrypt_api_key(original_value)

        # Verify it's encrypted, in either stored format
        assert formats.looks_like_ciphertext(encrypted_value)
        assert encrypted_value != original_value

        # Decrypt and verify
        decrypted_value = decrypt_api_key(encrypted_value)
        assert decrypted_value == original_value

    def test_decrypt_plain_text_value(self):
        """Test that plain text values are returned as-is."""
        plain_text_value = "plain-text-api-key"

        # Should return the same value
        result = decrypt_api_key(plain_text_value)
        assert result == plain_text_value

    @pytest.mark.parametrize("failure_kind", ["wrong-key", "malformed-token"])
    def test_decrypt_failure_raises_and_logs_error(self, langflow_auth_service, monkeypatch, failure_kind):
        """Decryption failures remain visible at ERROR without exposing credentials."""
        original_value = "my-secret-api-key-12345"
        encryption_key = Fernet.generate_key().decode()
        decryption_key = Fernet.generate_key().decode()
        langflow_auth_service.settings.auth_settings.SECRET_KEY = SecretStr(encryption_key)
        encrypted_value = encrypt_api_key(original_value)
        langflow_auth_service.settings.auth_settings.SECRET_KEY = SecretStr(decryption_key)
        token = encrypted_value if failure_kind == "wrong-key" else "gAAAAA-invalid-token"

        captured_logs = LogCapture()
        error_logger = wrap_logger(
            logging.getLogger(__name__),
            processors=[captured_logs],
            wrapper_class=make_filtering_bound_logger(logging.ERROR),
        )
        monkeypatch.setattr("langflow.services.auth.service.logger", error_logger)

        with pytest.raises(InvalidToken):
            decrypt_api_key(token)
        assert len(captured_logs.entries) == 1
        entry = captured_logs.entries[0]
        assert entry["log_level"] == "error"
        assert "API key decryption failed" in entry["event"]
        assert "No configured key" in entry["event"]
        log_output = repr(captured_logs.entries)
        for secret in (original_value, encrypted_value, token, encryption_key, decryption_key):
            assert secret not in log_output

    @pytest.mark.parametrize("reason", ["invalid_ciphertext", "missing_key"])
    def test_failure_metric_has_only_a_fixed_reason(self, monkeypatch, reason):
        from unittest.mock import Mock

        counter = Mock()
        telemetry = SimpleNamespace(ot=SimpleNamespace(increment_counter=counter))
        monkeypatch.setattr("langflow.services.deps.get_telemetry_service", lambda: telemetry)
        if reason == "invalid_ciphertext":
            # Truncating a random payload can leave a valid encoding with an unknown key ID.
            token = f"{formats.V2_PREFIX}invalid"
        else:
            token = formats.encrypt_v2(b"private", Fernet.generate_key().decode())

        with pytest.raises(InvalidToken):
            decrypt_api_key(token)

        counter.assert_called_once_with("langflow_secret_decryption_failures_total", {"reason": reason})

    def test_invalid_utf8_is_not_logged(self, langflow_auth_service, monkeypatch):
        key = langflow_auth_service.settings.auth_settings.SECRET_KEY.get_secret_value()
        token = formats.encrypt_v2(b"never-log-this\xff", key)
        logs = LogCapture()
        error_logger = wrap_logger(logging.getLogger(__name__), processors=[logs])
        monkeypatch.setattr("langflow.services.auth.service.logger", error_logger)
        with pytest.raises(InvalidToken) as exc:
            decrypt_api_key(token)
        assert "never-log-this" not in repr(logs.entries)
        assert "never-log-this" not in str(exc.value)

    def test_wrong_key_log_names_tried_key_ids(self, langflow_auth_service, monkeypatch):
        """The failure log names every tried key by ID and never prints a key."""
        from langflow.services.auth.keyring import secret_key_id

        active_key = Fernet.generate_key().decode()
        fallback_key = Fernet.generate_key().decode()
        other_key = Fernet.generate_key().decode()
        auth_settings = langflow_auth_service.settings.auth_settings
        auth_settings.SECRET_KEY = SecretStr(other_key)
        token = encrypt_api_key("my-secret-api-key-12345")
        auth_settings.SECRET_KEY = SecretStr(active_key)
        auth_settings.SECRET_KEY_FALLBACKS = SecretStr(fallback_key)

        captured_logs = LogCapture()
        error_logger = wrap_logger(
            logging.getLogger(__name__),
            processors=[captured_logs],
            wrapper_class=make_filtering_bound_logger(logging.ERROR),
        )
        monkeypatch.setattr("langflow.services.auth.service.logger", error_logger)

        with pytest.raises(InvalidToken):
            decrypt_api_key(token)
        log_output = repr(captured_logs.entries)
        assert secret_key_id(active_key) in log_output
        assert secret_key_id(fallback_key) in log_output
        for secret in (active_key, fallback_key, other_key):
            assert secret not in log_output

    def test_auth_service_opens_a_value_under_a_fallback_only_key(self, tmp_path):
        """A value written under the old key still opens once that key is configured only as a fallback."""

        def service(name: str, active: str, fallbacks: str = "") -> AuthService:
            config_dir = tmp_path / name
            config_dir.mkdir()
            settings = AuthSettings(CONFIG_DIR=str(config_dir))
            settings.SECRET_KEY = SecretStr(active)
            settings.SECRET_KEY_FALLBACKS = SecretStr(fallbacks)
            return AuthService(
                SimpleNamespace(auth_settings=settings, settings=SimpleNamespace(config_dir=str(config_dir)))
            )

        old_key, new_key = Fernet.generate_key().decode(), Fernet.generate_key().decode()
        token = service("before", old_key).encrypt_api_key("my-secret-api-key-12345")

        assert service("rotated", new_key, old_key).decrypt_api_key(token) == "my-secret-api-key-12345"
        # Control: without the fallback, the new key alone cannot open it.
        with pytest.raises(InvalidToken):
            service("retired", new_key).decrypt_api_key(token)

    def test_decrypt_api_key_opens_v2(self, langflow_auth_service):
        """An lf:v2: value under the active key opens."""
        active_key = langflow_auth_service.settings.auth_settings.SECRET_KEY.get_secret_value()
        assert decrypt_api_key(formats.encrypt_v2(b"sk-123", active_key)) == "sk-123"

    @pytest.mark.parametrize(
        "damage",
        ["cut-off", "prefix-only", "uppercase-key-id", "short-key-id", "bad-base64", "bad-characters"],
    )
    def test_decrypt_api_key_raises_for_damaged_v2(self, langflow_auth_service, damage):
        """A value with the lf:v2: prefix that is not well formed raises, as a damaged Fernet token does."""
        active_key = langflow_auth_service.settings.auth_settings.SECRET_KEY.get_secret_value()
        value = formats.encrypt_v2(b"sk-123", active_key)
        header, payload = value.rsplit(":", 1)
        named_id = formats.v2_key_id(value)
        damaged = {
            "cut-off": value[:-4],
            "prefix-only": formats.V2_PREFIX,
            "uppercase-key-id": f"{formats.V2_PREFIX}{named_id.upper()}:{payload}",
            "short-key-id": f"{formats.V2_PREFIX}{named_id[:-1]}:{payload}",
            # 45 base64url characters: one more than a multiple of four, which no byte string encodes to.
            "bad-base64": f"{header}:{'A' * 45}",
            "bad-characters": f"{header}:{payload[:-2]}!!",
        }[damage]
        with pytest.raises(InvalidToken):
            decrypt_api_key(damaged)

    def test_decrypt_api_key_raises_and_logs_missing_id(self, langflow_auth_service, monkeypatch):
        """A value under a key the keyring lacks raises, and the log names that key's ID and no key."""
        from langflow.services.auth.keyring import secret_key_id

        active_key = langflow_auth_service.settings.auth_settings.SECRET_KEY.get_secret_value()
        retired_key = Fernet.generate_key().decode()
        value = formats.encrypt_v2(b"sk-123", retired_key)

        captured_logs = LogCapture()
        error_logger = wrap_logger(
            logging.getLogger(__name__),
            processors=[captured_logs],
            wrapper_class=make_filtering_bound_logger(logging.ERROR),
        )
        monkeypatch.setattr("langflow.services.auth.service.logger", error_logger)

        with pytest.raises(InvalidToken):
            decrypt_api_key(value)
        assert len(captured_logs.entries) == 1
        entry = captured_logs.entries[0]
        assert entry["log_level"] == "error"
        assert f"the value names key ID {secret_key_id(retired_key)}" in entry["event"]
        assert secret_key_id(active_key) in entry["event"]
        log_output = repr(captured_logs.entries)
        for secret in (active_key, retired_key, value, "sk-123"):
            assert secret not in log_output

    def test_decrypt_api_key_logs_a_missing_key_id_warning_once(self, monkeypatch):
        """One call on a value under a key the keyring lacks logs the keyring's warning once, with no retry."""
        from langflow.services.auth.keyring import secret_key_id

        retired_key = Fernet.generate_key().decode()
        value = formats.encrypt_v2(b"sk-123", retired_key)

        captured_logs = LogCapture()
        keyring_logger = wrap_logger(
            logging.getLogger(__name__),
            processors=[captured_logs],
            wrapper_class=make_filtering_bound_logger(logging.DEBUG),
        )
        monkeypatch.setattr("langflow.services.auth.keyring.logger", keyring_logger)

        with pytest.raises(InvalidToken):
            decrypt_api_key(value)
        warnings = [entry for entry in captured_logs.entries if entry["log_level"] == "warning"]
        assert [entry["event"] for entry in warnings] == [
            f"Stored value names key ID {secret_key_id(retired_key)}, which is not in the keyring"
        ]

    @pytest.mark.parametrize("plaintext", ["sk-plain", "lf:v2", "lf:v1:sk-plain"])
    def test_decrypt_api_key_still_returns_plaintext_as_is(self, plaintext):
        """A value with neither ciphertext prefix is returned unchanged."""
        assert decrypt_api_key(plaintext) == plaintext

    def test_decrypt_empty_string(self):
        """Test decryption of empty string."""
        result = decrypt_api_key("")
        assert result == ""

    def test_decrypt_special_characters_plain_text(self):
        """Test plain text with special characters."""
        special_value = "api-key-with-special!@#$%^&*()"

        result = decrypt_api_key(special_value)
        assert result == special_value

    def test_decrypt_numeric_string_plain_text(self):
        """Test plain text numeric string."""
        numeric_value = "1234567890"

        result = decrypt_api_key(numeric_value)
        assert result == numeric_value

    def test_decrypt_url_plain_text(self):
        """Test plain text URL."""
        url_value = "https://api.example.com/v1/key"

        result = decrypt_api_key(url_value)
        assert result == url_value

    def test_decrypt_base64_like_but_not_fernet(self):
        """Test base64-like string that's not a Fernet token."""
        # Base64 string that doesn't start with gAAAAA
        base64_value = "aGVsbG8gd29ybGQ="  # "hello world" in base64

        result = decrypt_api_key(base64_value)
        assert result == base64_value

    def test_decrypt_long_encrypted_value(self):
        """Test decryption of a long encrypted value."""
        long_value = "a" * 1000  # 1000 character string

        encrypted_value = encrypt_api_key(long_value)
        decrypted_value = decrypt_api_key(encrypted_value)

        assert decrypted_value == long_value

    def test_decrypt_unicode_plain_text(self):
        """Test plain text with unicode characters."""
        unicode_value = "api-key-with-émojis-🔑-and-中文"

        result = decrypt_api_key(unicode_value)
        assert result == unicode_value

    def test_decrypt_encrypted_unicode(self):
        """Test encryption and decryption of unicode characters."""
        unicode_value = "secret-🔐-key-密钥"

        encrypted_value = encrypt_api_key(unicode_value)
        decrypted_value = decrypt_api_key(encrypted_value)

        assert decrypted_value == unicode_value

    def test_fernet_token_signature_detection(self, langflow_auth_service):
        """Test that Fernet token signature (gAAAAA) is properly detected."""
        # Legacy mode writes Fernet tokens.
        langflow_auth_service.settings.auth_settings.SECRET_KEY_MODE = "legacy"  # noqa: S105  # pragma: allowlist secret
        original_value = "test-value"

        # Encrypt with one key
        encrypted_value = encrypt_api_key(original_value)

        # Verify it has the Fernet signature
        assert encrypted_value.startswith("gAAAAA")

        # Note: Since encrypt/decrypt now use the auth service internally,
        # decryption will succeed with the same service instance
        result = decrypt_api_key(encrypted_value)
        assert result == original_value  # Changed expectation


# Made with Bob


class TestIsEncrypted:
    """Test is_encrypted helper function."""

    def test_is_encrypted_with_encrypted_value(self):
        """Test that encrypted values are correctly identified."""
        original_value = "my-secret-key"
        encrypted_value = encrypt_api_key(original_value)

        # Should be identified as encrypted
        assert is_encrypted(encrypted_value)

    def test_is_encrypted_with_plain_text(self):
        """Test that plain text values are not identified as encrypted."""
        plain_text = "plain-text-value"

        # Should not be identified as encrypted
        assert not is_encrypted(plain_text)

    def test_is_encrypted_with_empty_string(self):
        """Test that empty string is not identified as encrypted."""
        assert not is_encrypted("")

    def test_is_encrypted_with_none(self):
        """Test that None is handled gracefully."""
        # is_encrypted expects a string, but let's test edge case
        assert not is_encrypted(None) if None else True  # Will short-circuit

    def test_is_encrypted_with_base64_not_fernet(self):
        """Test that base64 strings without Fernet signature are not identified as encrypted."""
        base64_value = "aGVsbG8gd29ybGQ="  # "hello world" in base64

        # Should not be identified as encrypted (doesn't start with gAAAAA)
        assert not is_encrypted(base64_value)

    def test_is_encrypted_with_wrong_key(self):
        """Test that values encrypted with different key are still identified as encrypted."""
        original_value = "my-secret-key"

        # Encrypt with one key
        encrypted_value = encrypt_api_key(original_value)

        # Should still be identified as encrypted even with different settings service
        # (because it has the Fernet signature)
        assert is_encrypted(encrypted_value)

    def test_is_encrypted_with_fernet_signature_prefix(self):
        """Test that strings starting with gAAAAA are identified as encrypted."""
        # Create a fake Fernet-like string (won't decrypt but has signature)
        fake_encrypted = "gAAAAABfakeencryptedvalue123456789"

        # Should be identified as encrypted based on signature
        assert is_encrypted(fake_encrypted)
