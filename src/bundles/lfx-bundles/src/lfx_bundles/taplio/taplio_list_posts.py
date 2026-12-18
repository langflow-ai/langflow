"""List the scheduled and published LinkedIn posts in Taplio."""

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

ANY_STATUS = "any"
POST_STATUSES = [ANY_STATUS, "scheduled", "sending", "sent"]


class TaplioListPostsComponent(Component):
    """List posts, one row per post, with their status, dates, URL and metrics."""

    display_name = "Taplio List Posts"
    description = (
        "List the user's scheduled, sending or published LinkedIn posts in Taplio, "
        "with their status, dates, URL and metrics."
    )
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioListPosts"

    inputs = [
        api_key_input(),
        DropdownInput(
            name="post_status",
            display_name="Status",
            info="Only posts with this status. sent means published.",
            options=POST_STATUSES,
            value=ANY_STATUS,
            tool_mode=True,
        ),
        MessageTextInput(
            name="date_from",
            display_name="From",
            info="Optional. Only posts on or after this date (YYYY-MM-DD).",
            advanced=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="date_to",
            display_name="To",
            info="Optional. Only posts on or before this date (YYYY-MM-DD).",
            advanced=True,
            tool_mode=True,
        ),
        limit_input(),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Posts", name="posts", method="list_posts"),
    ]

    async def list_posts(self) -> DataFrame:
        """Return one row per post; ``text`` is the post text."""
        try:
            status = text_value(self.post_status).lower() or ANY_STATUS
            if status not in POST_STATUSES:
                msg = f"Choose a status from: {', '.join(POST_STATUSES)}; got {status!r}."
                raise TaplioAPIError(msg)
            items = envelope_list(
                await taplio_request(
                    "GET",
                    "/posts",
                    api_key=self.api_key,
                    timeout=self.timeout,
                    params={
                        "status": None if status == ANY_STATUS else status,
                        "from": text_value(self.date_from),
                        "to": text_value(self.date_to),
                        "limit": clamp_limit(self.limit),
                    },
                )
            )
        except TaplioAPIError as exc:
            return await error_frame(self, exc)

        rows = [item_data(item) for item in items]
        self.status = rows
        return DataFrame(rows)
