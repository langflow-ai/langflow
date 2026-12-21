"""Delete a Taplio post draft."""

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


class TaplioDeleteDraftComponent(Component):
    """Delete a post draft that has not been scheduled or published."""

    display_name = "Taplio Delete Post Draft"
    description = "Delete a Taplio post draft. A deleted draft cannot be recovered."
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioDeleteDraft"

    inputs = [
        api_key_input(),
        MessageTextInput(
            name="draft_id",
            display_name="Draft ID",
            info="The ID of the post draft to delete.",
            required=True,
            tool_mode=True,
        ),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Result", name="result", method="delete_post_draft"),
    ]

    async def delete_post_draft(self) -> Data:
        """Return ``{"id", "deleted": true}`` once the draft is gone."""
        try:
            draft_id = required_id(self.draft_id, "draft ID")
            await taplio_request("DELETE", f"/posts/drafts/{draft_id}", api_key=self.api_key, timeout=self.timeout)
        except TaplioAPIError as exc:
            return await error_data(self, exc)

        result = Data(data=with_text({"id": draft_id, "deleted": True}, f"Deleted the post draft {draft_id}."))
        self.status = result
        return result
