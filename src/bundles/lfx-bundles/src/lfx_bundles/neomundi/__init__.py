from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .neomundi_measured_model import NeoMundiMeasuredModelComponent

_dynamic_imports = {
    "NeoMundiMeasuredModelComponent": "neomundi_measured_model",
}

__all__ = [
    "NeoMundiMeasuredModelComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import NeoMundi components on attribute access."""
    if attr_name not in _dynamic_imports:
        msg = f"module '{__name__}' has no attribute '{attr_name}'"
        raise AttributeError(msg)
    try:
        package = __spec__.parent if __spec__ is not None else __name__
        result = import_mod(attr_name, _dynamic_imports[attr_name], package)
    except (ModuleNotFoundError, ImportError, AttributeError) as e:
        msg = f"Could not import '{attr_name}' from '{__name__}': {e}"
        raise AttributeError(msg) from e
    globals()[attr_name] = result
    return result


def __dir__() -> list[str]:
    return list(__all__)
