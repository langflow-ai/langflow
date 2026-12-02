"""List the Taplio post drafts."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import Output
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
    timeout_input,
)


class TaplioListDraftsComponent(Component):
    """List the post drafts, newest first, one row per draft."""

    display_name = "Taplio List Post Drafts"
    description = "List the user's Taplio post drafts, newest first, with their ID and text."
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioListDrafts"

    inputs = [
        api_key_input(),
        limit_input(),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Drafts", name="drafts", method="list_post_drafts"),
    ]

    async def list_post_drafts(self) -> DataFrame:
        """Return one row per draft; ``text`` is the post text."""
        try:
            items = envelope_list(
                await taplio_request(
                    "GET",
                    "/posts/drafts",
                    api_key=self.api_key,
                    timeout=self.timeout,
                    params={"limit": clamp_limit(self.limit)},
                )
            )
        except TaplioAPIError as exc:
            return await error_frame(self, exc)

        rows = [item_data(item) for item in items]
        self.status = rows
        return DataFrame(rows)
