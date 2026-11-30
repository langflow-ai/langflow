from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .groundsocial_search import GroundsocialSearchComponent
    from .groundsocial_thread import GroundsocialThreadComponent
    from .groundsocial_transcript import GroundsocialTranscriptComponent

_dynamic_imports = {
    "GroundsocialSearchComponent": "groundsocial_search",
    "GroundsocialThreadComponent": "groundsocial_thread",
    "GroundsocialTranscriptComponent": "groundsocial_transcript",
}

__all__ = [
    "GroundsocialSearchComponent",
    "GroundsocialThreadComponent",
    "GroundsocialTranscriptComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import Groundsocial components on attribute access."""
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
    return list(__all__)
