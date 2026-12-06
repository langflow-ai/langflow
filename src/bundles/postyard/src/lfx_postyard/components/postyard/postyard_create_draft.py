from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import MessageTextInput, MultilineInput
from lfx.schema.data import Data
from lfx.template.field.base import Output

from lfx_postyard._client import addresses, api_key_input, checked_id, drafted, run


class PostyardCreateDraftComponent(Component):
    display_name = "Postyard: Create Draft"
    description = (
        "Save a new email as a draft, for a person to review and send from their mail app. Nothing is sent. "
        "To answer an email, use the reply draft instead."
    )
    documentation = "https://postyard.dev/docs"
    icon = "file-pen"
    name = "PostyardCreateDraft"

    inputs = [
        api_key_input(),
        MessageTextInput(name="mailbox_id", display_name="Mailbox ID", required=True, tool_mode=True),
        MessageTextInput(
            name="to", display_name="To", required=True, info="Addresses, separated by commas.", tool_mode=True
        ),
        MessageTextInput(name="cc", display_name="Cc", info="Addresses, separated by commas.", tool_mode=True),
        MessageTextInput(
            name="bcc", display_name="Bcc", info="Addresses, separated by commas.", advanced=True, tool_mode=True
        ),
        MessageTextInput(name="subject", display_name="Subject", required=True, tool_mode=True),
        MultilineInput(name="text", display_name="Text", required=True, tool_mode=True),
    ]
    outputs = [Output(display_name="Draft", name="draft", method="postyard_create_draft")]

    def postyard_create_draft(self) -> Data:
        mailbox_id = checked_id("Mailbox ID", self.mailbox_id)
        draft = run(
            self.postyard_api_key,
            lambda client: client.drafts.create(
                mailbox_id,
                to=addresses(self.to),
                cc=addresses(self.cc),
                bcc=addresses(self.bcc),
                subject=self.subject or "",
                text=self.text or "",
            ),
        )
        result = Data(data=drafted(draft))
        self.status = result
        return result
