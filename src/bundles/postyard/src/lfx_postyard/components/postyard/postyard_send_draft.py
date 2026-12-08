from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import MessageTextInput
from lfx.schema.data import Data
from lfx.template.field.base import Output

from lfx_postyard._client import api_key_input, checked_id, run


class PostyardSendDraftComponent(Component):
    """Only drafts are sent: a draft is sent once at most, also when a flow runs again."""

    display_name = "Postyard: Send Draft"
    description = (
        "Send an existing draft to its recipients at once. This cannot be undone. Needs an API key with the "
        "mail.send permission: Postyard refuses a Read and draft key. Use it only when the user asked for this draft "
        "to be sent."
    )
    documentation = "https://postyard.dev/docs"
    icon = "send"
    name = "PostyardSendDraft"

    inputs = [
        api_key_input(),
        MessageTextInput(name="draft_id", display_name="Draft ID", required=True, tool_mode=True),
        MessageTextInput(
            name="idempotency_key",
            display_name="Idempotency Key",
            info="Leave empty for a first attempt. After an attempt whose outcome is unknown, the key its error names.",
            advanced=True,
            tool_mode=True,
        ),
    ]
    outputs = [Output(display_name="Send", name="send", method="postyard_send_draft")]

    def postyard_send_draft(self) -> Data:
        draft_id = checked_id("Draft ID", self.draft_id)
        send = run(
            self.postyard_api_key,
            lambda client: client.drafts.send(draft_id, idempotency_key=self.idempotency_key or None),
            send=True,
        )
        result = Data(data={"sent": True, "send": send})
        self.status = result
        return result
