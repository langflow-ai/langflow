"""Start a flow when WhatsApp reports a message as delivered."""

from lfx_whatsapp._triggers import WhatsAppStatusTriggerComponent, trigger_inputs


class WhatsAppOnMessageDeliveredTriggerComponent(WhatsAppStatusTriggerComponent):
    display_name = "WhatsApp: On Message Delivered"
    description = "Run when WhatsApp reports that a message from the business phone was delivered."
    name = "WhatsAppOnMessageDeliveredTrigger"
    trigger_kind = "whatsapp.message.delivered"
    capability_ids = ("whatsapp.trigger.message.delivered.webhook",)
    event_status = "delivered"
    inputs = trigger_inputs("delivered", recipients=True)
