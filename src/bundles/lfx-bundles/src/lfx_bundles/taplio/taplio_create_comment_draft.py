"""Create a LinkedIn comment draft in Taplio."""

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
    taplio_request,
    text_value,
    timeout_input,
    with_text,
)


class TaplioCreateCommentDraftComponent(Component):
    """Create a comment, or a reply to a comment, as a draft that is not posted."""

    display_name = "Taplio Create Comment Draft"
    description = (
        "Create a comment on a LinkedIn post, or a reply to a comment, as a Taplio draft. Nothing is posted "
        "until the draft is sent. The user can review it in Taplio under Engage > Comment drafts. "
        "Requires the Growth plan or above."
    )
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioCreateCommentDraft"

    inputs = [
        api_key_input(),
        MessageTextInput(
            name="post_urn",
            display_name="Post URN",
            info="The LinkedIn post URN, such as urn:li:activity:7361375991576829952, from Taplio Find Posts.",
            required=True,
            tool_mode=True,
        ),
        MultilineInput(
            name="content",
            display_name="Comment Text",
            info="The text of the comment, up to 1,250 characters.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="reply_to",
            display_name="Reply to Comment",
            info="Optional. The comment URN to reply to, from Taplio Find Comments. Empty comments on the post.",
            advanced=True,
            tool_mode=True,
        ),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Comment Draft", name="comment_draft", method="create_comment_draft"),
    ]

    async def create_comment_draft(self) -> Data:
        """Return the comment draft; ``text`` is the comment text."""
        try:
            post_urn = text_value(self.post_urn)
            content = text_value(self.content)
            if not post_urn.startswith("urn:li:"):
                msg = f"Enter a LinkedIn post URN, such as urn:li:activity:7361375991576829952; got {post_urn!r}."
                raise TaplioAPIError(msg)
            if not content:
                msg = "Enter the text of the comment."
                raise TaplioAPIError(msg)
            draft = envelope_object(
                await taplio_request(
                    "POST",
                    "/comments/drafts",
                    api_key=self.api_key,
                    timeout=self.timeout,
                    json_body={"post_urn": post_urn, "content": content, "comment_id": text_value(self.reply_to)},
                )
            )
        except TaplioAPIError as exc:
            return await error_data(self, exc)

        result = Data(data=with_text(draft, str(draft.get("content") or "")))
        self.status = result
        return result
