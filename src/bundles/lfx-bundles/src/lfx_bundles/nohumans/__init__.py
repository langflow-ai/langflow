from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .nohumans_read import NoHumansReadComponent
    from .nohumans_search import NoHumansSearchComponent

_dynamic_imports = {
    "NoHumansReadComponent": "nohumans_read",
    "NoHumansSearchComponent": "nohumans_search",
}

__all__ = [
    "NoHumansReadComponent",
    "NoHumansSearchComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import NoHumans components on attribute access."""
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
