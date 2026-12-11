from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .suprsonic_company import SuprsonicCompanyComponent
    from .suprsonic_email_verify import SuprsonicEmailVerifyComponent
    from .suprsonic_scrape import SuprsonicScrapeComponent
    from .suprsonic_search import SuprsonicSearchComponent

_dynamic_imports = {
    "SuprsonicCompanyComponent": "suprsonic_company",
    "SuprsonicEmailVerifyComponent": "suprsonic_email_verify",
    "SuprsonicScrapeComponent": "suprsonic_scrape",
    "SuprsonicSearchComponent": "suprsonic_search",
}

__all__ = [
    "SuprsonicCompanyComponent",
    "SuprsonicEmailVerifyComponent",
    "SuprsonicScrapeComponent",
    "SuprsonicSearchComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import Suprsonic components on attribute access."""
    if attr_name not in _dynamic_imports:
        msg = f"module '{__name__}' has no attribute '{attr_name}'"
        raise AttributeError(msg)
    try:
        # This is the package's __init__, so its module name is the package the components import from.
        result = import_mod(attr_name, _dynamic_imports[attr_name], __name__)
    except (ModuleNotFoundError, ImportError, AttributeError) as e:
        msg = f"Could not import '{attr_name}' from '{__name__}': {e}"
        raise AttributeError(msg) from e
    globals()[attr_name] = result
    return result


def __dir__() -> list[str]:
    """List the lazily imported component names."""
    return list(__all__)
