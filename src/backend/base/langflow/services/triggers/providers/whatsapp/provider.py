"""Installed WhatsApp extension descriptor."""

from __future__ import annotations

from typing import TYPE_CHECKING

from lfx_whatsapp._client import ORIGIN, SCOPES
from lfx_whatsapp.components import whatsapp as installed_components

from langflow.services.triggers.providers.registry import TriggerKind, TriggerProvider
from langflow.services.triggers.providers.whatsapp.config import EVENT_FIELDS, LEGACY_FIELDS, normalize_config
from langflow.services.triggers.providers.whatsapp.credentials import validate_manual_credential
from langflow.services.triggers.providers.whatsapp.events import LEGACY_KIND, MESSAGE_KIND, verify
from langflow.services.triggers.providers.whatsapp.lifecycle import prepare, provision, revoke
from langflow.services.triggers.providers.whatsapp.receiver import MECHANISM, release, shared_ingress

if TYPE_CHECKING:
    from types import ModuleType

#: The combined trigger saved by earlier releases. Its kind, component, and
#: settings never change.
LEGACY = TriggerKind(
    kind=LEGACY_KIND,
    component="WhatsAppOnEventTriggerComponent",
    display_name="WhatsApp: On Message or Status",
    config_fields=LEGACY_FIELDS,
    required_scopes=SCOPES,
    identity="service",
    push_mechanism=MECHANISM,
)

#: Event-specific triggers: kind, component class, and palette name. Each one
#: receives one message or status type through the shared receiver.
EVENT_TRIGGERS = (
    (MESSAGE_KIND, "WhatsAppOnMessageReceivedTriggerComponent", "WhatsApp: On Message Received"),
    ("whatsapp.message.sent", "WhatsAppOnMessageSentTriggerComponent", "WhatsApp: On Message Sent"),
    ("whatsapp.message.delivered", "WhatsAppOnMessageDeliveredTriggerComponent", "WhatsApp: On Message Delivered"),
    ("whatsapp.message.read", "WhatsAppOnMessageReadTriggerComponent", "WhatsApp: On Message Read"),
    ("whatsapp.message.failed", "WhatsAppOnMessageFailedTriggerComponent", "WhatsApp: On Message Failed"),
    ("whatsapp.message.deleted", "WhatsAppOnMessageDeletedTriggerComponent", "WhatsApp: On Message Deleted"),
)


def installed_kinds(components: ModuleType) -> tuple[TriggerKind, ...]:
    """The combined trigger, then every event-specific trigger the installed bundle ships.

    Discovery rejects the whole provider when a declared component is missing
    from the loaded bundle. ``lfx-whatsapp`` releases before 0.2.0 ship only the
    combined trigger, so declaring the newer kinds against one of them would
    also stop every saved combined trigger.
    """
    return (
        LEGACY,
        *(
            TriggerKind(
                kind=kind,
                component=component,
                display_name=display_name,
                config_fields=EVENT_FIELDS,
                required_scopes=SCOPES,
                identity="service",
                push_mechanism=MECHANISM,
            )
            for kind, component, display_name in EVENT_TRIGGERS
            if hasattr(components, component)
        ),
    )


PROVIDER = TriggerProvider(
    provider_id="whatsapp",
    bundle="whatsapp",
    kinds=installed_kinds(installed_components),
    normalize_config=normalize_config,
    prepare=prepare,
    provision=provision,
    revoke=revoke,
    verify=verify,
    # Meta accepts one callback per app and WABA, so every WhatsApp trigger
    # shares one receiver. Each delivery is verified once and fanned out.
    shared_ingress=shared_ingress,
    release=release,
    api_origins=(ORIGIN,),
    validate_manual_credential=validate_manual_credential,
)
