"""Unit tests for the BetterToken extension bundle (``lfx-bettertoken``)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import requests
from lfx_bettertoken import BetterTokenModelComponent
from lfx_bettertoken.components.bettertoken.bettertoken import BETTERTOKEN_BASE_URL, DEFAULT_MODELS

CHATOPENAI_PATH = "lfx_bettertoken.components.bettertoken.bettertoken.ChatOpenAI"

DEFAULT_KWARGS = {
    "api_key": "test-bettertoken-key",  # pragma: allowlist secret
    "model_name": "gpt-4o-mini",
    "temperature": 0.1,
    "max_tokens": 1000,
    "seed": 1,
    "json_mode": False,
    "model_kwargs": {},
    "stream": False,
}


def test_bundle_entrypoint_exports():
    assert BetterTokenModelComponent.__name__ == "BetterTokenModelComponent"
    assert BetterTokenModelComponent.name == "BetterTokenModel"
    assert BETTERTOKEN_BASE_URL == "https://bettertoken.ai/v1"


def test_build_model_passes_bettertoken_base_url():
    with patch(CHATOPENAI_PATH) as mock_chat:
        instance = MagicMock()
        mock_chat.return_value = instance
        component = BetterTokenModelComponent(**DEFAULT_KWARGS)
        result = component.build_model()
        assert result is instance
        _, kwargs = mock_chat.call_args
        assert kwargs["base_url"] == "https://bettertoken.ai/v1"
        assert kwargs["model"] == "gpt-4o-mini"
        assert kwargs["api_key"] == "test-bettertoken-key"


def test_build_model_binds_json_mode():
    with patch(CHATOPENAI_PATH) as mock_chat:
        instance = MagicMock()
        bound = MagicMock()
        instance.bind.return_value = bound
        mock_chat.return_value = instance
        component = BetterTokenModelComponent(**{**DEFAULT_KWARGS, "json_mode": True})
        result = component.build_model()
        assert result is bound
        instance.bind.assert_called_once_with(response_format={"type": "json_object"})


def test_get_models_live_and_fallback():
    component = BetterTokenModelComponent(**DEFAULT_KWARGS)
    mock_resp = MagicMock()
    mock_resp.json.return_value = {"data": [{"id": "model-a"}, {"id": "model-b"}]}
    mock_resp.raise_for_status.return_value = None
    with patch("lfx_bettertoken.components.bettertoken.bettertoken.requests.get", return_value=mock_resp):
        assert component.get_models() == ["model-a", "model-b"]

    with patch(
        "lfx_bettertoken.components.bettertoken.bettertoken.requests.get",
        side_effect=requests.RequestException("network error"),
    ):
        assert component.get_models() == DEFAULT_MODELS

    bad_json_resp = MagicMock()
    bad_json_resp.raise_for_status.return_value = None
    bad_json_resp.json.side_effect = ValueError("invalid json")
    with patch("lfx_bettertoken.components.bettertoken.bettertoken.requests.get", return_value=bad_json_resp):
        assert component.get_models() == DEFAULT_MODELS


def test_build_model_rejects_missing_api_key():
    with patch(CHATOPENAI_PATH) as mock_chat:
        component = BetterTokenModelComponent(**{**DEFAULT_KWARGS, "api_key": ""})
        with pytest.raises(ValueError, match="BetterToken API key is required"):
            component.build_model()
        mock_chat.assert_not_called()
