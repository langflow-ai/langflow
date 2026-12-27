from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .grades_businesses import GradesBusinessesComponent
    from .grades_reply_draft import GradesReplyDraftComponent
    from .grades_review_request import GradesReviewRequestComponent
    from .grades_review_summary import GradesReviewSummaryComponent
    from .grades_reviews_search import GradesReviewsSearchComponent

_dynamic_imports = {
    "GradesBusinessesComponent": "grades_businesses",
    "GradesReplyDraftComponent": "grades_reply_draft",
    "GradesReviewRequestComponent": "grades_review_request",
    "GradesReviewSummaryComponent": "grades_review_summary",
    "GradesReviewsSearchComponent": "grades_reviews_search",
}

__all__ = [
    "GradesBusinessesComponent",
    "GradesReplyDraftComponent",
    "GradesReviewRequestComponent",
    "GradesReviewSummaryComponent",
    "GradesReviewsSearchComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import Grades.com components on attribute access."""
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
