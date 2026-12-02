"""List the Taplio comment drafts."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, Output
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
COMMENT_STATUSES = [ANY_STATUS, "draft", "pending", "posted", "failed", "cancelled"]


class TaplioListCommentDraftsComponent(Component):
    """List comment drafts, newest first, one row per draft with its status."""

    display_name = "Taplio List Comment Drafts"
    description = (
        "List the user's Taplio comment drafts, newest first, with their status: draft, pending (queued), "
        "posted, failed or cancelled. Requires the Growth plan or above."
    )
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioListCommentDrafts"

    inputs = [
        api_key_input(),
        DropdownInput(
            name="draft_status",
            display_name="Status",
            info="Only comment drafts with this status.",
            options=COMMENT_STATUSES,
            value=ANY_STATUS,
            tool_mode=True,
        ),
        limit_input(),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Comment Drafts", name="comment_drafts", method="list_comment_drafts"),
    ]

    async def list_comment_drafts(self) -> DataFrame:
        """Return one row per comment draft; ``text`` is the comment text."""
        try:
            status = text_value(self.draft_status).lower() or ANY_STATUS
            if status not in COMMENT_STATUSES:
                msg = f"Choose a status from: {', '.join(COMMENT_STATUSES)}; got {status!r}."
                raise TaplioAPIError(msg)
            items = envelope_list(
                await taplio_request(
                    "GET",
                    "/comments/drafts",
                    api_key=self.api_key,
                    timeout=self.timeout,
                    params={"status": None if status == ANY_STATUS else status, "limit": clamp_limit(self.limit)},
                )
            )
        except TaplioAPIError as exc:
            return await error_frame(self, exc)

        rows = [item_data(item) for item in items]
        self.status = rows
        return DataFrame(rows)
