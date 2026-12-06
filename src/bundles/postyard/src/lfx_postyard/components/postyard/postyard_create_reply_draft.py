from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import BoolInput, MessageTextInput, MultilineInput
from lfx.schema.data import Data
from lfx.template.field.base import Output

from lfx_postyard._client import api_key_input, checked_id, drafted, run


class PostyardCreateReplyDraftComponent(Component):
    display_name = "Postyard: Create Reply Draft"
    description = (
        "Save a reply to one email as a draft in the same thread, for a person to review and send from their "
        "mail app. Recipients come from the original message. Nothing is sent."
    )
    documentation = "https://postyard.dev/docs"
    icon = "reply"
    name = "PostyardCreateReplyDraft"

    inputs = [
        api_key_input(),
        MessageTextInput(name="message_id", display_name="Message ID", required=True, tool_mode=True),
        MultilineInput(
            name="text",
            display_name="Text",
            required=True,
            info="The reply as plain text, without the quoted original.",
            tool_mode=True,
        ),
        BoolInput(
            name="reply_all",
            display_name="Reply to All",
            value=False,
            info="Also address everyone else on the original message.",
        ),
    ]
    outputs = [Output(display_name="Draft", name="draft", method="postyard_create_reply_draft")]

    def postyard_create_reply_draft(self) -> Data:
        message_id = checked_id("Message ID", self.message_id)
        draft = run(
            self.postyard_api_key,
            lambda client: client.drafts.create_reply(message_id, text=self.text or "", reply_all=bool(self.reply_all)),
        )
        result = Data(data=drafted(draft))
        self.status = result
        return result
