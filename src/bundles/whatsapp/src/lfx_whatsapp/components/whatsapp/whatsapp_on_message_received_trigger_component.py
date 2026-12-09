"""Start a flow for each text message a customer sends to the business phone."""

from typing import Any

from lfx.io import Output
from lfx.schema.message import Message

from lfx_whatsapp._triggers import WhatsAppEventTriggerComponent, text_message, trigger_inputs


class WhatsAppOnMessageReceivedTriggerComponent(WhatsAppEventTriggerComponent):
    display_name = "WhatsApp: On Message Received"
    description = (
        "Receive text messages sent to the business phone. Every WhatsApp trigger that receives messages runs its "
        "own flow, so reply from only one of them."
    )
    name = "WhatsAppOnMessageReceivedTrigger"
    trigger_kind = "whatsapp.message.received"
    capability_ids = ("whatsapp.trigger.message.received.webhook",)
    inputs = trigger_inputs("received", recipients=False)
    outputs = [
        Output(display_name="Event", name="trigger_event", method="build_event"),
        Output(display_name="Message", name="message", method="build_message"),
    ]

    def owns(self, data: dict[str, Any]) -> bool:
        return data.get("event") == "message"

    def build_message(self) -> Message:
        data = self.event_data()
        return text_message(data.get("text", ""), data.get("session_key", ""))
