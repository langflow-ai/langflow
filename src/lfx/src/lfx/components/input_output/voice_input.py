from uuid import UUID

from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import BoolInput, MultilineInput
from lfx.memory import astore_message
from lfx.schema.message import Message
from lfx.template.field.base import Output
from lfx.utils.constants import MESSAGE_SENDER_NAME_USER, MESSAGE_SENDER_USER


async def store_call_message(component: Component, message: Message) -> Message:
    """Save one side of a voice turn to the chat history.

    ``send_message`` only stores messages from Chat Input/Output nodes, so voice nodes
    write the row themselves, as Message History does in Store mode.
    """
    flow_id = component.graph.flow_id
    if isinstance(flow_id, str):
        try:
            flow_id = UUID(flow_id)
        except ValueError:
            flow_id = None
    stored = await astore_message(message, flow_id=flow_id, user_id=getattr(component.graph, "user_id", None))
    return stored[0] if stored else message


class VoiceInputComponent(Component):
    """Where a live voice call enters the flow.

    The call's audio goes from the caller's app straight to the voice provider, never
    through the graph. Each time the voice model hands a question to the flow, Langflow
    puts the caller's words in ``input_value`` and runs the flow. A flow with this node
    gets the live voice button in the Playground.
    """

    display_name = "Voice Input"
    description = "Start of a live voice call. Gives the caller's words to the Voice Agent, one question at a time."
    icon = "Mic"
    name = "VoiceInput"
    beta = True

    inputs = [
        MultilineInput(
            name="input_value",
            display_name="Caller Text",
            info="Filled in by the call with the caller's words. Type here to test the flow without a call.",
        ),
        BoolInput(
            name="should_store_message",
            display_name="Store Messages",
            info="Store the caller's words in the chat history.",
            value=True,
            advanced=True,
        ),
    ]
    outputs = [
        Output(display_name="Caller Message", name="message", method="message_response"),
    ]

    async def message_response(self) -> Message:
        session_id = self.graph.session_id or ""
        message = Message(
            text=self.input_value or "",
            sender=MESSAGE_SENDER_USER,
            sender_name=MESSAGE_SENDER_NAME_USER,
            session_id=session_id,
            flow_id=self.graph.flow_id,
        )
        if session_id and self.should_store_message:
            message = await store_call_message(self, message)
        self.status = message.text
        return message
