"""Unit tests for PineconeVectorStoreComponent ingestion and distance strategy mapping."""

import sys
import types
from enum import Enum
from unittest.mock import MagicMock

import pytest
from lfx.schema.data import Data
from lfx_bundles.pinecone.pinecone import PineconeVectorStoreComponent


class _FakeDistanceStrategy(Enum):
    """Matches langchain_pinecone._utilities.DistanceStrategy enum members."""

    COSINE = "COSINE"
    EUCLIDEAN_DISTANCE = "EUCLIDEAN_DISTANCE"
    MAX_INNER_PRODUCT = "MAX_INNER_PRODUCT"


def _install_fake_langchain_pinecone(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock_store_cls = MagicMock()
    mock_store_instance = MagicMock()
    mock_store_instance.similarity_search.return_value = []
    mock_store_cls.return_value = mock_store_instance

    pkg = types.ModuleType("langchain_pinecone")
    pkg.PineconeVectorStore = mock_store_cls  # type: ignore[attr-defined]

    utilities = types.ModuleType("langchain_pinecone._utilities")
    utilities.DistanceStrategy = _FakeDistanceStrategy  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "langchain_pinecone", pkg)
    monkeypatch.setitem(sys.modules, "langchain_pinecone._utilities", utilities)
    return mock_store_cls


def _make_component(
    *,
    search_query: str | None = "",
    distance_strategy: str = "Cosine",
    ingest_data: list[Data] | None = None,
) -> PineconeVectorStoreComponent:
    component = PineconeVectorStoreComponent()
    component.index_name = "test-index"
    component.namespace = "test-ns"
    component.distance_strategy = distance_strategy
    component.pinecone_api_key = "test-key"
    component.text_key = "text"
    component.search_query = search_query
    component.number_of_results = 4
    component.embedding = MagicMock()
    component.ingest_data = ingest_data if ingest_data is not None else [Data(text="hello pinecone")]
    return component


@pytest.mark.parametrize("empty_query", ["", "   ", None])
def test_search_documents_still_ingests_when_search_query_is_empty(
    monkeypatch: pytest.MonkeyPatch, empty_query: str | None
) -> None:
    mock_store_cls = _install_fake_langchain_pinecone(monkeypatch)
    component = _make_component(search_query=empty_query)

    result = component.search_documents()

    assert result == []
    mock_store_cls.assert_called_once()
    store_instance = mock_store_cls.return_value
    store_instance.add_documents.assert_called_once()
    store_instance.similarity_search.assert_not_called()


def test_search_documents_runs_similarity_search_when_query_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_store_cls = _install_fake_langchain_pinecone(monkeypatch)
    component = _make_component(search_query="find me")

    result = component.search_documents()

    assert result == []
    store_instance = mock_store_cls.return_value
    store_instance.add_documents.assert_called_once()
    store_instance.similarity_search.assert_called_once_with(query="find me", k=4)


@pytest.mark.parametrize(
    ("ui_value", "expected_enum"),
    [
        ("Cosine", _FakeDistanceStrategy.COSINE),
        ("Euclidean", _FakeDistanceStrategy.EUCLIDEAN_DISTANCE),
        ("Dot Product", _FakeDistanceStrategy.MAX_INNER_PRODUCT),
    ],
)
def test_build_vector_store_maps_distance_strategies(
    monkeypatch: pytest.MonkeyPatch,
    ui_value: str,
    expected_enum: _FakeDistanceStrategy,
) -> None:
    mock_store_cls = _install_fake_langchain_pinecone(monkeypatch)
    component = _make_component(distance_strategy=ui_value, ingest_data=[])

    component.build_vector_store()

    mock_store_cls.assert_called_once()
    assert mock_store_cls.call_args.kwargs["distance_strategy"] is expected_enum
