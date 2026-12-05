from lfx.components.input_output.voice_input import store_call_message
from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import BoolInput, HandleInput
from lfx.schema.message import Message
from lfx.template.field.base import Output
from lfx.utils.constants import MESSAGE_SENDER_AI, MESSAGE_SENDER_NAME_AI


class VoiceOutputComponent(Component):
    """Where a live voice call's reply leaves the flow.

    The text that reaches this node is what the voice model speaks to the caller.
    """

    display_name = "Voice Output"
    description = "End of a live voice call. The voice model speaks the text that reaches here."
    icon = "Volume2"
    name = "VoiceOutput"
    beta = True

    inputs = [
        HandleInput(
            name="input_value",
            display_name="Spoken Reply",
            info="The reply to speak, usually from the Voice Agent.",
            input_types=["Message"],
            required=True,
        ),
        BoolInput(
            name="should_store_message",
            display_name="Store Messages",
            info="Store the spoken reply in the chat history.",
            value=True,
            advanced=True,
        ),
    ]
    outputs = [
        Output(display_name="Spoken Message", name="message", method="message_response"),
    ]

    async def message_response(self) -> Message:
        text = self.input_value.text if isinstance(self.input_value, Message) else str(self.input_value or "")
        session_id = self.graph.session_id or ""
        message = Message(
            text=text,
            sender=MESSAGE_SENDER_AI,
            sender_name=MESSAGE_SENDER_NAME_AI,
            session_id=session_id,
            flow_id=self.graph.flow_id,
        )
        if session_id and self.should_store_message:
            message = await store_call_message(self, message)
        self.status = message.text
        return message
