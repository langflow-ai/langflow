from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .opendockit_document import OpenDocKitComponent

_dynamic_imports = {
    "OpenDocKitComponent": "opendockit_document",
}

__all__ = [
    "OpenDocKitComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import OpenDocKit components on attribute access."""
    if attr_name not in _dynamic_imports:
        msg = f"module '{__name__}' has no attribute '{attr_name}'"
        raise AttributeError(msg)
    try:
        # The package's own name: in this __init__ it is what `__spec__.parent` names, and never None.
        result = import_mod(attr_name, _dynamic_imports[attr_name], __name__)
    except (ModuleNotFoundError, ImportError, AttributeError) as e:
        msg = f"Could not import '{attr_name}' from '{__name__}': {e}"
        raise AttributeError(msg) from e
    globals()[attr_name] = result
    return result


def __dir__() -> list[str]:
    return list(__all__)
