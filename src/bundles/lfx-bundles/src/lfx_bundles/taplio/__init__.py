from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.utils.lazy_import import import_mod

if TYPE_CHECKING:
    from .taplio_account_analytics import TaplioAccountAnalyticsComponent
    from .taplio_create_comment_draft import TaplioCreateCommentDraftComponent
    from .taplio_create_draft import TaplioCreateDraftComponent
    from .taplio_delete_comment_draft import TaplioDeleteCommentDraftComponent
    from .taplio_delete_draft import TaplioDeleteDraftComponent
    from .taplio_find_comments import TaplioFindCommentsComponent
    from .taplio_find_posts import TaplioFindPostsComponent
    from .taplio_list_comment_drafts import TaplioListCommentDraftsComponent
    from .taplio_list_drafts import TaplioListDraftsComponent
    from .taplio_list_feeds import TaplioListFeedsComponent
    from .taplio_list_posts import TaplioListPostsComponent
    from .taplio_post_analytics import TaplioPostAnalyticsComponent
    from .taplio_publish_post import TaplioPublishPostComponent
    from .taplio_schedule_post import TaplioSchedulePostComponent
    from .taplio_search_inspiration import TaplioSearchInspirationComponent
    from .taplio_send_comment_draft import TaplioSendCommentDraftComponent
    from .taplio_unschedule_post import TaplioUnschedulePostComponent
    from .taplio_update_draft import TaplioUpdateDraftComponent

_dynamic_imports = {
    "TaplioAccountAnalyticsComponent": "taplio_account_analytics",
    "TaplioCreateCommentDraftComponent": "taplio_create_comment_draft",
    "TaplioCreateDraftComponent": "taplio_create_draft",
    "TaplioDeleteCommentDraftComponent": "taplio_delete_comment_draft",
    "TaplioDeleteDraftComponent": "taplio_delete_draft",
    "TaplioFindCommentsComponent": "taplio_find_comments",
    "TaplioFindPostsComponent": "taplio_find_posts",
    "TaplioListCommentDraftsComponent": "taplio_list_comment_drafts",
    "TaplioListDraftsComponent": "taplio_list_drafts",
    "TaplioListFeedsComponent": "taplio_list_feeds",
    "TaplioListPostsComponent": "taplio_list_posts",
    "TaplioPostAnalyticsComponent": "taplio_post_analytics",
    "TaplioPublishPostComponent": "taplio_publish_post",
    "TaplioSchedulePostComponent": "taplio_schedule_post",
    "TaplioSearchInspirationComponent": "taplio_search_inspiration",
    "TaplioSendCommentDraftComponent": "taplio_send_comment_draft",
    "TaplioUnschedulePostComponent": "taplio_unschedule_post",
    "TaplioUpdateDraftComponent": "taplio_update_draft",
}

__all__ = [
    "TaplioAccountAnalyticsComponent",
    "TaplioCreateCommentDraftComponent",
    "TaplioCreateDraftComponent",
    "TaplioDeleteCommentDraftComponent",
    "TaplioDeleteDraftComponent",
    "TaplioFindCommentsComponent",
    "TaplioFindPostsComponent",
    "TaplioListCommentDraftsComponent",
    "TaplioListDraftsComponent",
    "TaplioListFeedsComponent",
    "TaplioListPostsComponent",
    "TaplioPostAnalyticsComponent",
    "TaplioPublishPostComponent",
    "TaplioSchedulePostComponent",
    "TaplioSearchInspirationComponent",
    "TaplioSendCommentDraftComponent",
    "TaplioUnschedulePostComponent",
    "TaplioUpdateDraftComponent",
]


def __getattr__(attr_name: str) -> Any:
    """Lazily import Taplio components on attribute access."""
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
