"""Start a flow when WhatsApp reports a message as deleted."""

from lfx_whatsapp._triggers import WhatsAppStatusTriggerComponent, trigger_inputs


class WhatsAppOnMessageDeletedTriggerComponent(WhatsAppStatusTriggerComponent):
    display_name = "WhatsApp: On Message Deleted"
    description = "Run when WhatsApp reports that a message in a conversation with the business phone was deleted."
    name = "WhatsAppOnMessageDeletedTrigger"
    trigger_kind = "whatsapp.message.deleted"
    capability_ids = ("whatsapp.trigger.message.deleted.webhook",)
    event_status = "deleted"
    inputs = trigger_inputs("deleted", recipients=True)
