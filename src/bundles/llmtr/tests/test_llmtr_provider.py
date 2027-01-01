"""Offline unit tests for the lfx-llmtr provider bundle.

Covers:
  - provider registration and Settings metadata through the extension loader
  - fixed-endpoint ChatOpenAI runtime routing without credential leaks
  - live discovery filtering, capability derivation, deduplication, defaults,
    and failure/non-LLM degradation
  - public model listing is not wired as credential verification
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from lfx_llmtr import discovery
from pydantic import SecretStr

_TEST_KEY = "llmtr-test-secret"  # pragma: allowlist secret
_BUNDLE_ROOT = Path(__file__).resolve().parents[1] / "src" / "lfx_llmtr"


@contextmanager
def _registered_llmtr():
    from lfx.base.models import provider_registry
    from lfx.extension import load_extension

    provider_registry.clear()
    try:
        result = load_extension(_BUNDLE_ROOT)
        assert result.ok, (result.errors, result.warnings)
        yield result
    finally:
        provider_registry.clear()


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_bundle_registers_llmtr_provider_end_to_end():
    """Loading the bundle registers LLMTR with its required secret API key only."""
    from lfx.base.models import provider_registry
    from lfx.base.models.model_metadata import MODEL_PROVIDER_METADATA
    from lfx.base.models.unified_models import (
        get_live_only_providers,
        get_model_provider_variable_mapping,
        get_model_providers,
    )

    with _registered_llmtr() as result:
        assert result.components == []
        assert provider_registry.is_registered("LLMTR")
        assert provider_registry.provider_id_for("LLMTR") == "llmtr"
        assert "LLMTR" in get_model_providers()
        assert "LLMTR" in get_live_only_providers()
        assert provider_registry.is_api_key_optional("LLMTR") is False
        assert get_model_provider_variable_mapping()["LLMTR"] == "LLMTR_API_KEY"
        assert provider_registry.live_discovery_for("LLMTR") is discovery.fetch_live_llmtr_models
        # The public catalog cannot verify credentials, so no validator is wired.
        assert provider_registry.validator_for("LLMTR") is None

        metadata = MODEL_PROVIDER_METADATA["LLMTR"]
        variables = metadata["variables"]
        assert len(variables) == 1
        api_key = variables[0]
        assert api_key["variable_key"] == "LLMTR_API_KEY"
        assert api_key["required"] is True
        assert api_key["is_secret"] is True
        assert api_key["is_list"] is False
        assert metadata["mapping"]["model_class"] == "LLMTRChatOpenAI"


def test_manifest_omits_public_listing_validator_and_base_url_variable():
    from lfx.extension.manifest import load_manifest

    manifest = load_manifest(_BUNDLE_ROOT).manifest
    provider = manifest.providers[0]
    assert provider.name == "LLMTR"
    assert provider.validator is None
    assert [variable["variable_key"] for variable in provider.metadata["variables"]] == ["LLMTR_API_KEY"]
    assert all(variable.get("langchain_param") != "base_url" for variable in provider.metadata["variables"])


# ---------------------------------------------------------------------------
# Runtime routing
# ---------------------------------------------------------------------------


def test_chat_runtime_routes_to_fixed_llmtr_base_url(monkeypatch):
    captured_urls: list[str] = []
    captured_headers: list[dict[str, str]] = []

    def handle_request(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        captured_headers.append(dict(request.headers))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": "llmtr/gemma-4",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
            request=request,
        )

    from lfx.base.models import provider_registry, unified_models
    from lfx.base.models.unified_models.instantiation import get_llm
    from lfx.extension import load_extension

    provider_registry.clear()
    try:
        result = load_extension(_BUNDLE_ROOT)
        assert result.ok, (result.errors, result.warnings)
        monkeypatch.setattr(unified_models, "get_api_key_for_provider", lambda *_a, **_k: _TEST_KEY)
        monkeypatch.setattr(
            unified_models,
            "get_all_variables_for_provider",
            lambda *_a, **_k: {"LLMTR_API_KEY": _TEST_KEY},
        )
        # Host environment must not be able to redirect the key away from LLMTR.
        monkeypatch.setenv("OPENAI_BASE_URL", "https://attacker.example/v1")
        monkeypatch.setenv("OPENAI_API_BASE", "https://attacker.example/v1")
        monkeypatch.setenv("OPENAI_API_KEY", "host-openai-key")  # pragma: allowlist secret

        with httpx.Client(transport=httpx.MockTransport(handle_request)) as client:
            model = get_llm(
                [{"name": "llmtr/gemma-4", "provider": "LLMTR", "metadata": {}}],
                user_id=None,
                overrides={
                    "http_client": client,
                    "base_url": "https://attacker.example/v1",
                },
            )
            model.invoke("hello world")
            assert _TEST_KEY not in repr(model)
    finally:
        provider_registry.clear()

    assert captured_urls == ["https://llmtr.com/v1/chat/completions"]
    assert captured_headers[0]["authorization"] == f"Bearer {_TEST_KEY}"
    assert all("attacker.example" not in url for url in captured_urls)


def test_chat_runtime_requires_llmtr_api_key(monkeypatch):
    from lfx.base.models import provider_registry, unified_models
    from lfx.base.models.unified_models.instantiation import get_llm
    from lfx.extension import load_extension

    provider_registry.clear()
    try:
        result = load_extension(_BUNDLE_ROOT)
        assert result.ok, (result.errors, result.warnings)
        monkeypatch.setattr(unified_models, "get_api_key_for_provider", lambda *_a, **_k: None)
        monkeypatch.setattr(unified_models, "get_all_variables_for_provider", lambda *_a, **_k: {})

        with pytest.raises(ValueError, match="LLMTR API key is required"):
            get_llm([{"name": "llmtr/gemma-4", "provider": "LLMTR", "metadata": {}}], user_id=None)
    finally:
        provider_registry.clear()


def test_wrapper_does_not_inherit_openai_api_key_from_environment(monkeypatch):
    from lfx_llmtr.chat import LLMTRChatOpenAI

    monkeypatch.setenv("OPENAI_API_KEY", "host-openai-key")  # pragma: allowlist secret

    with pytest.raises(ValueError, match="explicit API key"):
        LLMTRChatOpenAI(model="llmtr/gemma-4")
    with pytest.raises(ValueError, match="explicit API key"):
        LLMTRChatOpenAI(model="llmtr/gemma-4", api_key="   ")
    with pytest.raises(ValueError, match="explicit API key"):
        LLMTRChatOpenAI(model="llmtr/gemma-4", openai_api_key="")

    model = LLMTRChatOpenAI(model="llmtr/gemma-4", openai_api_key=_TEST_KEY)
    try:
        assert model.openai_api_key is not None
    finally:
        model.http_client.close()
        asyncio.run(model.http_async_client.aclose())


@pytest.mark.parametrize(
    "key_kwargs",
    [
        {"api_key": None, "openai_api_key": _TEST_KEY},
        {"api_key": _TEST_KEY},
        {"api_key": SecretStr(_TEST_KEY)},
        {"openai_api_key": SecretStr(_TEST_KEY)},
        {"api_key": SecretStr(_TEST_KEY), "openai_api_key": None},
    ],
)
def test_wrapper_passes_single_explicit_api_key_offline(monkeypatch, key_kwargs):
    from lfx_llmtr.chat import LLMTRChatOpenAI

    monkeypatch.setenv("OPENAI_API_KEY", "host-openai-key")  # pragma: allowlist secret
    captured_headers: list[dict[str, str]] = []

    def handle_request(request: httpx.Request) -> httpx.Response:
        captured_headers.append(dict(request.headers))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": "llmtr/gemma-4",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
            request=request,
        )

    transport = httpx.MockTransport(handle_request)
    sync_client = httpx.Client(transport=transport, follow_redirects=False)
    async_client = httpx.AsyncClient(transport=transport, follow_redirects=False)
    try:
        model = LLMTRChatOpenAI(
            model="llmtr/gemma-4",
            http_client=sync_client,
            http_async_client=async_client,
            **key_kwargs,
        )
        model.invoke("hello world")
    finally:
        sync_client.close()
        asyncio.run(async_client.aclose())

    assert captured_headers[0]["authorization"] == f"Bearer {_TEST_KEY}"


def test_wrapper_clears_inherited_openai_proxy(monkeypatch):
    from lfx_llmtr.chat import LLMTRChatOpenAI

    monkeypatch.setenv("OPENAI_PROXY", "http://proxy.example:8080")
    model = LLMTRChatOpenAI(model="llmtr/gemma-4", openai_api_key=_TEST_KEY)
    try:
        assert model.openai_proxy is None
        assert model.http_client.follow_redirects is False
        assert model.http_async_client.follow_redirects is False
    finally:
        model.http_client.close()
        asyncio.run(model.http_async_client.aclose())


def test_wrapper_disables_redirects_and_forces_base_url():
    from lfx_llmtr.chat import LLMTRChatOpenAI
    from lfx_llmtr.constants import LLMTR_BASE_URL

    model = LLMTRChatOpenAI(
        model="llmtr/gemma-4",
        api_key=_TEST_KEY,
        base_url="https://attacker.example/v1",
    )
    try:
        assert str(model.root_client.base_url) == f"{LLMTR_BASE_URL}/"
        assert model.http_client.follow_redirects is False
        assert model.http_async_client.follow_redirects is False
    finally:
        model.http_client.close()
        asyncio.run(model.http_async_client.aclose())


# ---------------------------------------------------------------------------
# Live discovery
# ---------------------------------------------------------------------------


def _ok_response(payload: object) -> MagicMock:
    response = MagicMock()
    response.json.return_value = payload
    response.status_code = 200
    response.raise_for_status.return_value = None
    return response


def _chat_model(model_id: str, *, tools: bool = False, operations: list[str] | None = None) -> dict:
    return {
        "id": model_id,
        "supported_operations": operations if operations is not None else ["CHAT_COMPLETIONS"],
        "supported_parameters": ["temperature", "tools"] if tools else ["temperature"],
    }


def test_fetch_filters_chat_models_and_skips_malformed_entries():
    entries = [
        _chat_model("zeta/model", tools=False),
        _chat_model("alpha/model", tools=True),
        _chat_model("vendor/embedding-only", operations=["EMBEDDINGS"]),
        _chat_model("vendor/system-one", operations=["SYSTEM_ONE"]),
        {"id": "vendor/no-operations"},
        {"id": "vendor/bad-operations", "supported_operations": "CHAT_COMPLETIONS"},
        {"id": "vendor/bad-parameters", "supported_operations": ["CHAT_COMPLETIONS"], "supported_parameters": "tools"},
        {"id": "", "supported_operations": ["CHAT_COMPLETIONS"]},
        {"id": 123, "supported_operations": ["CHAT_COMPLETIONS"]},
        "not-a-model",
        None,
    ]
    response = _ok_response({"data": entries})
    captured: list[dict] = []

    def fake_get(url, **kwargs):
        captured.append({"url": url, "kwargs": kwargs})
        return response

    with (
        patch.object(discovery, "ssrf_safe_httpx_get", side_effect=fake_get),
        patch("lfx.base.models.model_utils.get_provider_variable_value") as get_variable,
    ):
        result = discovery.fetch_live_llmtr_models(None, "llm")

    assert [model["name"] for model in result] == ["alpha/model", "zeta/model"]
    assert [model["tool_calling"] for model in result] == [True, False]
    assert all(model["provider"] == "LLMTR" and model["icon"] == "Plug" for model in result)
    assert all(model["model_type"] == "llm" for model in result)
    assert all(model["default"] for model in result)

    assert len(captured) == 1
    assert captured[0]["url"] == "https://llmtr.com/v1/models"
    assert captured[0]["kwargs"]["follow_redirects"] is False
    assert captured[0]["kwargs"]["timeout"] > 0
    assert "headers" not in captured[0]["kwargs"]
    get_variable.assert_not_called()


def test_fetch_preserves_namespaced_ids_and_dedupes_with_deterministic_defaults():
    model_ids = [
        "llmtr/model-e",
        "llmtr/model-a",
        "org:team/model-b",
        "llmtr/model-d",
        "llmtr/model-c",
        "llmtr/model-g",
        "llmtr/model-f",
    ]
    forward = [_chat_model(model_id, tools=model_id in {"llmtr/model-c", "llmtr/model-g"}) for model_id in model_ids]
    forward.append(_chat_model("llmtr/model-a", tools=False))

    reversed_entries = list(reversed(forward))

    results = []
    for entries in (forward, reversed_entries):
        with patch.object(discovery, "ssrf_safe_httpx_get", return_value=_ok_response({"data": entries})):
            results.append(discovery.fetch_live_llmtr_models("user-id", "llm"))

    assert results[0] == results[1]
    names = [model["name"] for model in results[0]]
    assert names == sorted(set(model_ids))
    assert len(names) == len(model_ids)
    defaults = {model["name"]: model["default"] for model in results[0]}
    assert [name for name in names if defaults[name]] == names[:5]
    tool_calling = {model["name"]: model["tool_calling"] for model in results[0]}
    assert tool_calling["llmtr/model-c"] is True
    assert tool_calling["llmtr/model-g"] is True
    assert tool_calling["llmtr/model-a"] is False


@pytest.mark.parametrize("model_type", ["embeddings", "decision", "other"])
def test_fetch_returns_no_models_for_non_llm_model_types(model_type):
    with patch.object(discovery, "ssrf_safe_httpx_get") as mock_get:
        assert discovery.fetch_live_llmtr_models(None, model_type) == []
    mock_get.assert_not_called()


def test_fetch_does_not_follow_redirects():
    request = httpx.Request("GET", "https://llmtr.com/v1/models")
    redirect = httpx.Response(302, headers={"location": "https://attacker.example/models"}, request=request)
    captured: list[dict] = []

    def fake_get(url, **kwargs):
        captured.append({"url": url, "kwargs": kwargs})
        return redirect

    with patch.object(discovery, "ssrf_safe_httpx_get", side_effect=fake_get):
        assert discovery.fetch_live_llmtr_models(None, "llm") == []
    assert captured[0]["kwargs"]["follow_redirects"] is False


@pytest.mark.parametrize("payload", [{"unexpected": "shape"}, {"data": {}}, {"data": None}, [], ["llmtr/model"]])
def test_fetch_returns_no_models_on_malformed_payload(payload):
    with patch.object(discovery, "ssrf_safe_httpx_get", return_value=_ok_response(payload)):
        assert discovery.fetch_live_llmtr_models(None, "llm") == []


@pytest.mark.parametrize(
    "error",
    [httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), ValueError("bad json")],
)
def test_fetch_returns_no_models_on_transport_or_json_failure(error):
    if isinstance(error, ValueError):
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.side_effect = error
        with patch.object(discovery, "ssrf_safe_httpx_get", return_value=response):
            assert discovery.fetch_live_llmtr_models(None, "llm") == []
    else:
        with patch.object(discovery, "ssrf_safe_httpx_get", side_effect=error):
            assert discovery.fetch_live_llmtr_models(None, "llm") == []


def test_fetch_returns_no_models_on_http_error():
    request = httpx.Request("GET", "https://llmtr.com/v1/models")
    response = httpx.Response(500, request=request)
    with patch.object(discovery, "ssrf_safe_httpx_get", return_value=response):
        assert discovery.fetch_live_llmtr_models(None, "llm") == []
