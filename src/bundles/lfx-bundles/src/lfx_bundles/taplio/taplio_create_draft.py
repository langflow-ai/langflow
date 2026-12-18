"""Create a LinkedIn post draft in Taplio."""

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


class TaplioCreateDraftComponent(Component):
    """Create a post draft, optionally with one image, video, GIF or PDF attached from a public URL."""

    display_name = "Taplio Create Post Draft"
    description = (
        "Create a LinkedIn post draft in Taplio, optionally with media from a public URL. "
        "Nothing is published until the draft is scheduled or published."
    )
    documentation = DOCUMENTATION_URL
    icon = "Taplio"
    name = "TaplioCreateDraft"

    inputs = [
        api_key_input(),
        MultilineInput(
            name="content",
            display_name="Post Text",
            info="The text of the post, up to 3,000 characters.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="media_url",
            display_name="Media URL",
            info="Optional. A public https URL of an image, video, GIF or PDF to attach. Taplio downloads the file.",
            advanced=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="document_title",
            display_name="Document Title",
            info="Optional. The title LinkedIn shows for a PDF. Defaults to the file name.",
            advanced=True,
        ),
        timeout_input(),
    ]

    outputs = [
        Output(display_name="Draft", name="draft", method="create_post_draft"),
    ]

    async def create_post_draft(self) -> Data:
        """Return the created draft; ``text`` is the post text."""
        content = text_value(self.content)
        media_url = text_value(self.media_url)
        try:
            if not content:
                msg = "Enter the text of the post."
                raise TaplioAPIError(msg)
            if media_url and not media_url.startswith("https://"):
                msg = f"Enter a public https URL for the media; got {media_url!r}."
                raise TaplioAPIError(msg)
            draft = envelope_object(
                await taplio_request(
                    "POST", "/posts/drafts", api_key=self.api_key, timeout=self.timeout, json_body={"content": content}
                )
            )
            if media_url:
                try:
                    draft = envelope_object(
                        await taplio_request(
                            "POST",
                            f"/posts/drafts/{draft.get('id')}/upload-url",
                            api_key=self.api_key,
                            timeout=self.timeout,
                            json_body={"url": media_url, "document_title": text_value(self.document_title)},
                        )
                    )
                except TaplioAPIError as exc:
                    # The draft exists: keep its fields next to the error so a flow can reuse or delete it.
                    msg = f"The draft {draft.get('id')} was created, but the media could not be attached. {exc}"
                    result = await error_data(self, TaplioAPIError(msg))
                    result.data = {**draft, **result.data}
                    return result
        except TaplioAPIError as exc:
            return await error_data(self, exc)

        result = Data(data=with_text(draft, str(draft.get("content") or "")))
        self.status = result
        return result
