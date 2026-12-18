"""Replace the text of a Taplio post draft."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import MessageTextInput, MultilineInput, Output
from lfx.schema.data import Data

from lfx_bundles.taplio.taplio_common import (
    DOCUMENTATION_URL,
    TaplioAPIError,
    api_key_input,
    envelope_object,
    error_data,
    required_id,
    taplio_request,
    text_value,
    timeout_input,
    with_text,
)


class TaplioUpdateDraftComponent(Component):
    """Replace the text of an existing post draft."""

    display_name = "Taplio Update Post Draft"
    description = "Replace the text of an existing Taplio post draft."
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioUpdateDraft"

    inputs = [
        api_key_input(),
        MessageTextInput(
            name="draft_id",
            display_name="Draft ID",
            info="The ID of the post draft, as returned by Taplio Create Post Draft or Taplio List Post Drafts.",
            required=True,
            tool_mode=True,
        ),
        MultilineInput(
            name="content",
            display_name="Post Text",
            info="The new text of the post, up to 3,000 characters.",
            required=True,
            tool_mode=True,
        ),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Draft", name="draft", method="update_post_draft"),
    ]

    async def update_post_draft(self) -> Data:
        """Return the updated draft; ``text`` is the post text."""
        try:
            draft_id = required_id(self.draft_id, "draft ID")
            content = text_value(self.content)
            if not content:
                msg = "Enter the new text of the post."
                raise TaplioAPIError(msg)
            draft = envelope_object(
                await taplio_request(
                    "PATCH",
                    f"/posts/drafts/{draft_id}",
                    api_key=self.api_key,
                    timeout=self.timeout,
                    json_body={"content": content},
                )
            )
        except TaplioAPIError as exc:
            return await error_data(self, exc)

        result = Data(data=with_text(draft, str(draft.get("content") or "")))
        self.status = result
        return result
