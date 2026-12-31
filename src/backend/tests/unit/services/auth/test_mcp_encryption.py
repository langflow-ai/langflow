"""Test MCP authentication encryption functionality."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from langflow.services.auth.mcp_encryption import (
    decrypt_auth_settings,
    decrypt_mcp_config,
    encrypt_auth_settings,
    encrypt_mcp_config,
    is_encrypted,
)
from langflow.services.auth.service import AuthService
from langflow.services.secrets import formats
from lfx.services.settings.auth import AuthSettings
from pydantic import SecretStr


@pytest.fixture
def mock_auth_service(tmp_path):
    """Create a real AuthService for testing encryption."""
    # Create real auth settings with a valid Fernet key
    valid_key = Fernet.generate_key()
    valid_key_str = valid_key.decode("utf-8")

    auth_settings = AuthSettings(CONFIG_DIR=str(tmp_path))
    auth_settings.SECRET_KEY = SecretStr(valid_key_str)

    settings_service = SimpleNamespace(
        auth_settings=auth_settings,
        settings=SimpleNamespace(config_dir=str(tmp_path)),
    )
    return AuthService(settings_service)


@pytest.fixture
def sample_auth_settings():
    """Sample auth settings with sensitive data."""
    return {
        "auth_type": "oauth",
        "oauth_host": "localhost",
        "oauth_port": "3000",
        "oauth_server_url": "http://localhost:3000",
        "oauth_callback_path": "/callback",
        "oauth_client_id": "my-client-id",
        "oauth_client_secret": "super-secret-password-123",  # pragma: allowlist secret
        "oauth_auth_url": "https://oauth.example.com/auth",
        "oauth_token_url": "https://oauth.example.com/token",
        "oauth_mcp_scope": "read write",
        "oauth_provider_scope": "user:email",
    }


class TestMCPEncryption:
    """Test MCP encryption functionality."""

    @patch("langflow.services.auth.utils.get_auth_service")
    def test_encrypt_auth_settings(self, mock_get_auth, mock_auth_service, sample_auth_settings):
        """Test that sensitive fields are encrypted."""
        mock_get_auth.return_value = mock_auth_service

        # Encrypt the settings
        encrypted = encrypt_auth_settings(sample_auth_settings)

        # Check that sensitive fields are encrypted
        assert encrypted is not None
        assert encrypted["oauth_client_secret"] != sample_auth_settings["oauth_client_secret"]

        # Check that non-sensitive fields remain unchanged
        assert encrypted["auth_type"] == sample_auth_settings["auth_type"]
        assert encrypted["oauth_host"] == sample_auth_settings["oauth_host"]
        assert encrypted["oauth_client_id"] == sample_auth_settings["oauth_client_id"]

    @patch("langflow.services.auth.utils.get_auth_service")
    def test_decrypt_auth_settings(self, mock_get_auth, mock_auth_service, sample_auth_settings):
        """Test that encrypted fields can be decrypted."""
        mock_get_auth.return_value = mock_auth_service

        # First encrypt the settings
        encrypted = encrypt_auth_settings(sample_auth_settings)

        # Then decrypt them
        decrypted = decrypt_auth_settings(encrypted)

        # Verify all fields match the original
        assert decrypted == sample_auth_settings

    def test_encrypt_none_returns_none(self):
        """Test that encrypting None returns None."""
        result = encrypt_auth_settings(None)
        assert result is None

    def test_decrypt_none_returns_none(self):
        """Test that decrypting None returns None."""
        result = decrypt_auth_settings(None)
        assert result is None

    def test_encrypt_empty_dict(self):
        """Test that encrypting empty dict returns empty dict."""
        result = encrypt_auth_settings({})
        assert result == {}

    @patch("langflow.services.auth.utils.get_auth_service")
    def test_idempotent_encryption(self, mock_get_auth, mock_auth_service, sample_auth_settings):
        """Test that encrypting already encrypted data doesn't double-encrypt."""
        mock_get_auth.return_value = mock_auth_service

        # First encryption
        encrypted_once = encrypt_auth_settings(sample_auth_settings)

        # Second encryption should detect already encrypted fields
        encrypted_twice = encrypt_auth_settings(encrypted_once)

        # Should be the same
        assert encrypted_once == encrypted_twice

    @patch("langflow.services.auth.utils.get_auth_service")
    def test_partial_auth_settings(self, mock_get_auth, mock_auth_service):
        """Test encryption with only some sensitive fields present."""
        mock_get_auth.return_value = mock_auth_service

        partial_settings = {
            "auth_type": "api",
            "api_key": "sk-test-api-key-123",  # pragma: allowlist secret
            "username": "admin",
        }

        encrypted = encrypt_auth_settings(partial_settings)

        # API key should be encrypted
        assert encrypted["api_key"] != partial_settings["api_key"]

        # Other fields unchanged
        assert encrypted["auth_type"] == partial_settings["auth_type"]
        assert encrypted["username"] == partial_settings["username"]

    @patch("langflow.services.auth.utils.get_auth_service")
    def test_backward_compatibility(self, mock_get_auth, mock_auth_service):
        """Test that plaintext data is handled gracefully during decryption."""
        mock_get_auth.return_value = mock_auth_service

        # Simulate legacy plaintext data
        plaintext_settings = {
            "auth_type": "oauth",
            "oauth_client_secret": "plaintext-secret",  # pragma: allowlist secret
            "oauth_client_id": "client-123",
        }

        # Decryption should handle plaintext gracefully
        decrypted = decrypt_auth_settings(plaintext_settings)

        # Should return the same data
        assert decrypted == plaintext_settings

    @patch("langflow.services.auth.utils.get_auth_service")
    def test_is_encrypted(self, mock_get_auth, mock_auth_service):
        """Test the is_encrypted helper function."""
        mock_get_auth.return_value = mock_auth_service

        # Test with plaintext
        assert not is_encrypted("plaintext-value")
        assert not is_encrypted("")
        assert not is_encrypted(None)

        # Test with encrypted value
        encrypted_value = mock_auth_service.encrypt_api_key("secret-value")
        assert is_encrypted(encrypted_value)

    @patch("langflow.services.auth.utils.get_auth_service")
    def test_is_encrypted_true_for_v2(self, mock_get_auth, mock_auth_service):
        """An lf:v2: value is encrypted, whether or not a configured key opens it."""
        mock_get_auth.return_value = mock_auth_service
        active_key = mock_auth_service.settings.auth_settings.SECRET_KEY.get_secret_value()

        assert is_encrypted(formats.encrypt_v2(b"sk-123", active_key))
        assert is_encrypted(formats.encrypt_v2(b"sk-123", Fernet.generate_key().decode()))
        mock_get_auth.assert_not_called()

    @patch("langflow.services.auth.utils.get_auth_service")
    def test_is_encrypted_preserves_plugin_ciphertext(self, mock_get_auth):
        mock_get_auth.return_value.decrypt_api_key.return_value = "original"
        assert is_encrypted("custom:wrapped")

    @patch("langflow.services.auth.utils.get_auth_service")
    def test_decrypt_auth_settings_opens_v2_fields(self, mock_get_auth, mock_auth_service, sample_auth_settings):
        """Sensitive fields stored as lf:v2: values decrypt to their plaintext."""
        mock_get_auth.return_value = mock_auth_service
        active_key = mock_auth_service.settings.auth_settings.SECRET_KEY.get_secret_value()
        stored = {
            **sample_auth_settings,
            "oauth_client_secret": formats.encrypt_v2(sample_auth_settings["oauth_client_secret"].encode(), active_key),
            "api_key": formats.encrypt_v2(b"sk-123", active_key),
        }

        expected = {**sample_auth_settings, "api_key": "sk-123"}  # pragma: allowlist secret
        assert decrypt_auth_settings(stored) == expected

    @patch("langflow.services.auth.utils.get_auth_service")
    def test_decrypt_auth_settings_raises_for_a_v2_field_no_key_opens(
        self, mock_get_auth, mock_auth_service, sample_auth_settings
    ):
        """An lf:v2: field no configured key opens is an error, never passed on as if it were plaintext."""
        mock_get_auth.return_value = mock_auth_service
        stored = {
            **sample_auth_settings,
            "oauth_client_secret": formats.encrypt_v2(b"super-secret", Fernet.generate_key().decode()),
        }

        with pytest.raises(ValueError, match="Unable to decrypt oauth_client_secret"):
            decrypt_auth_settings(stored)

    @patch("langflow.services.auth.utils.get_auth_service")
    def test_encrypt_mcp_config_leaves_v2_values_alone(self, mock_get_auth, mock_auth_service):
        """lf:v2: values in env, headers, and header arguments are already encrypted and stay as they are."""
        mock_get_auth.return_value = mock_auth_service
        active_key = mock_auth_service.settings.auth_settings.SECRET_KEY.get_secret_value()
        readable = formats.encrypt_v2(b"sk-123", active_key)
        unreadable = formats.encrypt_v2(b"sk-456", Fernet.generate_key().decode())
        config = {
            "command": "uvx",
            "args": ["mcp-proxy", "--headers", "Authorization", readable, "--headers", "X-Other", unreadable],
            "env": {"API_KEY": readable, "OTHER_KEY": unreadable},
            "headers": {"X-Api-Key": readable, "X-Other": unreadable},
        }

        assert encrypt_mcp_config(config) == config

    @pytest.mark.parametrize(
        ("secret_key_mode", "written_format"), [("derived", formats.AES_256_GCM), ("legacy", formats.FERNET)]
    )
    @patch("langflow.services.auth.utils.get_auth_service")
    def test_mcp_helpers_write_the_mode_format(
        self, mock_get_auth, mock_auth_service, sample_auth_settings, secret_key_mode, written_format
    ):
        """Auth settings and MCP config values are written in the mode's format and read back."""
        mock_get_auth.return_value = mock_auth_service
        mock_auth_service.settings.auth_settings.SECRET_KEY_MODE = secret_key_mode
        config = {
            "command": "uvx",
            "args": ["mcp-proxy", "--headers", "Authorization", "Bearer sk-1"],
            "env": {"API_KEY": "sk-2"},  # pragma: allowlist secret
            "headers": {"X-Api-Key": "sk-3"},
        }

        stored_settings = encrypt_auth_settings(sample_auth_settings)
        stored_config = encrypt_mcp_config(config)

        assert formats.value_format(stored_settings["oauth_client_secret"]) == written_format
        for value in (stored_config["args"][3], stored_config["env"]["API_KEY"], stored_config["headers"]["X-Api-Key"]):
            assert formats.value_format(value) == written_format
        assert decrypt_auth_settings(stored_settings) == sample_auth_settings
        assert decrypt_mcp_config(stored_config) == config
