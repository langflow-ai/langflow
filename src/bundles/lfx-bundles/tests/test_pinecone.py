from unittest.mock import Mock

import pytest
from langchain_core.embeddings import FakeEmbeddings
from lfx.schema.data import Data
from lfx_bundles.pinecone.pinecone import PineconeVectorStoreComponent


@pytest.mark.parametrize("query", ["", "   "])
def test_pinecone_ingests_documents_without_a_search_query(monkeypatch: pytest.MonkeyPatch, query: str) -> None:
    pinecone_sdk = pytest.importorskip("langchain_pinecone")
    vector_store = Mock()
    monkeypatch.setattr(pinecone_sdk, "PineconeVectorStore", Mock(return_value=vector_store))
    document = Data(text="Document to index")
    component = PineconeVectorStoreComponent(
        index_name="example-index",
        pinecone_api_key="test-key",
        embedding=FakeEmbeddings(size=3),
        ingest_data=[document],
        search_query=query,
    )

    assert component.search_documents() == []

    vector_store.add_documents.assert_called_once_with([document.to_lc_document()])
    vector_store.similarity_search.assert_not_called()
