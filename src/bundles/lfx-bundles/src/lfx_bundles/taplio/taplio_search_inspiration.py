"""Search high-performing LinkedIn posts in the Taplio inspiration library."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import IntInput, MessageTextInput, Output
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

MAX_DAYS_OLD = 365


class TaplioSearchInspirationComponent(Component):
    """Return one row per matching post, with its author, metrics and URL."""

    display_name = "Taplio Search Inspiration"
    description = (
        "Search high-performing LinkedIn posts by other creators in the Taplio inspiration library. "
        "Each search counts toward a daily allowance that depends on the plan."
    )
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioSearchInspiration"

    inputs = [
        api_key_input(),
        MessageTextInput(
            name="query",
            display_name="Keywords",
            info="What the posts should be about.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="author",
            display_name="Author",
            info="Optional. Only posts by this member: their linkedin.com/in/ URL or the username after /in/.",
            advanced=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="language",
            display_name="Language",
            info="Optional. A language code such as en or fr.",
            advanced=True,
            tool_mode=True,
        ),
        IntInput(
            name="min_likes",
            display_name="Minimum Likes",
            info="Optional. Only posts with at least this many likes. 0 means no minimum.",
            value=0,
            advanced=True,
            tool_mode=True,
        ),
        IntInput(
            name="max_days_old",
            display_name="Maximum Age in Days",
            info=f"Optional. Only posts published in the last N days, up to {MAX_DAYS_OLD}. 0 means any age.",
            value=0,
            advanced=True,
            tool_mode=True,
        ),
        limit_input(),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Posts", name="posts", method="search_inspiration"),
    ]

    async def search_inspiration(self) -> DataFrame:
        """Return one row per post; ``text`` is the post text."""
        try:
            query = text_value(self.query)
            if not query:
                msg = "Enter keywords to search for."
                raise TaplioAPIError(msg)
            min_likes = int(self.min_likes or 0)
            max_days_old = min(int(self.max_days_old or 0), MAX_DAYS_OLD)
            items = envelope_list(
                await taplio_request(
                    "GET",
                    "/inspirations",
                    api_key=self.api_key,
                    timeout=self.timeout,
                    params={
                        "query": query,
                        "author": text_value(self.author),
                        "lang": text_value(self.language),
                        "min_likes": min_likes if min_likes > 0 else None,
                        "max_days_old": max_days_old if max_days_old > 0 else None,
                        "limit": clamp_limit(self.limit),
                    },
                )
            )
        except TaplioAPIError as exc:
            return await error_frame(self, exc)

        rows = [item_data(item) for item in items]
        self.status = rows
        return DataFrame(rows)
