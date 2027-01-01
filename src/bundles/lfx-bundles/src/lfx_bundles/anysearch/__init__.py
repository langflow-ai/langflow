from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .anysearch_batch import AnySearchBatchSearchComponent
    from .anysearch_catalog import AnySearchDirectoryComponent
    from .anysearch_extract import AnySearchExtractComponent
    from .anysearch_search import AnySearchSearchComponent

_dynamic_imports = {
    "AnySearchBatchSearchComponent": "anysearch_batch",
    "AnySearchDirectoryComponent": "anysearch_catalog",
    "AnySearchExtractComponent": "anysearch_extract",
    "AnySearchSearchComponent": "anysearch_search",
}

__all__ = [
    "AnySearchBatchSearchComponent",
    "AnySearchDirectoryComponent",
    "AnySearchExtractComponent",
    "AnySearchSearchComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import AnySearch components on attribute access."""
    if attr_name not in _dynamic_imports:
        msg = f"module '{__name__}' has no attribute '{attr_name}'"
        raise AttributeError(msg)
    spec = __spec__
    parent = spec.parent if spec is not None else __name__
    try:
        result = import_mod(attr_name, _dynamic_imports[attr_name], parent)
    except (ModuleNotFoundError, ImportError, AttributeError) as e:
        msg = f"Could not import '{attr_name}' from '{__name__}': {e}"
        raise AttributeError(msg) from e
    globals()[attr_name] = result
    return result


def __dir__() -> list[str]:
    """List the lazily imported component names."""
    return list(__all__)
