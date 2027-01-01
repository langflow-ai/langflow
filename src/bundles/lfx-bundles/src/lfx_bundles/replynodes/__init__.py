from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .replynodes_brand import ReplyNodesBrandComponent
    from .replynodes_company_search import ReplyNodesCompanySearchComponent
    from .replynodes_crawl import ReplyNodesCrawlComponent
    from .replynodes_logo import ReplyNodesLogoComponent
    from .replynodes_map import ReplyNodesMapComponent
    from .replynodes_scrape import ReplyNodesScrapeComponent
    from .replynodes_web_search import ReplyNodesWebSearchComponent

_dynamic_imports = {
    "ReplyNodesBrandComponent": "replynodes_brand",
    "ReplyNodesCompanySearchComponent": "replynodes_company_search",
    "ReplyNodesCrawlComponent": "replynodes_crawl",
    "ReplyNodesLogoComponent": "replynodes_logo",
    "ReplyNodesMapComponent": "replynodes_map",
    "ReplyNodesScrapeComponent": "replynodes_scrape",
    "ReplyNodesWebSearchComponent": "replynodes_web_search",
}

__all__ = [
    "ReplyNodesBrandComponent",
    "ReplyNodesCompanySearchComponent",
    "ReplyNodesCrawlComponent",
    "ReplyNodesLogoComponent",
    "ReplyNodesMapComponent",
    "ReplyNodesScrapeComponent",
    "ReplyNodesWebSearchComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import ReplyNodes components on attribute access."""
    if attr_name not in _dynamic_imports:
        msg = f"module '{__name__}' has no attribute '{attr_name}'"
        raise AttributeError(msg)
    try:
        result = import_mod(attr_name, _dynamic_imports[attr_name], __package__)
    except (ModuleNotFoundError, ImportError, AttributeError) as e:
        msg = f"Could not import '{attr_name}' from '{__name__}': {e}"
        raise AttributeError(msg) from e
    globals()[attr_name] = result
    return result


def __dir__() -> list[str]:
    """List the lazily imported component names."""
    return list(__all__)
