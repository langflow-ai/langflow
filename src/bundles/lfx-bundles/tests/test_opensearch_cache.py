from typing import ClassVar
from unittest.mock import patch

import pytest
from langchain_core.embeddings import DeterministicFakeEmbedding
from lfx.schema.data import Data
from lfx_bundles.elastic.opensearch_multimodal import OpenSearchVectorStoreComponentMultimodalMultiEmbedding


class _TestEmbeddings(DeterministicFakeEmbedding):
    model: ClassVar[str] = "test"


@pytest.mark.parametrize(("cache", "expected_builds"), [(True, 1), (False, 2)])
def test_multimodal_ingestion_after_connection_output(*, cache: bool, expected_builds: int) -> None:
    component_class = OpenSearchVectorStoreComponentMultimodalMultiEmbedding
    component = component_class(
        search_query="",
        ingest_data=[Data(text="first")],
        docs_metadata=[Data(data={"owner": "alice"})],
        embedding=_TestEmbeddings(size=8),
        should_cache_vector_store=cache,
    )

    with (
        patch.object(component_class, "build_client") as build_client,
        patch.object(component_class, "_build_auth_kwargs", return_value={}),
        patch("opensearchpy.helpers.bulk") as bulk,
    ):
        properties = {"chunk_embedding_test": {"type": "knn_vector"}}
        build_client.return_value.indices.get_mapping.return_value = {"index": {"mappings": {"properties": properties}}}
        component.as_vector_store()
        component.set(ingest_data=[Data(text="second")])
        assert component.search_documents() == []
        assert bulk.call_count == expected_builds
        documents = [call.args[1][0] for call in bulk.call_args_list]
        assert [doc["text"] for doc in documents] == (["first"] if cache else ["first", "second"])
        assert all(doc["owner"] == "alice" for doc in documents)
