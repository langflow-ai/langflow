from unittest.mock import Mock

import pytest
from langchain_core.embeddings import FakeEmbeddings
from lfx.components.processing.split_text import SplitTextComponent
from lfx.schema.data import Data
from lfx.schema.message import Message
from lfx_bundles.pinecone.pinecone import PineconeVectorStoreComponent


@pytest.mark.parametrize("query", ["", "   "])
def test_pinecone_ingests_documents_without_a_search_query(monkeypatch: pytest.MonkeyPatch, query: str) -> None:
    pinecone_sdk = pytest.importorskip("langchain_pinecone")
    vector_store = Mock()
    monkeypatch.setattr(pinecone_sdk, "PineconeVectorStore", Mock(return_value=vector_store))
    document = Data(text="Document to index")
    component = PineconeVectorStoreComponent(
        index_name="example-index",
        pinecone_api_key="test-key",  # pragma: allowlist secret
        embedding=FakeEmbeddings(size=3),
        ingest_data=[document],
        search_query=query,
    )

    assert component.search_documents() == []

    vector_store.add_documents.assert_called_once_with([document.to_lc_document()])
    vector_store.similarity_search.assert_not_called()


@pytest.mark.parametrize("query", ["", "search"])
def test_pinecone_ingests_split_message_with_supported_metadata(monkeypatch: pytest.MonkeyPatch, query: str) -> None:
    pinecone_sdk = pytest.importorskip("langchain_pinecone")
    vector_store = Mock()
    vector_store.similarity_search.return_value = []
    monkeypatch.setattr(pinecone_sdk, "PineconeVectorStore", Mock(return_value=vector_store))
    message = Message(
        text="File content to index",
        data={
            "source": "example.txt",
            "tags": ["intro"],
            "chunk": 1,
            "score": 0.5,
            "public": False,
            "nested": {"author": "example"},
            "numbers": [1, 2],
            "missing": None,
            "not_finite": float("nan"),
            "$reserved": "skip",
        },
    )
    chunks = SplitTextComponent(data_inputs=message).split_text()
    component = PineconeVectorStoreComponent(
        index_name="example-index",
        pinecone_api_key="test-key",  # pragma: allowlist secret
        embedding=FakeEmbeddings(size=3),
        ingest_data=[chunks],
        search_query=query,
    )

    assert component.search_documents() == []

    vector_store.add_documents.assert_called_once()
    (document,) = vector_store.add_documents.call_args.args[0]
    assert document.page_content == "File content to index"
    assert document.metadata["source"] == "example.txt"
    assert document.metadata["tags"] == ["intro"]
    assert document.metadata["chunk"] == 1
    assert document.metadata["score"] == 0.5
    assert document.metadata["public"] is False
    assert {"properties", "nested", "numbers", "missing", "not_finite", "$reserved"}.isdisjoint(document.metadata)
    assert "properties" in chunks.columns
