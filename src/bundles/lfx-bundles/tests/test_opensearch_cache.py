from unittest.mock import patch

import pytest
from lfx.schema.data import Data
from lfx_bundles.elastic.opensearch_multimodal import OpenSearchVectorStoreComponentMultimodalMultiEmbedding


@pytest.mark.parametrize(("cache", "expected_builds"), [(True, 1), (False, 2)])
def test_multimodal_ingestion_after_connection_output(*, cache: bool, expected_builds: int) -> None:
    component_class = OpenSearchVectorStoreComponentMultimodalMultiEmbedding
    component = component_class(search_query="", ingest_data=[Data(text="first")], should_cache_vector_store=cache)

    with (
        patch.object(component_class, "build_client"),
        patch.object(component_class, "_add_documents_to_vector_store") as ingest,
    ):
        component.as_vector_store()
        component.set(ingest_data=[Data(text="second")])
        assert component.search_documents() == []
        assert ingest.call_count == expected_builds
