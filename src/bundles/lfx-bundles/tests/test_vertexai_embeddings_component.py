"""Vertex AI Embeddings builds a real VertexAIEmbeddings, which forbids the chat-model kwargs it once got."""

from __future__ import annotations

from unittest.mock import create_autospec

import pytest
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials
from langchain_google_vertexai import VertexAIEmbeddings
from langchain_google_vertexai import embeddings as vertexai_embeddings_module
from lfx_bundles.vertexai.vertexai_embeddings import VertexAIEmbeddingsComponent

_UNUSED_INPUTS = (
    "max_output_tokens",
    "n",
    "request_parallelism",
    "stop_sequences",
    "streaming",
    "temperature",
    "top_k",
    "top_p",
)


def test_should_build_real_embeddings_when_inputs_are_defaults():
    embeddings = VertexAIEmbeddingsComponent(project="my-project").build_embeddings()

    assert isinstance(embeddings, VertexAIEmbeddings)
    assert embeddings.model_name == "gemini-embedding-001"
    assert embeddings.project == "my-project"
    assert embeddings.location == "us-central1"
    assert embeddings.max_retries == 1
    assert embeddings.credentials is None


def test_should_build_when_saved_flow_sets_every_unused_input():
    saved_flow_values = {
        "max_output_tokens": 128,
        "n": 3,
        "request_parallelism": 9,
        "stop_sequences": ["END"],
        "streaming": True,
        "temperature": 0.7,
        "top_k": 40,
        "top_p": 0.5,
    }
    component = VertexAIEmbeddingsComponent(
        project="p", location="europe-west4", model_name="text-embedding-005", max_retries=4, **saved_flow_values
    )

    embeddings = component.build_embeddings()

    assert embeddings.model_name == "text-embedding-005"
    assert embeddings.location == "europe-west4"
    assert embeddings.max_retries == 4


def test_should_load_service_account_file_when_credentials_are_set(monkeypatch, tmp_path):
    key_file = tmp_path / "sa.json"
    loaded_credentials = Credentials(token="t")  # noqa: S106 - fake token, the file is never parsed
    loaded_paths: list[str] = []

    def fake_from_service_account_file(path):
        loaded_paths.append(path)
        return loaded_credentials

    monkeypatch.setattr(service_account.Credentials, "from_service_account_file", fake_from_service_account_file)

    embeddings = VertexAIEmbeddingsComponent(credentials=str(key_file), project="p").build_embeddings()

    assert loaded_paths == [str(key_file)]
    assert embeddings.credentials is loaded_credentials


@pytest.mark.parametrize("name", _UNUSED_INPUTS)
def test_should_mark_input_not_used_when_embeddings_class_has_no_such_field(name):
    unused_input = next(i for i in VertexAIEmbeddingsComponent().inputs if i.name == name)

    assert unused_input.info.startswith("Not used")
    assert unused_input.advanced is True


@pytest.mark.parametrize(
    "retired_model",
    [
        "textembedding-gecko",
        "textembedding-gecko@001",
        "textembedding-gecko@003",
        "textembedding-gecko-multilingual",
        "textembedding-gecko-multilingual@001",
        " textembedding-gecko@003 ",
    ],
)
def test_should_refuse_retired_gecko_model_before_any_client_is_built(monkeypatch, retired_model):
    client_class = create_autospec(vertexai_embeddings_module.genai.Client)
    monkeypatch.setattr(vertexai_embeddings_module.genai, "Client", client_class)

    with pytest.raises(ValueError, match="is retired") as raised:
        VertexAIEmbeddingsComponent(project="p", model_name=retired_model).build_embeddings()

    message = str(raised.value)
    assert retired_model in message
    assert "gemini-embedding-001" in message
    assert "re-embed existing vector stores" in message
    client_class.assert_not_called()


@pytest.mark.parametrize("model", ["text-embedding-005", "text-multilingual-embedding-002", "gemini-embedding-001"])
def test_should_pass_current_model_name_through_unchanged(model):
    embeddings = VertexAIEmbeddingsComponent(project="p", model_name=model).build_embeddings()

    assert embeddings.model_name == model
