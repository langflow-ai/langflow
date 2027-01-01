import pytest
from langchain_core.embeddings import DeterministicFakeEmbedding
from langchain_core.vectorstores import InMemoryVectorStore
from lfx.base.vectorstores.model import LCVectorStoreComponent, check_cached_vector_store
from lfx.schema.data import Data


class _LocalVectorStore(LCVectorStoreComponent):
    search_type = "Similarity"
    number_of_results = 1

    @check_cached_vector_store
    def build_vector_store(self) -> InMemoryVectorStore:
        store = InMemoryVectorStore(embedding=DeterministicFakeEmbedding(size=8))
        store.add_documents([row.to_lc_document() for row in self._prepare_ingest_data()])
        return store


@pytest.mark.parametrize(("cache", "expected"), [(True, "7 days"), (False, "30 days")])
def test_search_and_table_respect_cache_setting(*, cache: bool, expected: str) -> None:
    component = _LocalVectorStore(
        search_query="What is the refund window?", ingest_data=[Data(text="7 days")], should_cache_vector_store=cache
    )
    assert component.search_documents()[0].text == "7 days"

    component.set(ingest_data=[Data(text="30 days")])
    assert component.as_dataframe()["text"].tolist() == [expected]


def test_disabling_cache_discards_the_previous_store() -> None:
    component = _LocalVectorStore(search_query="Refund window", ingest_data=[Data(text="7 days")])
    component.build_vector_store()

    component.set(should_cache_vector_store=False, ingest_data=[Data(text="30 days")])
    assert component.search_documents()[0].text == "30 days"

    component.set(should_cache_vector_store=True, ingest_data=[Data(text="60 days")])
    assert component.search_documents()[0].text == "60 days"
