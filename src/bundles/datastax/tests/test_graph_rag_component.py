import random

import pytest
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.vectorstores.in_memory import InMemoryVectorStore
from lfx_datastax.components.datastax.graph_rag import GraphRAGComponent


class _DeterministicEmbeddings(Embeddings):
    def __init__(self, size: int):
        self.size = size

    def _embed(self) -> list[float]:
        return [1.0] * self.size

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed() for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed()


class TestGraphRAGComponent:
    """Test suite for the GraphRAGComponent class, focusing on graph traversal and retrieval functionality.

    Fixtures:
        component_class: Returns the GraphRAGComponent class to be tested.
        animals: Provides a list of Document objects representing various animals with metadata.
        embedding: Provides a FakeEmbeddings instance with a specified size.
        vector_store: Initializes an InMemoryVectorStore with the provided animals and embedding.
        file_names_mapping: Returns an empty list since this component doesn't have version-specific files.
        default_kwargs: Returns an empty dictionary since this component doesn't have any default arguments.

    Test Cases:
        test_graphrag: Tests the search_documents method of the GraphRAGComponent class by setting attributes and
        verifying the number of results returned.
    """

    @pytest.fixture
    def component_class(self):
        """Return the component class to test."""
        return GraphRAGComponent

    @pytest.fixture
    def animals(self, n: int = 20, match_prob: float = 0.3) -> list[Document]:
        """Animals dataset for testing.

        Generate a list of animal-related document objects with random metadata.

        Parameters:
            n (int): Number of documents to generate.
            match_prob (float): Probability of sharing metadata across documents.

        Returns:
            List[Document]: A list of generated Document objects.
        """
        random.seed(42)

        # Define possible attributes for animals
        animal_types = ["mammal", "bird", "reptile", "insect"]
        habitats = ["savanna", "marine", "wetlands", "forest", "desert"]
        diets = ["carnivorous", "herbivorous", "omnivorous"]
        origins = ["north america", "south america", "africa", "asia", "australia"]

        shared_metadata = {}  # Common metadata that may be shared across documents

        def update_metadata(meta: dict) -> dict:
            """Modify metadata based on predefined conditions and probability."""
            if random.random() < match_prob:  # noqa: S311
                meta.update(shared_metadata)  # Apply shared metadata
            elif meta["type"] == "mammal":
                meta["habitat"] = random.choice(habitats)  # noqa: S311
            elif meta["type"] == "reptile":
                meta["diet"] = random.choice(diets)  # noqa: S311
            elif meta["type"] == "insect":
                meta["origin"] = random.choice(origins)  # noqa: S311
            return meta

        # Generate and return a list of documents
        return [
            Document(
                id=f"animal-{idx}",
                page_content=f"animal document {idx}",
                metadata=update_metadata(
                    {
                        "type": random.choice(animal_types),  # noqa: S311
                        "number_of_legs": random.choice([0, 2, 4, 6, 8]),  # noqa: S311
                        "keywords": [f"keyword-{idx}-{n}" for n in range(random.randint(2, 5))],  # noqa: S311
                        # Add optional tags with 30% probability
                        **(
                            {
                                "tags": [
                                    {"a": random.randint(1, 10), "b": random.randint(1, 10)}  # noqa: S311
                                    for _ in range(random.randint(1, 2))  # noqa: S311
                                ]
                            }
                            if random.random() < 0.3  # noqa: S311
                            else {}
                        ),
                        # Add nested metadata with 20% probability
                        **({"nested": {"a": random.randint(1, 10)}} if random.random() < 0.2 else {}),  # noqa: S311
                    }
                ),
            )
            for idx in range(n)
        ]

    @pytest.fixture
    def embedding(self):
        return _DeterministicEmbeddings(size=8)

    @pytest.fixture
    def vector_store(self, animals: list[Document], embedding: _DeterministicEmbeddings) -> InMemoryVectorStore:
        """Return an empty list since this component doesn't have version-specific files."""
        store = InMemoryVectorStore(embedding=embedding)
        store.add_documents(animals)
        return store

    @pytest.fixture
    def default_kwargs(self):
        """Return an empty dictionary since this component doesn't have any default arguments."""
        return {"k": 10, "start_k": 3, "max_depth": 2}

    def test_graphrag(
        self,
        component_class: GraphRAGComponent,
        embedding: _DeterministicEmbeddings,
        vector_store: InMemoryVectorStore,
        default_kwargs,
        monkeypatch,
    ):
        """Test GraphRAGComponent's document search functionality.

        This test verifies that the component correctly retrieves documents using the
        provided embedding model, vector store, and search query.

        Args:
            component_class (GraphRAGComponent): The component class to test.
            embedding (FakeEmbeddings): The embedding model for the component.
            vector_store (InMemoryVectorStore): The vector store used in retrieval.
            default_kwargs (dict): Default keyword arguments for the retrieval strategy.

        Returns:
            None: The test asserts that 10 search results are returned.
        """
        component = component_class()

        class RecordingCallback(BaseCallbackHandler):
            def __init__(self):
                self.retriever_runs = []

            def on_retriever_start(self, _serialized, _query, *, run_id, **_kwargs):
                self.retriever_runs.append(run_id)

        callback = RecordingCallback()
        monkeypatch.setattr(component_class, "get_langchain_callbacks", lambda _self: [callback])

        component.set_attributes(
            {
                "embedding_model": embedding,
                "vector_store": vector_store,
                "edge_definition": "type, type",
                "strategy": "Eager",
                "search_query": "information environment technology",
                "graphrag_strategy_kwargs": default_kwargs,
            }
        )

        results = component.search_documents()

        # Quantity of documents
        assert len(results) == 10
        assert len(callback.retriever_runs) == 1

        # Ensures all the k-start_k documents returned via traversal have the same metadata as the
        # ones returned via the similarity search
        assert {doc.data["type"] for doc in results if doc.data["_depth"] == 0} == {
            doc.data["type"] for doc in results if doc.data["_depth"] >= 1
        }

    def test_should_offer_only_strategies_buildable_from_inputs(self, component_class):
        options = next(i for i in component_class().inputs if i.name == "strategy").options

        assert options == ["Eager", "Mmr"]

    @pytest.mark.parametrize("strategy", ["Eager", "Mmr"])
    def test_should_search_with_every_offered_strategy(self, component_class, vector_store, strategy):
        component = component_class(
            vector_store=vector_store, edge_definition="type, type", strategy=strategy, search_query="animal"
        )

        assert component.search_documents()

    @pytest.mark.parametrize("strategy", ["NodeTracker", "Scored", "Strategy", "NotAStrategy", ""])
    def test_should_name_valid_options_when_saved_strategy_is_unsupported(
        self, component_class, vector_store, strategy
    ):
        component = component_class(
            vector_store=vector_store, edge_definition="type, type", strategy=strategy, search_query="animal"
        )

        with pytest.raises(ValueError, match=f"Traversal strategy '{strategy}' is not supported") as exc_info:
            component.search_documents()
        assert "Choose one of: Eager, Mmr." in str(exc_info.value)
