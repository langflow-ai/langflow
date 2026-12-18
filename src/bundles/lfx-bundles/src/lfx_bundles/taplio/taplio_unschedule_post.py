"""Take a scheduled Taplio post out of the queue."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, Output
from lfx.schema.data import Data

from lfx_bundles.taplio.taplio_common import (
    DOCUMENTATION_URL,
    TaplioAPIError,
    api_key_input,
    envelope_object,
    error_data,
    required_id,
    taplio_request,
    timeout_input,
    with_text,
)


class TaplioUnschedulePostComponent(Component):
    """Turn a scheduled post back into a draft."""

    display_name = "Taplio Unschedule Post"
    description = (
        "Take a scheduled post out of the Taplio queue and turn it back into a draft. "
        "Requires the Starter plan or above."
    )
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioUnschedulePost"

    inputs = [
        api_key_input(),
        MessageTextInput(
            name="post_id",
            display_name="Scheduled Post ID",
            info="The ID of the scheduled post, as returned by Taplio Schedule Post or Taplio List Posts.",
            required=True,
            tool_mode=True,
        ),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Draft", name="draft", method="unschedule_post"),
    ]

    async def unschedule_post(self) -> Data:
        """Return the post as a draft again."""
        try:
            post_id = required_id(self.post_id, "scheduled post ID")
            draft = envelope_object(
                await taplio_request(
                    "POST", f"/posts/drafts/{post_id}/unschedule", api_key=self.api_key, timeout=self.timeout
                )
            )
        except TaplioAPIError as exc:
            return await error_data(self, exc)

        result = Data(data=with_text(draft, str(draft.get("content") or "")))
        self.status = result
        return result
