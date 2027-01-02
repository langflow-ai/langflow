from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .lusor_agent import LusorAgentComponent
    from .lusor_interact import LusorInteractComponent
    from .lusor_scrape import LusorScrapeComponent
    from .lusor_search import LusorSearchComponent

_dynamic_imports = {
    "LusorAgentComponent": "lusor_agent",
    "LusorInteractComponent": "lusor_interact",
    "LusorScrapeComponent": "lusor_scrape",
    "LusorSearchComponent": "lusor_search",
}

__all__ = [
    "LusorAgentComponent",
    "LusorInteractComponent",
    "LusorScrapeComponent",
    "LusorSearchComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import Lusor components on attribute access."""
    if attr_name not in _dynamic_imports:
        msg = f"module '{__name__}' has no attribute '{attr_name}'"
        raise AttributeError(msg)
    parent = __spec__.parent if __spec__ is not None else __package__
    if not parent:
        msg = f"Could not determine package parent for '{__name__}'"
        raise AttributeError(msg)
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
