"""Saved-flow compatibility for the retired Astra DB Graph vector store."""

from typing import NoReturn

from lfx_datastax.base.astradb_base import AstraDBBaseComponent
from lfx.base.vectorstores.model import (
    LCVectorStoreComponent,
    check_cached_vector_store,
)
from lfx.inputs.inputs import (
    DictInput,
    DropdownInput,
    FloatInput,
    IntInput,
    StrInput,
)


ASTRA_DB_GRAPH_RETIRED_IN = "1.14.0"


class AstraDBGraphRetiredError(RuntimeError):
    """A flow tried to run the Astra DB Graph component after its vector store left langchain-astradb."""

    def __init__(self) -> None:
        """Name the replacement for the retired component."""
        super().__init__(
            f"Astra DB Graph was retired in Langflow {ASTRA_DB_GRAPH_RETIRED_IN} because langchain-astradb 1.0 "
            "removed AstraDBGraphVectorStore. Replace this node with Graph RAG connected to an Astra DB vector store."
        )


class AstraDBGraphVectorStoreComponent(AstraDBBaseComponent, LCVectorStoreComponent):
    display_name: str = "Astra DB Graph"
    description: str = f"Retired in {ASTRA_DB_GRAPH_RETIRED_IN}. Replace this node with Graph RAG connected to an Astra DB vector store."
    name = "AstraDBGraph"
    documentation: str = "https://docs.langflow.org/bundles-datastax"
    icon: str = "AstraDB"
    legacy: bool = True
    retired_in = ASTRA_DB_GRAPH_RETIRED_IN
    replacement = ["datastax.GraphRAG"]

    inputs = [
        *AstraDBBaseComponent.inputs,
        *LCVectorStoreComponent.inputs,
        StrInput(
            name="metadata_incoming_links_key",
            display_name="Metadata incoming links key",
            info="Metadata key used for incoming links.",
            advanced=True,
        ),
        IntInput(
            name="number_of_results",
            display_name="Number of Results",
            info="Number of results to return.",
            advanced=True,
            value=4,
        ),
        DropdownInput(
            name="search_type",
            display_name="Search Type",
            info="Search type to use",
            options=[
                "Similarity",
                "Similarity with score threshold",
                "MMR (Max Marginal Relevance)",
                "Graph Traversal",
                "MMR (Max Marginal Relevance) Graph Traversal",
            ],
            value="MMR (Max Marginal Relevance) Graph Traversal",
            advanced=True,
        ),
        FloatInput(
            name="search_score_threshold",
            display_name="Search Score Threshold",
            info="Minimum similarity score threshold for search results. "
            "(when using 'Similarity with score threshold')",
            value=0,
            advanced=True,
        ),
        DictInput(
            name="search_filter",
            display_name="Search Metadata Filter",
            info="Optional dictionary of filters to apply to the search query.",
            advanced=True,
            is_list=True,
        ),
    ]

    @check_cached_vector_store
    def build_vector_store(self) -> NoReturn:
        """Reject execution of the retired component while keeping its saved inputs."""
        raise AstraDBGraphRetiredError
