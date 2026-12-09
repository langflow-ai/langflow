from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .assetfeed_ai_detector import AssetFeedAIDetectorComponent
    from .assetfeed_embeddings import AssetFeedEmbeddingsComponent
    from .assetfeed_ocr import AssetFeedOCRComponent
    from .assetfeed_rerank import AssetFeedRerankComponent

_dynamic_imports = {
    "AssetFeedAIDetectorComponent": "assetfeed_ai_detector",
    "AssetFeedEmbeddingsComponent": "assetfeed_embeddings",
    "AssetFeedOCRComponent": "assetfeed_ocr",
    "AssetFeedRerankComponent": "assetfeed_rerank",
}

__all__ = [
    "AssetFeedAIDetectorComponent",
    "AssetFeedEmbeddingsComponent",
    "AssetFeedOCRComponent",
    "AssetFeedRerankComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import AssetFeed components on attribute access."""
    if attr_name not in _dynamic_imports:
        msg = f"module '{__name__}' has no attribute '{attr_name}'"
        raise AttributeError(msg)
    try:
        result = import_mod(attr_name, _dynamic_imports[attr_name], __spec__.parent)
    except (ModuleNotFoundError, ImportError, AttributeError) as e:
        msg = f"Could not import '{attr_name}' from '{__name__}': {e}"
        raise AttributeError(msg) from e
    globals()[attr_name] = result
    return result


def __dir__() -> list[str]:
    """List the lazily imported component names."""
    return list(__all__)
