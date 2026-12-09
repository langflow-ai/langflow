"""Start a flow when WhatsApp cannot deliver a message the business sent."""

from lfx.io import Output
from lfx.schema.data import Data
from lfx.schema.message import Message

from lfx_whatsapp._triggers import WhatsAppStatusTriggerComponent, text_message, trigger_inputs


class WhatsAppOnMessageFailedTriggerComponent(WhatsAppStatusTriggerComponent):
    display_name = "WhatsApp: On Message Failed"
    description = (
        "Run when WhatsApp reports that a message from the business phone could not be delivered. A WhatsApp "
        "message this flow sends that fails too runs the flow again, so do not send one to a number that Allowed "
        "Recipient Numbers accepts."
    )
    name = "WhatsAppOnMessageFailedTrigger"
    trigger_kind = "whatsapp.message.failed"
    capability_ids = ("whatsapp.trigger.message.failed.webhook",)
    event_status = "failed"
    inputs = trigger_inputs("failed", recipients=True)
    outputs = [
        Output(display_name="Event", name="trigger_event", method="build_event"),
        Output(display_name="Failure", name="failure", method="build_failure"),
        Output(display_name="Error Text", name="error_text", method="build_error_text"),
    ]

    def build_failure(self) -> Data:
        """The failed message and Langflow's safe guidance. Meta's own error text is never kept."""
        data = self.event_data()
        if not data:
            return Data(data={})
        result = {
            "message_id": data.get("message_id"),
            "recipient": data.get("sender"),
            "delivery_error": data.get("delivery_error", ""),
        }
        if "delivery_error_code" in data:
            result["delivery_error_code"] = data["delivery_error_code"]
        return Data(data=result)

    def build_error_text(self) -> Message:
        data = self.event_data()
        return text_message(data.get("delivery_error", ""), data.get("session_key", ""))
