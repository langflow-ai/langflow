"""Start a flow when WhatsApp reports a message as read."""

from lfx_whatsapp._triggers import WhatsAppStatusTriggerComponent, trigger_inputs


class WhatsAppOnMessageReadTriggerComponent(WhatsAppStatusTriggerComponent):
    display_name = "WhatsApp: On Message Read"
    description = (
        "Run when WhatsApp reports that a message from the business phone was read. A WhatsApp message this flow "
        "sends runs the flow again once it is read, so do not send one to a number that Allowed Recipient "
        "Numbers accepts."
    )
    name = "WhatsAppOnMessageReadTrigger"
    trigger_kind = "whatsapp.message.read"
    capability_ids = ("whatsapp.trigger.message.read.webhook",)
    event_status = "read"
    inputs = trigger_inputs("read", recipients=True)
