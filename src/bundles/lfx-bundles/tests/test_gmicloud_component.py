"""Exercise GMI Cloud model discovery and client construction without a live key."""

import os
from copy import deepcopy
from pathlib import Path

import httpx
import lfx_bundles.gmicloud as bundle
import pytest
from lfx.extension.loader._detection import collect_component_classes
from lfx.extension.loader._discovery import import_bundle_module, iter_bundle_python_files
from lfx_bundles.gmicloud.gmicloud import (
    GMI_CLOUD_API_BASE,
    GMI_CLOUD_MODELS,
    MODEL_INFO,
    MODELS_LOAD_FAILED,
    GMICloudModelComponent,
)

API_KEY = "gmi-test-key"  # pragma: allowlist secret
MODULE = "lfx_bundles.gmicloud.gmicloud"


@pytest.fixture
def component() -> GMICloudModelComponent:
    instance = GMICloudModelComponent()
    instance.set(api_key=API_KEY, model_name=GMI_CLOUD_MODELS[0], temperature=0.7, max_tokens=None)
    return instance


@pytest.fixture
def build_config() -> dict:
    return {
        "model_name": {
            "value": GMI_CLOUD_MODELS[0],
            "options": list(GMI_CLOUD_MODELS),
            "info": MODEL_INFO,
        }
    }


def mock_get(monkeypatch, client: httpx.Client) -> None:
    monkeypatch.setattr(f"{MODULE}.httpx.get", client.get)


def test_component_is_exported_and_discoverable():
    assert bundle.__all__ == ["GMICloudModelComponent"]
    assert bundle.GMICloudModelComponent is GMICloudModelComponent
    discovered = set()
    for path in iter_bundle_python_files(Path(bundle.__file__).parent):
        module, error, _cause = import_bundle_module(f"lfx_bundles.gmicloud.{path.stem}", path)
        assert error is None
        discovered.update(item.__name__ for item in collect_component_classes(module))
    assert discovered == {"GMICloudModelComponent"}


def test_offers_open_weight_defaults_before_a_key_is_set():
    model_input = next(i for i in GMICloudModelComponent().inputs if i.name == "model_name")
    assert model_input.options == GMI_CLOUD_MODELS
    assert model_input.value == "deepseek-ai/DeepSeek-V4-Flash"
    assert model_input.combobox is True


def test_discovery_authenticates_against_gmi_cloud(component, monkeypatch):
    def respond(request):
        assert request.url == f"{GMI_CLOUD_API_BASE}/models"
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [
                    {"id": "zai-org/GLM-5.2-FP8", "object": "model"},
                    {"id": "deepseek-ai/DeepSeek-V4-Pro", "object": "model"},
                    {"id": "deepseek-ai/DeepSeek-V4-Pro", "object": "model"},
                    {"object": "model"},
                    {"id": ""},
                    None,
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        mock_get(monkeypatch, client)
        assert component.fetch_models() == ["deepseek-ai/DeepSeek-V4-Pro", "zai-org/GLM-5.2-FP8"]


def test_refresh_replaces_options_with_the_account_catalog(component, build_config, monkeypatch):
    build_config["model_name"]["info"] = MODELS_LOAD_FAILED
    payload = {"data": [{"id": "Qwen/Qwen3.8-Flash"}, {"id": "MiniMaxAI/MiniMax-M3"}]}
    with httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=payload))) as client:
        mock_get(monkeypatch, client)
        result = component.update_build_config(build_config, API_KEY, "api_key")

    assert result["model_name"]["options"] == ["MiniMaxAI/MiniMax-M3", "Qwen/Qwen3.8-Flash"]
    assert result["model_name"]["value"] == GMI_CLOUD_MODELS[0]
    assert result["model_name"]["info"] == MODEL_INFO


def test_missing_key_skips_discovery(component, build_config, monkeypatch):
    def reject_request(*_args, **_kwargs):
        pytest.fail("Discovery must not make a request without credentials")

    component.set(api_key="")
    monkeypatch.setattr(f"{MODULE}.httpx.get", reject_request)
    original = deepcopy(build_config)
    assert component.fetch_models() == []
    assert component.update_build_config(build_config, "", "model_name") == original


def test_unrelated_fields_do_not_trigger_discovery(component, build_config, monkeypatch):
    def reject_request(*_args, **_kwargs):
        pytest.fail("Only the API key and model fields refresh the model list")

    monkeypatch.setattr(f"{MODULE}.httpx.get", reject_request)
    original = deepcopy(build_config)
    assert component.update_build_config(build_config, 0.2, "temperature") == original


@pytest.mark.parametrize("failure", [401, 500, "timeout", "not-json", "list-root", "empty"])
def test_failed_refresh_preserves_selection(component, build_config, monkeypatch, failure):
    def respond(request):
        if failure == "timeout":
            message = "Timed out"
            raise httpx.ReadTimeout(message, request=request)
        if failure == "not-json":
            return httpx.Response(200, text="<html>gateway error</html>")
        if failure == "list-root":
            return httpx.Response(200, json=[{"id": "deepseek-ai/DeepSeek-V4-Flash"}])
        return httpx.Response(200 if failure == "empty" else failure, json={"data": []})

    original = deepcopy(build_config["model_name"])
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        mock_get(monkeypatch, client)
        result = component.update_build_config(build_config, GMI_CLOUD_MODELS[0], "model_name")

    for field in ("value", "options"):
        assert result["model_name"][field] == original[field]
    assert MODELS_LOAD_FAILED in result["model_name"]["info"]


def test_build_model_targets_gmi_cloud(component):
    component.set(model_name="zai-org/GLM-5.2-FP8", temperature=0.3, max_tokens="512", stream=True)
    model = component.build_model()

    assert model.model_name == "zai-org/GLM-5.2-FP8"
    assert model.openai_api_base == GMI_CLOUD_API_BASE
    assert model.openai_api_key.get_secret_value() == API_KEY
    assert model.temperature == 0.3
    assert model.max_tokens == 512
    assert model.streaming is True


def test_build_model_defaults_temperature_and_omits_max_tokens(component):
    component.set(temperature=None, max_tokens=0)
    model = component.build_model()

    assert model.temperature == 0.7
    assert model.max_tokens is None


def test_build_model_requires_a_key_and_never_falls_back_to_openai_env(component, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "server-openai-key")  # pragma: allowlist secret
    component.set(api_key="")
    with pytest.raises(ValueError, match="GMI Cloud API key is required"):
        component.build_model()


def test_build_model_requires_a_model(component):
    component.set(model_name="")
    with pytest.raises(ValueError, match="Select a GMI Cloud model"):
        component.build_model()


@pytest.mark.api_key_required
def test_live_chat_completion():
    api_key = os.getenv("GMI_API_KEY")
    if not api_key:
        pytest.skip("GMI_API_KEY is required for the live GMI Cloud test.")
    component = GMICloudModelComponent()
    component.set(api_key=api_key, model_name=GMI_CLOUD_MODELS[0], temperature=0, max_tokens=32)

    assert component.fetch_models()
    response = component.build_model().invoke("Reply with the single word: pong")
    assert response.content
