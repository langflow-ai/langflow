"""Regression tests for Ollama credential validation.

``validate_model_provider_key("Ollama", ...)`` used to collapse every failure --
a missing base URL, an SSRF block, a connection refused, a timeout, a server that
isn't Ollama -- into the same "Invalid Ollama base URL" message, hiding which of
those actually happened.
"""

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

OLLAMA_VARIABLES = {"OLLAMA_BASE_URL": "http://192.168.0.105:11434"}


@contextmanager
def _catalog_and_ssrf_disabled():
    with (
        patch("lfx.base.models.unified_models.model_catalog.get_unified_models_detailed", return_value=[]),
        patch("lfx.base.models.unified_models.credentials.validate_connector_url_for_ssrf"),
    ):
        yield


def test_validate_ollama_succeeds_against_a_reachable_server():
    from lfx.base.models.unified_models import validate_model_provider_key

    fake_response = MagicMock()
    fake_response.json.return_value = {"models": [{"name": "llama3:latest"}]}

    with _catalog_and_ssrf_disabled(), patch("requests.get", return_value=fake_response) as mock_get:
        validate_model_provider_key("Ollama", OLLAMA_VARIABLES)

    mock_get.assert_called_once_with("http://192.168.0.105:11434/api/tags", timeout=5, allow_redirects=False)


def test_validate_ollama_missing_base_url_is_reported_as_such():
    from lfx.base.models.unified_models import validate_model_provider_key

    with _catalog_and_ssrf_disabled(), pytest.raises(ValueError, match="Invalid Ollama base URL"):
        validate_model_provider_key("Ollama", {})


def test_validate_ollama_unexpected_response_names_the_url_not_a_generic_message():
    from lfx.base.models.unified_models import validate_model_provider_key

    fake_response = MagicMock()
    fake_response.json.return_value = {"unexpected": "shape"}

    with (
        _catalog_and_ssrf_disabled(),
        patch("requests.get", return_value=fake_response),
        pytest.raises(ValueError, match="did not return an Ollama model list"),
    ):
        validate_model_provider_key("Ollama", OLLAMA_VARIABLES)


def test_validate_ollama_connection_failure_surfaces_the_real_cause():
    from lfx.base.models.unified_models import validate_model_provider_key

    with (
        _catalog_and_ssrf_disabled(),
        patch("requests.get", side_effect=ConnectionError("Connection refused")),
        pytest.raises(ValueError, match="Connection refused"),
    ):
        validate_model_provider_key("Ollama", OLLAMA_VARIABLES)


def test_validate_ollama_ssrf_block_surfaces_the_real_cause():
    from lfx.base.models.unified_models import validate_model_provider_key
    from lfx.utils.ssrf_protection import SSRFProtectionError

    with (
        patch("lfx.base.models.unified_models.model_catalog.get_unified_models_detailed", return_value=[]),
        patch(
            "lfx.base.models.unified_models.credentials.validate_connector_url_for_ssrf",
            side_effect=SSRFProtectionError("Access to IP address 169.254.169.254 is blocked"),
        ),
        pytest.raises(ValueError, match="169.254.169.254 is blocked"),
    ):
        validate_model_provider_key("Ollama", {"OLLAMA_BASE_URL": "http://169.254.169.254"})
