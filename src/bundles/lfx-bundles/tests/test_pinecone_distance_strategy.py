from unittest.mock import Mock

import pytest
from langchain_core.embeddings import FakeEmbeddings
from lfx_bundles.pinecone.pinecone import PineconeVectorStoreComponent


@pytest.mark.parametrize(
    ("choice", "strategy_name"),
    [("Cosine", "COSINE"), ("Euclidean", "EUCLIDEAN_DISTANCE"), ("Dot Product", "MAX_INNER_PRODUCT")],
)
def test_pinecone_uses_the_sdk_distance_strategy(
    monkeypatch: pytest.MonkeyPatch, choice: str, strategy_name: str
) -> None:
    pinecone_sdk = pytest.importorskip("langchain_pinecone")
    pinecone_utilities = pytest.importorskip("langchain_pinecone._utilities")
    build = Mock()
    monkeypatch.setattr(pinecone_sdk, "PineconeVectorStore", build)
    component = PineconeVectorStoreComponent(
        index_name="example-index",
        pinecone_api_key="test-key",
        embedding=FakeEmbeddings(size=3),
        distance_strategy=choice,
    )

    component.build_vector_store()

    build.assert_called_once()
    assert build.call_args.kwargs["distance_strategy"] is pinecone_utilities.DistanceStrategy[strategy_name]
