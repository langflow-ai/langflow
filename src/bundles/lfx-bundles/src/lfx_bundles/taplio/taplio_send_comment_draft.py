"""Send a Taplio comment draft to LinkedIn."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output
from lfx.schema.data import Data

from lfx_bundles.taplio.taplio_common import (
    DOCUMENTATION_URL,
    LINKEDIN_ACTION_NOTICE,
    TaplioAPIError,
    api_key_input,
    envelope_object,
    error_data,
    required_id,
    taplio_request,
    timeout_input,
    with_text,
)


class TaplioSendCommentDraftComponent(Component):
    """Queue a comment draft for posting on LinkedIn."""

    display_name = "Taplio Send Comment Draft"
    description = (
        "Queue a Taplio comment draft for posting. Taplio posts it on LinkedIn under the user's name minutes "
        "to hours later; it can be cancelled in Taplio until then. Requires the Growth plan or above. "
        f"{LINKEDIN_ACTION_NOTICE}"
    )
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioSendCommentDraft"

    inputs = [
        api_key_input(),
        MessageTextInput(
            name="comment_draft_id",
            display_name="Comment Draft ID",
            info="The ID of the comment draft to send.",
            required=True,
            tool_mode=True,
        ),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Comment Draft", name="comment_draft", method="send_comment_draft"),
    ]

    async def send_comment_draft(self) -> Data:
        """Return the queued comment draft, with its ``scheduled_for`` time."""
        try:
            draft_id = required_id(self.comment_draft_id, "comment draft ID")
            draft = envelope_object(
                await taplio_request(
                    "POST", f"/comments/drafts/{draft_id}/commit", api_key=self.api_key, timeout=self.timeout
                )
            )
        except TaplioAPIError as exc:
            return await error_data(self, exc)

        result = Data(data=with_text(draft, str(draft.get("content") or "")))
        self.status = result
        return result
