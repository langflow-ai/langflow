from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .instagram_posts import TensorustInstagramPostsComponent
    from .linkedin_jobs import TensorustLinkedInJobsComponent
    from .tensorust_business_screen import TensorustBusinessScreenComponent
    from .tensorust_grounding import TensorustGroundingCheckComponent
    from .tensorust_router import TensorustRouterComponent

_dynamic_imports = {
    "TensorustBusinessScreenComponent": "tensorust_business_screen",
    "TensorustGroundingCheckComponent": "tensorust_grounding",
    "TensorustInstagramPostsComponent": "instagram_posts",
    "TensorustLinkedInJobsComponent": "linkedin_jobs",
    "TensorustRouterComponent": "tensorust_router",
}

__all__ = [
    "TensorustBusinessScreenComponent",
    "TensorustGroundingCheckComponent",
    "TensorustInstagramPostsComponent",
    "TensorustLinkedInJobsComponent",
    "TensorustRouterComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import Tensorust components on attribute access."""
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
