from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .sitelas_ask_assistant import SitelasAskAssistantComponent
    from .sitelas_create_site import SitelasCreateSiteComponent
    from .sitelas_get_request import SitelasGetRequestComponent
    from .sitelas_list_sites import SitelasListSitesComponent
    from .sitelas_list_submissions import SitelasListSubmissionsComponent
    from .sitelas_list_templates import SitelasListTemplatesComponent

_dynamic_imports = {
    "SitelasAskAssistantComponent": "sitelas_ask_assistant",
    "SitelasCreateSiteComponent": "sitelas_create_site",
    "SitelasGetRequestComponent": "sitelas_get_request",
    "SitelasListSitesComponent": "sitelas_list_sites",
    "SitelasListSubmissionsComponent": "sitelas_list_submissions",
    "SitelasListTemplatesComponent": "sitelas_list_templates",
}

__all__ = [
    "SitelasAskAssistantComponent",
    "SitelasCreateSiteComponent",
    "SitelasGetRequestComponent",
    "SitelasListSitesComponent",
    "SitelasListSubmissionsComponent",
    "SitelasListTemplatesComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import Sitelas components on attribute access."""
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
    return list(__all__)
