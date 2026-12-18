"""Publish a Taplio post draft on LinkedIn now."""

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


class TaplioPublishPostComponent(Component):
    """Publish a post draft on LinkedIn right away."""

    display_name = "Taplio Publish Post Now"
    description = (
        "Publish a Taplio post draft on LinkedIn right away, under the user's name. "
        f"Taplio sends it within minutes. Requires the Starter plan or above. {LINKEDIN_ACTION_NOTICE}"
    )
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioPublishPost"

    inputs = [
        api_key_input(),
        MessageTextInput(
            name="draft_id",
            display_name="Draft ID",
            info="The ID of the post draft to publish.",
            required=True,
            tool_mode=True,
        ),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Post", name="post", method="publish_post_now"),
    ]

    async def publish_post_now(self) -> Data:
        """Return the post, with status ``sending`` until LinkedIn has it."""
        try:
            draft_id = required_id(self.draft_id, "draft ID")
            post = envelope_object(
                await taplio_request(
                    "POST", f"/posts/drafts/{draft_id}/commit", api_key=self.api_key, timeout=self.timeout
                )
            )
        except TaplioAPIError as exc:
            return await error_data(self, exc)

        result = Data(data=with_text(post, str(post.get("content") or "")))
        self.status = result
        return result
