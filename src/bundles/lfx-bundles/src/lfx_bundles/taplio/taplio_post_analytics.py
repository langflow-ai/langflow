"""Get the analytics of the user's published LinkedIn posts from Taplio."""

from __future__ import annotations

from datetime import datetime, timezone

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


class TaplioPostAnalyticsComponent(Component):
    """Return one row per published post with its impressions, likes, comments and shares."""

    display_name = "Taplio Post Analytics"
    description = (
        "Get the analytics of the user's published LinkedIn posts from Taplio: impressions, likes, comments "
        "and shares per post, for a date range."
    )
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioPostAnalytics"

    inputs = [
        api_key_input(),
        MessageTextInput(
            name="date_from",
            display_name="From",
            info="Optional. Only posts published on or after this date (YYYY-MM-DD).",
            tool_mode=True,
        ),
        MessageTextInput(
            name="date_to",
            display_name="To",
            info="Optional. Only posts published on or before this date (YYYY-MM-DD).",
            tool_mode=True,
        ),
        limit_input(),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Posts", name="posts", method="get_post_analytics"),
    ]

    async def get_post_analytics(self) -> DataFrame:
        """Return one row per post; ``text`` is the post text."""
        date_from = text_value(self.date_from)[:10]
        date_to = text_value(self.date_to)[:10]
        if date_from and not date_to:
            # The endpoint returns no posts for a start date without an end date.
            date_to = datetime.now(timezone.utc).date().isoformat()
        try:
            items = envelope_list(
                await taplio_request(
                    "GET",
                    "/analytics/posts",
                    api_key=self.api_key,
                    timeout=self.timeout,
                    params={
                        "from": date_from,
                        "to": date_to,
                        "limit": clamp_limit(self.limit),
                    },
                )
            )
        except TaplioAPIError as exc:
            return await error_frame(self, exc)

        rows = [item_data(item) for item in items]
        self.status = rows
        return DataFrame(rows)
