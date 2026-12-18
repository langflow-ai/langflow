"""List the curated creator feeds available in Taplio."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import Output
from lfx.schema.dataframe import DataFrame

from lfx_bundles.taplio.taplio_common import (
    DOCUMENTATION_URL,
    TaplioAPIError,
    api_key_input,
    envelope_list,
    error_frame,
    item_data,
    taplio_request,
    timeout_input,
)


class TaplioListFeedsComponent(Component):
    """Return one row per curated feed, with its ``id`` and ``name``."""

    display_name = "Taplio List Curated Feeds"
    description = (
        "List the curated creator feeds available in Taplio, to use as the feed ID in Taplio Find Posts to Comment On."
    )
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioListFeeds"

    inputs = [
        api_key_input(),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Feeds", name="feeds", method="list_curated_feeds"),
    ]

    async def list_curated_feeds(self) -> DataFrame:
        """Return one row per feed; ``text`` is the feed name."""
        try:
            items = envelope_list(
                await taplio_request("GET", "/engagement/feeds", api_key=self.api_key, timeout=self.timeout)
            )
        except TaplioAPIError as exc:
            return await error_frame(self, exc)

        rows = [item_data(item, "name") for item in items]
        self.status = rows
        return DataFrame(rows)
