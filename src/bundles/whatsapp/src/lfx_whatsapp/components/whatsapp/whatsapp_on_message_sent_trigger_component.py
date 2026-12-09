"""Start a flow when WhatsApp reports a message as sent."""

from lfx_whatsapp._triggers import WhatsAppStatusTriggerComponent, trigger_inputs


class WhatsAppOnMessageSentTriggerComponent(WhatsAppStatusTriggerComponent):
    display_name = "WhatsApp: On Message Sent"
    description = (
        "Run when WhatsApp reports that a message from the business phone was sent. A WhatsApp message this flow "
        "sends is reported sent too and runs the flow again, so do not send one to a number that Allowed "
        "Recipient Numbers accepts."
    )
    name = "WhatsAppOnMessageSentTrigger"
    trigger_kind = "whatsapp.message.sent"
    capability_ids = ("whatsapp.trigger.message.sent.webhook",)
    event_status = "sent"
    inputs = trigger_inputs("sent", recipients=True)
