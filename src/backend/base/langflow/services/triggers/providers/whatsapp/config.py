"""Validate the WhatsApp receiver's public configuration."""

from lfx.integrations.models import ConnectionRef
from lfx_whatsapp._components import recipient

from langflow.services.triggers.providers.whatsapp.events import LEGACY_KIND, MESSAGE_KIND, STATUS_KINDS

MAX_SENDERS = 1000

#: Settings of the combined trigger saved by earlier releases.
LEGACY_FIELDS = ("connection", "allowed_senders", "receive_messages", "receive_statuses", "delivery_mode")
#: Settings of an event-specific trigger. Its kind selects the items it
#: receives, so it has no message or status switches.
EVENT_FIELDS = ("connection", "allowed_senders", "delivery_mode")
EVENT_KINDS = frozenset({MESSAGE_KIND, *STATUS_KINDS})


def _connection(config: dict) -> str | None:
    connection = config.get("connection")
    if connection:
        ref = ConnectionRef.parse(connection)
        if ref.provider != "whatsapp":
            msg = "Use a WhatsApp connection."
            raise ValueError(msg)
        connection = ref.to_handle()
    return connection


def _senders(config: dict) -> list[str]:
    senders = config.get("allowed_senders") or []
    if not isinstance(senders, list) or len(senders) > MAX_SENDERS:
        msg = "Provide at most 1000 allowed WhatsApp senders."
        raise ValueError(msg)
    return sorted({recipient(value) for value in senders if not isinstance(value, str) or value.strip()})


def _event_config(config: dict) -> dict:
    if set(config) - set(EVENT_FIELDS):
        msg = "Unsupported WhatsApp trigger configuration."
        raise ValueError(msg)
    connection = _connection(config)
    senders = _senders(config)
    if config.get("delivery_mode") not in {None, "auto", "push"}:
        msg = "WhatsApp triggers use push delivery."
        raise ValueError(msg)
    return {"connection": connection, "allowed_senders": senders, "delivery_mode": "push"}


def normalize_config(kind: str, config: dict) -> dict:
    if kind in EVENT_KINDS:
        return _event_config(config)
    if kind != LEGACY_KIND or set(config) - set(LEGACY_FIELDS):
        msg = "Unsupported WhatsApp trigger configuration."
        raise ValueError(msg)
    connection = _connection(config)
    senders = _senders(config)
    messages = config.get("receive_messages", True)
    statuses = config.get("receive_statuses", False)
    if (
        type(messages) is not bool
        or type(statuses) is not bool
        or not (messages or statuses)
        or config.get("delivery_mode") not in {None, "auto", "push"}
    ):
        msg = "Select at least one WhatsApp event type and push delivery."
        raise ValueError(msg)
    return {
        "connection": connection,
        "allowed_senders": senders,
        "receive_messages": messages,
        "receive_statuses": statuses,
        "delivery_mode": "push",
    }
