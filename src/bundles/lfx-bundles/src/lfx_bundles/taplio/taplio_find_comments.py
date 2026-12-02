"""Find comments on LinkedIn posts that are still worth a reply, with Taplio."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output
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

MAX_POSTS = 10


class TaplioFindCommentsComponent(Component):
    """Return one row per comment worth a reply, with its commenter, text and ``comment_urn``."""

    display_name = "Taplio Find Comments to Reply To"
    description = (
        "Find comments on LinkedIn posts that are still worth a reply. The user's own comments and the ones "
        "already answered are left out. Requires the Growth plan or above."
    )
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioFindComments"

    inputs = [
        api_key_input(),
        MessageTextInput(
            name="post_ids",
            display_name="Posts",
            info=f"1 to {MAX_POSTS} LinkedIn post URLs or URNs, separated by commas.",
            required=True,
            tool_mode=True,
        ),
        limit_input(),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Comments", name="comments", method="find_comments_to_reply"),
    ]

    async def find_comments_to_reply(self) -> DataFrame:
        """Return one row per comment; ``text`` is the comment text."""
        try:
            posts = [part.strip() for part in text_value(self.post_ids).split(",") if part.strip()]
            if not posts:
                msg = "Enter at least one LinkedIn post URL or URN."
                raise TaplioAPIError(msg)
            if len(posts) > MAX_POSTS:
                msg = f"Enter at most {MAX_POSTS} posts; got {len(posts)}."
                raise TaplioAPIError(msg)
            items = envelope_list(
                await taplio_request(
                    "GET",
                    "/engagement/comments",
                    api_key=self.api_key,
                    timeout=self.timeout,
                    params={"post_ids": ",".join(posts), "limit": clamp_limit(self.limit)},
                )
            )
        except TaplioAPIError as exc:
            return await error_frame(self, exc)

        rows = [item_data(item, "text") for item in items]
        self.status = rows
        return DataFrame(rows)
