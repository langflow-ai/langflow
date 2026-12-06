from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import BoolInput, MessageTextInput
from lfx.schema.data import Data
from lfx.template.field.base import Output

from lfx_postyard._client import api_key_input, checked_id, run


class PostyardMarkHandledComponent(Component):
    display_name = "Postyard: Mark Handled"
    description = (
        "Mark one email as handled once it needs nothing more, so it drops out of lists. Never changes what is unread."
    )
    documentation = "https://postyard.dev/docs"
    icon = "mail-check"
    name = "PostyardMarkHandled"

    inputs = [
        api_key_input(),
        MessageTextInput(name="message_id", display_name="Message ID", required=True, tool_mode=True),
        BoolInput(name="handled", display_name="Handled", value=True, info="Off removes the mark."),
    ]
    outputs = [Output(display_name="Result", name="result", method="postyard_mark_handled")]

    def postyard_mark_handled(self) -> Data:
        message_id = checked_id("Message ID", self.message_id)
        handled = self.handled is not False
        run(self.postyard_api_key, lambda client: client.messages.set_handled(message_id, handled))
        result = Data(data={"message_id": message_id, "handled": handled})
        self.status = result
        return result
