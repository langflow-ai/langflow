"""Get the comments of a YouTube video with Stonebridge's Actor on Apify."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, DropdownInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.stonebridge.stonebridge_common import (
    APIFY_CREDENTIAL_INFO,
    COMMENTS_ACTOR,
    DOCUMENTATION_URL,
    StonebridgeAPIError,
    choice,
    clamp_int,
    run_actor,
)

MAX_COMMENTS_LIMIT = 500
SORT_ORDERS = ["top", "newest"]


class StonebridgeYouTubeCommentsComponent(Component):
    """Get the public comments of one YouTube video, optionally with replies."""

    display_name = "Stonebridge YouTube Comments"
    description = "Get the comments of a YouTube video through Apify, optionally with replies."
    documentation = f"{DOCUMENTATION_URL}/youtube-comments-scraper"
    icon = "Captions"
    name = "StonebridgeYouTubeComments"

    inputs = [
        SecretStrInput(
            name="apify_token",
            display_name="Apify API Token",
            info=APIFY_CREDENTIAL_INFO,
            required=True,
        ),
        MessageTextInput(
            name="video",
            display_name="Video",
            info="A YouTube video link or 11-character video ID.",
            required=True,
            tool_mode=True,
        ),
        IntInput(
            name="max_comments",
            display_name="Max Comments",
            info=f"How many comments to return, replies included, 1 to {MAX_COMMENTS_LIMIT}.",
            value=50,
            advanced=True,
        ),
        DropdownInput(
            name="sort_by",
            display_name="Sort By",
            info="Top comments first, or newest first.",
            options=SORT_ORDERS,
            value="top",
            advanced=True,
        ),
        BoolInput(
            name="include_replies",
            display_name="Include Replies",
            info="Also return replies to the comments.",
            value=False,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Comments", name="comments", method="get_comments"),
    ]

    async def get_comments(self) -> DataFrame:
        """Return one row per comment: text, author, likeCount, replyCount, publishedTimeText and isReply."""
        try:
            video = str(self.video or "").strip()
            if not video:
                msg = "Enter a YouTube video link or video ID."
                raise StonebridgeAPIError(msg)
            actor_input = {
                "videos": [video],
                "maxComments": clamp_int(self.max_comments, 50, 1, MAX_COMMENTS_LIMIT),
                "sortBy": choice(self.sort_by, SORT_ORDERS, "top"),
                "includeReplies": bool(self.include_replies),
            }
            items = await run_actor(COMMENTS_ACTOR, actor_input, api_token=self.apify_token)
            comments = [item for item in items if item.get("commentId")]
            if not comments:
                errors = [str(item["error"]) for item in items if item.get("error")]
                msg = errors[0] if errors else "No comments were found for this video."
                raise StonebridgeAPIError(msg)
        except StonebridgeAPIError as exc:
            await logger.aerror(str(exc))
            self.status = str(exc)
            return DataFrame([Data(data={"error": str(exc)})])
        self.status = f"{len(comments)} comments."
        return DataFrame([Data(data=item) for item in comments])
