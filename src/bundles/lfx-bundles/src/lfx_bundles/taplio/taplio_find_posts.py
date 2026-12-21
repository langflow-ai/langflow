"""Find LinkedIn posts worth commenting on with Taplio."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, MessageTextInput, Output
from lfx.schema.dataframe import DataFrame

from lfx_bundles.taplio.taplio_common import (
    DOCUMENTATION_URL,
    TaplioAPIError,
    api_key_input,
    clamp_limit,
    envelope_list,
    error_frame,
    item_data,
    limit_input,
    taplio_request,
    text_value,
    timeout_input,
)

FEED_SOURCES = ["my_posts", "curated_feed", "for_you"]


class TaplioFindPostsComponent(Component):
    """Return one row per post worth engaging with, with its author, text, metrics and ``post_urn``."""

    display_name = "Taplio Find Posts to Comment On"
    description = (
        "Find LinkedIn posts worth engaging with: the user's own recent posts (my_posts), a curated creator "
        "feed (curated_feed, with a feed ID from Taplio List Curated Feeds) or the user's For You selection "
        "(for_you). Requires the Growth plan or above."
    )
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioFindPosts"

    inputs = [
        api_key_input(),
        DropdownInput(
            name="source",
            display_name="Source",
            info="Where to look: the user's own recent posts, a curated creator feed, or the For You selection.",
            options=FEED_SOURCES,
            value="my_posts",
            tool_mode=True,
        ),
        MessageTextInput(
            name="feed_id",
            display_name="Curated Feed ID",
            info="Only with the curated_feed source: a feed ID from Taplio List Curated Feeds.",
            tool_mode=True,
        ),
        limit_input(),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Posts", name="posts", method="find_posts_to_comment"),
    ]

    async def find_posts_to_comment(self) -> DataFrame:
        """Return one row per post; ``text`` is the post text."""
        try:
            source = text_value(self.source).lower() or FEED_SOURCES[0]
            if source not in FEED_SOURCES:
                msg = f"Choose a source from: {', '.join(FEED_SOURCES)}; got {source!r}."
                raise TaplioAPIError(msg)
            feed_id = text_value(self.feed_id)
            if source == "curated_feed" and not feed_id:
                msg = "Enter a curated feed ID. Taplio List Curated Feeds lists them."
                raise TaplioAPIError(msg)
            items = envelope_list(
                await taplio_request(
                    "GET",
                    "/engagement/feed",
                    api_key=self.api_key,
                    timeout=self.timeout,
                    params={
                        "source": source,
                        "feed": feed_id if source == "curated_feed" else None,
                        "limit": clamp_limit(self.limit),
                    },
                )
            )
        except TaplioAPIError as exc:
            return await error_frame(self, exc)

        rows = [item_data(item, "text") for item in items]
        self.status = rows
        return DataFrame(rows)
