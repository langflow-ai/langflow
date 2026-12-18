"""Delete a Taplio comment draft."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output
from lfx.schema.data import Data

from lfx_bundles.taplio.taplio_common import (
    DOCUMENTATION_URL,
    TaplioAPIError,
    api_key_input,
    error_data,
    required_id,
    taplio_request,
    timeout_input,
    with_text,
)


class TaplioDeleteCommentDraftComponent(Component):
    """Delete a comment draft that has not been sent."""

    display_name = "Taplio Delete Comment Draft"
    description = "Delete a Taplio comment draft that has not been sent. Requires the Growth plan or above."
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioDeleteCommentDraft"

    inputs = [
        api_key_input(),
        MessageTextInput(
            name="comment_draft_id",
            display_name="Comment Draft ID",
            info="The ID of the comment draft to delete.",
            required=True,
            tool_mode=True,
        ),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Result", name="result", method="delete_comment_draft"),
    ]

    async def delete_comment_draft(self) -> Data:
        """Return ``{"id", "deleted": true}`` once the comment draft is gone."""
        try:
            draft_id = required_id(self.comment_draft_id, "comment draft ID")
            await taplio_request("DELETE", f"/comments/drafts/{draft_id}", api_key=self.api_key, timeout=self.timeout)
        except TaplioAPIError as exc:
            return await error_data(self, exc)

        result = Data(data=with_text({"id": draft_id, "deleted": True}, f"Deleted the comment draft {draft_id}."))
        self.status = result
        return result
