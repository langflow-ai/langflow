"""Shared declaration for the event-specific WhatsApp triggers.

Every WhatsApp trigger of one owner shares a single callback receiver. These
triggers therefore hold no event switches: each kind selects one item type,
an inbound text message or one delivery status, and the server routes each
verified batch to every trigger that wants it.

The classes here live outside ``components/whatsapp`` so the bundle loader does
not list them in the palette.
"""

from __future__ import annotations

from typing import Any, ClassVar

from lfx.base.triggers.base import BaseTriggerComponent
from lfx.io import Output, StrInput
from lfx.schema.data import Data
from lfx.schema.message import Message

from lfx_whatsapp._components import connection_input

#: Delivery statuses Meta reports for messages the business sent.
STATUSES = ("sent", "delivered", "read", "failed", "deleted")


def text_message(text: str, session_id: str) -> Message:
    """A text-only message, the same as ``Message(text=..., session_id=...)``.

    ``Message.text`` is a computed property, so the text goes in through ``data``.
    """
    return Message(data={"text": text}, session_id=session_id)


def trigger_inputs(event: str, *, recipients: bool) -> list:
    """Inputs of one event-specific trigger.

    A status describes a message the business sent, so its allow list holds
    recipient numbers. The saved field keeps the name ``allowed_senders``, as on
    the combined trigger, and the server applies it to the customer's number
    of every item.
    """
    if recipients:
        label = "Allowed Recipient Numbers"
        info = "Optional digits-only recipient allowlist. Empty accepts statuses for every recipient."
    else:
        label = "Allowed Sender Numbers"
        info = "Optional digits-only sender allowlist. Empty accepts all senders for this business phone."
    return [
        connection_input(f"whatsapp.trigger.message.{event}.webhook", required=False),
        StrInput(name="allowed_senders", display_name=label, is_list=True, value=[], info=info),
        StrInput(name="delivery_mode", display_name="Delivery", value="push", show=False),
    ]


class WhatsAppEventTriggerComponent(BaseTriggerComponent):
    """One kind of WhatsApp event, received through the owner's shared receiver."""

    provider = "whatsapp"
    icon = "WhatsApp"
    needs_connection = True
    config_fields: ClassVar[tuple[str, ...]] = ("connection", "allowed_senders", "delivery_mode")

    def trigger_config(self) -> dict:
        return {name: getattr(self, name, None) for name in self.config_fields}

    def build_event(self) -> Data:
        result = super().build_event()
        data = self._whatsapp_data(result)
        if data.get("event") == "message":
            self.status = "Message received"
        elif data.get("event") == "status" and data.get("status") in STATUSES:
            self.status = f"Status {data['status']}"
        return result

    def event_data(self) -> dict[str, Any]:
        """The normalized WhatsApp item of the firing event, or an empty dict on a manual run."""
        return self._whatsapp_data(self.build_event())

    @staticmethod
    def _whatsapp_data(event: Data) -> dict[str, Any]:
        payload = event.data.get("payload", {})
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        return data if isinstance(data, dict) and data.get("provider") == "whatsapp" else {}


class WhatsAppStatusTriggerComponent(WhatsAppEventTriggerComponent):
    """A delivery status for a message the business sent."""

    #: The status this trigger receives. Its outputs read only that status.
    event_status: ClassVar[str] = ""

    outputs = [
        Output(display_name="Event", name="trigger_event", method="build_event"),
        Output(display_name="Status", name="delivery_status", method="build_status"),
    ]

    def status_data(self) -> dict[str, Any]:
        """The firing status, or an empty dict when the event is not this trigger's status."""
        data = self.event_data()
        if data.get("event") != "status" or data.get("status") != self.event_status:
            return {}
        return data

    def build_status(self) -> Data:
        data = self.status_data()
        if not data:
            return Data(data={})
        return Data(
            data={
                "message_id": data.get("message_id"),
                "recipient": data.get("sender"),
                "status": data.get("status"),
                "timestamp": data.get("timestamp"),
            }
        )
