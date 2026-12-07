from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .socialtap_comments import SocialTapCommentsComponent
    from .socialtap_posts import SocialTapPostsComponent
    from .socialtap_profile import SocialTapProfileComponent
    from .socialtap_search import SocialTapSearchPostsComponent
    from .socialtap_transcript import SocialTapTranscriptComponent

_dynamic_imports = {
    "SocialTapCommentsComponent": "socialtap_comments",
    "SocialTapPostsComponent": "socialtap_posts",
    "SocialTapProfileComponent": "socialtap_profile",
    "SocialTapSearchPostsComponent": "socialtap_search",
    "SocialTapTranscriptComponent": "socialtap_transcript",
}

__all__ = [
    "SocialTapCommentsComponent",
    "SocialTapPostsComponent",
    "SocialTapProfileComponent",
    "SocialTapSearchPostsComponent",
    "SocialTapTranscriptComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import SocialTap components on attribute access."""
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
    return list(__all__)
