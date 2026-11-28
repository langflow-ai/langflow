"""Rerank documents with the AssetFeed models API."""

from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks import Callbacks
from langchain_core.documents import BaseDocumentCompressor, Document
from lfx.base.compressors.model import LCCompressorComponent
from lfx.io import DropdownInput, FloatInput, SecretStrInput
from lfx.template.field.base import Output
from pydantic import SecretStr

from lfx_bundles.assetfeed.assetfeed_common import (
    API_KEY_DISPLAY_NAME,
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    MISSING_API_KEY_MESSAGE,
    MODELS_BASE_URL,
    AssetFeedAPIError,
    assetfeed_post,
    secret_value,
    timeout_seconds,
)

RERANK_MODELS = ["assetfeed/assetfeed-rerank-v1"]
MAX_DOCUMENTS = 100


class AssetFeedRerank(BaseDocumentCompressor):
    """LangChain document compressor over the Cohere-style ``POST /rerank`` of the AssetFeed models API."""

    api_key: SecretStr
    model: str = RERANK_MODELS[0]
    top_n: int = 3
    timeout: float = DEFAULT_TIMEOUT_SECONDS
    base_url: str = MODELS_BASE_URL

    def compress_documents(
        self,
        documents: Sequence[Document],
        query: str,
        callbacks: Callbacks | None = None,  # noqa: ARG002
    ) -> Sequence[Document]:
        """Return the documents most relevant to the query, best first, with ``relevance_score`` metadata."""
        if not documents:
            return []
        if len(documents) > MAX_DOCUMENTS:
            msg = f"AssetFeed Rerank accepts up to {MAX_DOCUMENTS} documents per request; got {len(documents)}."
            raise AssetFeedAPIError(msg)
        top_n = min(max(int(self.top_n or 1), 1), len(documents))
        body = assetfeed_post(
            f"{self.base_url.rstrip('/')}/rerank",
            api_key=self.api_key,
            payload={
                "model": self.model,
                "query": str(query or ""),
                "documents": [document.page_content for document in documents],
                "top_n": top_n,
            },
            timeout=self.timeout,
        )
        return _ranked_documents(body, documents)


def _ranked_documents(body: dict[str, Any], documents: Sequence[Document]) -> list[Document]:
    """Map ``results: [{index, relevance_score}]`` back onto the input documents."""
    results = body.get("results")
    if not isinstance(results, list):
        msg = "AssetFeed API returned a rerank response without a results list."
        raise AssetFeedAPIError(msg)
    ranked: list[Document] = []
    for result in results:
        if not isinstance(result, dict):
            continue
        index = result.get("index")
        if not isinstance(index, int) or not 0 <= index < len(documents):
            continue
        source = documents[index]
        metadata = {**source.metadata, "relevance_score": result.get("relevance_score")}
        ranked.append(Document(page_content=source.page_content, metadata=metadata))
    return ranked


class AssetFeedRerankComponent(LCCompressorComponent):
    """Document reranker backed by the AssetFeed models API."""

    display_name = "AssetFeed Rerank"
    description = "Rerank documents by relevance to a query with the AssetFeed rerank model."
    documentation = DOCUMENTATION_URL
    icon = "AssetFeed"
    name = "AssetFeedRerank"

    inputs = [
        *LCCompressorComponent.inputs,
        SecretStrInput(
            name="api_key",
            display_name=API_KEY_DISPLAY_NAME,
            info=API_KEY_INFO,
            required=True,
        ),
        DropdownInput(
            name="model",
            display_name="Model",
            options=RERANK_MODELS,
            value=RERANK_MODELS[0],
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for each request.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(
            display_name="Reranked Documents",
            name="reranked_documents",
            method="compress_documents",
        ),
    ]

    def build_compressor(self) -> BaseDocumentCompressor:
        api_key = secret_value(self.api_key)
        if not api_key:
            raise ValueError(MISSING_API_KEY_MESSAGE)
        return AssetFeedRerank(
            api_key=SecretStr(api_key),
            model=str(self.model or RERANK_MODELS[0]),
            top_n=int(self.top_n or 3),
            timeout=timeout_seconds(self.timeout),
        )
