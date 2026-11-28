"""Generate embeddings with the AssetFeed models API."""

from typing import Any

from langchain_core.embeddings import Embeddings as LCEmbeddings
from lfx.base.embeddings.model import LCEmbeddingsModel
from lfx.field_typing import Embeddings
from lfx.io import DropdownInput, FloatInput, SecretStrInput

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

EMBEDDING_MODELS = ["assetfeed/assetfeed-embed-v1"]
EMBEDDING_DIMENSIONS = ["1024", "512", "256"]
# The API accepts 1 to 64 inputs per request.
MAX_INPUTS_PER_REQUEST = 64


class AssetFeedEmbeddings(LCEmbeddings):
    """LangChain embeddings over ``POST /embeddings`` of the AssetFeed models API.

    The API is OpenAI-compatible plus an ``input_type`` body field: documents are
    embedded with ``"document"`` and search queries with ``"query"``.
    """

    def __init__(
        self,
        *,
        api_key: str,
        model: str = EMBEDDING_MODELS[0],
        dimensions: int = 1024,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        base_url: str = MODELS_BASE_URL,
    ) -> None:
        self._api_key = api_key
        self.model = model
        self.dimensions = dimensions
        self.timeout = timeout
        self.base_url = base_url.rstrip("/")

    def __repr__(self) -> str:
        return f"AssetFeedEmbeddings(model={self.model!r}, dimensions={self.dimensions})"

    def _embed(self, texts: list[str], input_type: str) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), MAX_INPUTS_PER_REQUEST):
            batch = texts[start : start + MAX_INPUTS_PER_REQUEST]
            body = assetfeed_post(
                f"{self.base_url}/embeddings",
                api_key=self._api_key,
                payload={
                    "model": self.model,
                    "input": batch,
                    "dimensions": self.dimensions,
                    "input_type": input_type,
                },
                timeout=self.timeout,
            )
            vectors.extend(_parse_embeddings(body, len(batch)))
        return vectors

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed documents for storage in a vector store."""
        if not texts:
            return []
        return self._embed(list(texts), "document")

    def embed_query(self, text: str) -> list[float]:
        """Embed a search query."""
        return self._embed([text], "query")[0]


def _parse_embeddings(body: dict[str, Any], expected: int) -> list[list[float]]:
    """Return the vectors of an OpenAI-style embeddings response in input order."""
    data = body.get("data")
    if not isinstance(data, list) or len(data) != expected:
        got = len(data) if isinstance(data, list) else "no"
        msg = f"AssetFeed API returned {got} embeddings for {expected} inputs."
        raise AssetFeedAPIError(msg)
    items = sorted(data, key=lambda item: item.get("index", 0) if isinstance(item, dict) else 0)
    vectors = [item.get("embedding") if isinstance(item, dict) else None for item in items]
    if not all(isinstance(vector, list) for vector in vectors):
        msg = "AssetFeed API returned an embeddings response without vectors."
        raise AssetFeedAPIError(msg)
    return vectors  # type: ignore[return-value]


class AssetFeedEmbeddingsComponent(LCEmbeddingsModel):
    """Embeddings model backed by the AssetFeed models API."""

    display_name = "AssetFeed Embeddings"
    description = "Generate text embeddings with the AssetFeed embedding model."
    documentation = DOCUMENTATION_URL
    icon = "AssetFeed"
    name = "AssetFeedEmbeddings"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name=API_KEY_DISPLAY_NAME,
            info=API_KEY_INFO,
            required=True,
        ),
        DropdownInput(
            name="model",
            display_name="Model",
            options=EMBEDDING_MODELS,
            value=EMBEDDING_MODELS[0],
        ),
        DropdownInput(
            name="dimensions",
            display_name="Dimensions",
            info="Length of each embedding vector.",
            options=EMBEDDING_DIMENSIONS,
            value=EMBEDDING_DIMENSIONS[0],
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for each request.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    def build_embeddings(self) -> Embeddings:
        api_key = secret_value(self.api_key)
        if not api_key:
            raise ValueError(MISSING_API_KEY_MESSAGE)
        dimensions = str(self.dimensions or EMBEDDING_DIMENSIONS[0])
        if dimensions not in EMBEDDING_DIMENSIONS:
            msg = f"Dimensions must be one of {', '.join(EMBEDDING_DIMENSIONS)}; got {dimensions}."
            raise ValueError(msg)
        return AssetFeedEmbeddings(
            api_key=api_key,
            model=str(self.model or EMBEDDING_MODELS[0]),
            dimensions=int(dimensions),
            timeout=timeout_seconds(self.timeout),
        )
