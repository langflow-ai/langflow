"""NVIDIA and LM Studio Embeddings build a real NVIDIAEmbeddings and pass it only kwargs it keeps.

NVIDIAEmbeddings silently drops unknown kwargs, so nothing on the built object shows a dropped
``temperature``. The tests record the kwargs reaching the real constructor and check them
against the class's own fields.
"""

from __future__ import annotations

import functools

import pytest
from langchain_nvidia_ai_endpoints import NVIDIAEmbeddings
from lfx.testing.call_signatures import find_rejected_kwargs
from lfx_bundles.lmstudio.lmstudioembeddings import LMStudioEmbeddingsComponent
from lfx_bundles.nvidia._client import DEFAULT_NVIDIA_BASE_URL
from lfx_bundles.nvidia.nvidia_embedding import NVIDIAEmbeddingsComponent

_LMSTUDIO_URL = "http://localhost:1234/v1"


@pytest.fixture
def constructor_kwargs(monkeypatch) -> list[dict]:
    """Record kwargs passed to the real NVIDIAEmbeddings constructor, which still runs."""
    calls: list[dict] = []
    real_init = NVIDIAEmbeddings.__init__

    @functools.wraps(real_init)
    def recording_init(self, **kwargs):
        calls.append(kwargs)
        real_init(self, **kwargs)

    monkeypatch.setattr(NVIDIAEmbeddings, "__init__", recording_init)
    return calls


def _build_nvidia(**inputs) -> NVIDIAEmbeddings:
    return NVIDIAEmbeddingsComponent(nvidia_api_key="nvapi-test", **inputs).build_embeddings()


def _build_lmstudio(**inputs) -> NVIDIAEmbeddings:
    return LMStudioEmbeddingsComponent(
        model="text-embedding-nomic", base_url=_LMSTUDIO_URL, api_key="lm-key", **inputs
    ).build_embeddings()


def test_should_build_real_nvidia_embeddings_with_model_url_and_key():
    embeddings = _build_nvidia()

    assert isinstance(embeddings, NVIDIAEmbeddings)
    assert embeddings.model == "nvidia/nv-embed-v1"
    assert embeddings.base_url == DEFAULT_NVIDIA_BASE_URL
    assert embeddings._client.api_key.get_secret_value() == "nvapi-test"


def test_should_build_real_lmstudio_embeddings_with_model_url_and_key():
    embeddings = _build_lmstudio()

    assert isinstance(embeddings, NVIDIAEmbeddings)
    assert embeddings.model == "text-embedding-nomic"
    assert embeddings.base_url == _LMSTUDIO_URL
    assert embeddings._client.api_key.get_secret_value() == "lm-key"


def test_should_use_env_key_when_nvidia_api_key_is_empty(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-env")

    embeddings = NVIDIAEmbeddingsComponent(nvidia_api_key="").build_embeddings()

    assert embeddings._client.api_key.get_secret_value() == "nvapi-env"


@pytest.mark.parametrize("build", [_build_nvidia, _build_lmstudio], ids=["nvidia", "lmstudio"])
@pytest.mark.parametrize("saved_temperature", [None, 0.0, 0.9], ids=["unset", "zero", "saved"])
def test_should_pass_only_kept_kwargs_when_saved_flow_has_temperature(constructor_kwargs, build, saved_temperature):
    inputs = {} if saved_temperature is None else {"temperature": saved_temperature}

    build(**inputs)

    assert len(constructor_kwargs) == 1
    assert find_rejected_kwargs(NVIDIAEmbeddings, constructor_kwargs[0]) == []
    assert "temperature" not in constructor_kwargs[0]


@pytest.mark.parametrize("component_class", [NVIDIAEmbeddingsComponent, LMStudioEmbeddingsComponent])
def test_should_mark_temperature_not_used_when_component_builds_embeddings(component_class):
    temperature = next(i for i in component_class().inputs if i.name == "temperature")

    assert temperature.info.startswith("Not used")
    assert temperature.advanced is True
