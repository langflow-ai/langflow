from copy import deepcopy
from typing import Any

import httpx
import pytest
from lfx_bundles import nodecode as nodecode_pkg
from lfx_bundles.nodecode.nodecode import (
    DEFAULT_MODELS,
    MODELS_LOAD_FAILED,
    NODECODE_API_BASE,
    NodecodeComponent,
)

SAMPLE_MODELS_PAYLOAD = {
    "object": "list",
    "data": [
        {
            "id": "nodecode-decide-v1",
            "object": "model",
            "name": "Decide v1 (classifier model)",
            "kind": "chat",
            "context_length": 32768,
            "max_output_tokens": 8192,
        },
        {
            "id": "nodecode-cyber-v1",
            "object": "model",
            "name": "Cyber v1 (security model)",
            "kind": "chat",
            "context_length": 1048576,
            "max_output_tokens": 131072,
        },
        {
            "id": "nodecode-image-v1",
            "object": "model",
            "name": "Image v1 (image model)",
            "kind": "image",
            "context_length": None,
            "max_output_tokens": None,
        },
    ],
}


@pytest.fixture
def component() -> NodecodeComponent:
    return NodecodeComponent(
        api_key="nc_test_key",
        model_name="nodecode-cyber-v1",
        temperature=0.7,
        max_tokens=None,
    )


@pytest.fixture
def build_config() -> dict[str, Any]:
    return {
        "model_name": {
            "value": "nodecode-cyber-v1",
            "options": list(DEFAULT_MODELS),
            "tooltips": {"nodecode-cyber-v1": "Cyber v1 (security model) (1,048,576 tokens)"},
            "info": "",
        }
    }


def test_lazy_package_exports() -> None:
    assert "NodecodeComponent" in dir(nodecode_pkg)
    assert nodecode_pkg.NodecodeComponent is NodecodeComponent
    with pytest.raises(AttributeError, match="has no attribute"):
        _ = nodecode_pkg.DoesNotExist


def test_fetch_models_filters_chat_models_and_sorts(
    component: NodecodeComponent, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured_urls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        assert "authorization" not in {k.lower() for k in request.headers}
        return httpx.Response(200, json=SAMPLE_MODELS_PAYLOAD)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.nodecode.nodecode.httpx.get", client.get)
        models = component.fetch_models()

    assert captured_urls == [f"{NODECODE_API_BASE}/models"]
    assert models == [
        {
            "id": "nodecode-cyber-v1",
            "name": "Cyber v1 (security model)",
            "context": 1048576,
        },
        {
            "id": "nodecode-decide-v1",
            "name": "Decide v1 (classifier model)",
            "context": 32768,
        },
    ]


def test_update_build_config_populates_tooltips_and_omits_missing_context(
    component: NodecodeComponent, build_config: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = {
        "data": [
            {
                "id": "nodecode-cyber-v1",
                "name": "Cyber v1 (security model)",
                "kind": "chat",
                "context_length": 1048576,
            },
            {
                "id": "nodecode-custom-v1",
                "kind": "chat",
            },
        ]
    }
    build_config["model_name"]["info"] = MODELS_LOAD_FAILED

    with httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=payload))) as client:
        monkeypatch.setattr("lfx_bundles.nodecode.nodecode.httpx.get", client.get)
        result = component.update_build_config(build_config, "nodecode-cyber-v1", "model_name")

    assert result["model_name"]["options"] == ["nodecode-custom-v1", "nodecode-cyber-v1"]
    assert result["model_name"]["tooltips"] == {
        "nodecode-custom-v1": "nodecode-custom-v1",
        "nodecode-cyber-v1": "Cyber v1 (security model) (1,048,576 tokens)",
    }
    assert result["model_name"]["info"] == ""


@pytest.mark.parametrize("failure", [500, 503, "timeout", "empty", "invalid_json"])
def test_failed_refresh_preserves_selection(
    component: NodecodeComponent,
    build_config: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    failure: int | str,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if failure == "timeout":
            msg = "Timed out"
            raise httpx.ReadTimeout(msg, request=request)
        if failure == "invalid_json":
            return httpx.Response(200, content=b"not-json")
        if failure == "empty":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(int(failure), json={"error": "upstream error"})

    original = deepcopy(build_config["model_name"])
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("lfx_bundles.nodecode.nodecode.httpx.get", client.get)
        result = component.update_build_config(build_config, "nodecode-cyber-v1", "model_name")

    for field in ("value", "options", "tooltips"):
        assert result["model_name"][field] == original[field]
    assert MODELS_LOAD_FAILED in result["model_name"]["info"]
    assert component.build_model().model_name == "nodecode-cyber-v1"


def test_build_model_configuration_and_temperature_zero() -> None:
    comp = NodecodeComponent(
        api_key="nc_test_key",
        model_name="nodecode-cyber-v1",
        temperature=0.0,
        max_tokens=4096,
    )
    model = comp.build_model()

    assert model.model_name == "nodecode-cyber-v1"
    assert model.openai_api_base == NODECODE_API_BASE
    assert model.openai_api_key.get_secret_value() == "nc_test_key"
    assert model.temperature == 0.0
    assert model.max_tokens == 4096


def test_build_model_defaults_temperature_and_omits_zero_max_tokens() -> None:
    comp = NodecodeComponent(
        api_key="nc_test_key",
        model_name="nodecode-decide-v1",
        temperature=None,
        max_tokens=0,
    )
    model = comp.build_model()

    assert model.model_name == "nodecode-decide-v1"
    assert model.temperature == 0.7
    assert model.max_tokens is None


@pytest.mark.parametrize(
    ("api_key", "model_name", "expected"),
    [
        ("", "nodecode-cyber-v1", "API key is required"),
        ("   ", "nodecode-cyber-v1", "API key is required"),
        ("nc_test_key", "", "Please select a model"),
        ("nc_test_key", "Loading...", "Please select a model"),
        ("nc_test_key", MODELS_LOAD_FAILED, "Please select a model"),
    ],
)
def test_build_model_validation(api_key: str, model_name: str, expected: str) -> None:
    comp = NodecodeComponent(api_key=api_key, model_name=model_name)
    with pytest.raises(ValueError, match=expected):
        comp.build_model()
