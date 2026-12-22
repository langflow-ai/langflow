from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .brightdata_find_scrapers import BrightDataFindScrapersComponent
    from .brightdata_read_page import BrightDataReadPageComponent
    from .brightdata_run_scraper import BrightDataRunScraperComponent
    from .brightdata_scraper_results import BrightDataScraperResultsComponent
    from .brightdata_search import BrightDataSearchComponent

_dynamic_imports = {
    "BrightDataFindScrapersComponent": "brightdata_find_scrapers",
    "BrightDataReadPageComponent": "brightdata_read_page",
    "BrightDataRunScraperComponent": "brightdata_run_scraper",
    "BrightDataScraperResultsComponent": "brightdata_scraper_results",
    "BrightDataSearchComponent": "brightdata_search",
}

__all__ = [
    "BrightDataFindScrapersComponent",
    "BrightDataReadPageComponent",
    "BrightDataRunScraperComponent",
    "BrightDataScraperResultsComponent",
    "BrightDataSearchComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import Bright Data components on attribute access."""
    if attr_name not in _dynamic_imports:
        msg = f"module '{__name__}' has no attribute '{attr_name}'"
        raise AttributeError(msg)
    try:
        result = import_mod(attr_name, _dynamic_imports[attr_name], __name__)
    except (ModuleNotFoundError, ImportError, AttributeError) as e:
        msg = f"Could not import '{attr_name}' from '{__name__}': {e}"
        raise AttributeError(msg) from e
    globals()[attr_name] = result
    return result


def __dir__() -> list[str]:
    """List the lazily imported component names."""
    return list(__all__)
