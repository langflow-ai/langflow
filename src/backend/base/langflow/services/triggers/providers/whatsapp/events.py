"""Verify signed raw WhatsApp batches and route normalized safe fields to triggers.

Meta sends every message and status for an app's WABA to one callback, and
several WhatsApp triggers can share that callback. A batch is therefore
verified and parsed once, with no trigger's settings applied
(:func:`parse_batch`). Each trigger then takes the items its kind and settings
select (:func:`route`).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from lfx_whatsapp._client import redact

from langflow.services.triggers.ingress.verifiers import (
    IngressRejected,
    IngressRequest,
    IngressSecrets,
    Verified,
    state_digest,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

_MESSAGE_ID = re.compile(r"[A-Za-z0-9_.:+/=-]{1,512}\Z")
_USER = re.compile(r"[1-9][0-9]{6,14}\Z")
MAX_BODY = 1024 * 1024
MAX_ITEMS = 256


MAX_VERIFY_TOKEN = 1024
MAX_TEXT = 4096

#: The combined trigger saved by earlier releases. It selects messages,
#: statuses, or both with its own settings.
LEGACY_KIND = "whatsapp.event"
#: Delivery statuses Meta reports for messages the business sent.
STATUSES = ("sent", "delivered", "read", "failed", "deleted")
#: Event-specific trigger kinds and the item each one selects.
MESSAGE_KIND = "whatsapp.message.received"
STATUS_KINDS = {f"whatsapp.message.{status}": status for status in STATUSES}

_DELIVERY_ERRORS = {
    131026: "WhatsApp could not deliver this message. Check that the recipient uses WhatsApp and can receive messages.",
    131047: "The conversation's 24-hour reply window closed. Send an approved template to start a new conversation.",
    130429: "WhatsApp's sending rate limit was reached. Wait before sending again.",
    131048: "WhatsApp restricted this message because of the business account's messaging quality limits.",
    131049: "WhatsApp did not deliver this message under its recipient eligibility limits.",
}


@dataclass(frozen=True)
class BatchItem:
    """One message or status from a verified batch, before any trigger's filters.

    ``sender`` is the customer's number: the sender of a message, or the
    recipient of a status. ``data`` is the full normalized payload, including
    message text, which :func:`route` removes for a sender a trigger does not
    allow.
    """

    event: str
    message_id: str
    sender: str
    version: str
    data: Mapping[str, Any] = field(default_factory=dict)
    status: str | None = None


def _delivery_failure(row: dict) -> dict:
    errors = row.get("errors")
    code = None
    if isinstance(errors, list):
        for error in errors:
            if isinstance(error, dict) and type(error.get("code")) is int:
                code = error["code"]
                break
    result = {
        "delivery_error": _DELIVERY_ERRORS.get(
            code, "WhatsApp could not deliver this message. Check recipient and account eligibility."
        )
    }
    if code is not None:
        result["delivery_error_code"] = code
    return result


def read_challenge(request: IngressRequest) -> tuple[str, str]:
    """The verify token and challenge of Meta's verification GET, checked for shape only.

    Returns ``(verify_token, challenge)``. The caller compares the token with
    the receiver's stored digest. Nothing here reads the database, so a
    malformed request is refused before any lookup.
    """
    supplied = request.query.get("hub.verify_token", "")
    challenge = request.query.get("hub.challenge", "")
    if (
        request.provider != "whatsapp"
        or request.method != "GET"
        or request.body
        or request.query.get("hub.mode") != "subscribe"
        or not isinstance(supplied, str)
        or not supplied
        or len(supplied) > MAX_VERIFY_TOKEN
        or not isinstance(challenge, str)
        or not re.fullmatch(r"[0-9]{1,128}", challenge)
    ):
        msg = "bad_challenge"
        raise IngressRejected(msg)
    return supplied, challenge


def verify_challenge(request: IngressRequest, token_digest: str | None) -> str:
    """Return the challenge to echo when the verify token matches ``token_digest``."""
    supplied, challenge = read_challenge(request)
    if not token_digest or not hmac.compare_digest(state_digest(supplied), token_digest):
        msg = "bad_challenge"
        raise IngressRejected(msg)
    return challenge


def _check_signature(request: IngressRequest, app_secret: str | None) -> None:
    signature = request.header("x-hub-signature-256") or ""
    if (
        request.provider != "whatsapp"
        or request.method != "POST"
        or len(request.body) > MAX_BODY
        or not app_secret
        or not re.fullmatch(r"sha256=[0-9a-f]{64}", signature)
    ):
        msg = "bad_signature"
        raise IngressRejected(msg)
    expected = "sha256=" + hmac.new(app_secret.encode(), request.body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        msg = "bad_signature"
        raise IngressRejected(msg)


def _bad_payload() -> IngressRejected:
    return IngressRejected("bad_payload")


def _item(row: Any, *, event: str, waba_id: str, phone_id: str, app_secret: str) -> BatchItem | None:
    """Normalize one message or status row, or skip one no trigger can use."""
    if not isinstance(row, dict):
        raise _bad_payload()
    message_id = row.get("id")
    timestamp = row.get("timestamp")
    sender = row.get("from" if event == "message" else "recipient_id")
    if (
        not isinstance(message_id, str)
        or not _MESSAGE_ID.fullmatch(message_id)
        or not isinstance(timestamp, str)
        or not re.fullmatch(r"[0-9]{1,12}", timestamp)
    ):
        raise _bad_payload()
    if not isinstance(sender, str) or not _USER.fullmatch(sender):
        return None
    data: dict[str, Any] = {
        "provider": "whatsapp",
        "event": event,
        "waba_id": waba_id,
        "phone_id": phone_id,
        "message_id": message_id,
        "sender": sender,
        "timestamp": timestamp,
        "session_key": f"whatsapp:{waba_id}:{phone_id}:{sender}",
    }
    if event == "message":
        if row.get("type") != "text":
            return None
        text = row.get("text")
        if not isinstance(text, dict) or not isinstance(text.get("body"), str) or len(text["body"]) > MAX_TEXT:
            # Skipped like a message type no trigger takes. Refusing the batch
            # would drop every other item, for every trigger sharing it.
            return None
        data["text"] = redact(text["body"], app_secret)
        return BatchItem(event=event, message_id=message_id, sender=sender, version="message", data=data)
    status = row.get("status")
    if not isinstance(status, str) or status not in STATUSES:
        return None
    data["status"] = status
    if status == "failed":
        data.update(_delivery_failure(row))
    return BatchItem(
        event=event, message_id=message_id, sender=sender, version=f"{status}:{timestamp}", data=data, status=status
    )


def parse_batch(
    request: IngressRequest, *, app_secret: str | None, waba_id: str | None, phone_id: str | None
) -> tuple[BatchItem, ...]:
    """Verify Meta's signature and normalize every item for this WABA and phone.

    No trigger's settings apply here, so one parse serves every trigger that
    shares the receiver. A malformed envelope, or a row without a valid id or
    timestamp, rejects the whole batch, and so does a batch over ``MAX_ITEMS``
    rows, so no trigger is ever handed part of one. A text message whose body
    is missing, not a string, or longer than ``MAX_TEXT`` is skipped instead,
    as a single-trigger receiver with messages turned off skipped it. Entries
    for another WABA or phone are ignored.
    """
    _check_signature(request, app_secret)
    secret = app_secret or ""
    try:
        payload = json.loads(request.body)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise _bad_payload() from None
    if (
        not isinstance(payload, dict)
        or payload.get("object") != "whatsapp_business_account"
        or not isinstance(payload.get("entry"), list)
    ):
        raise _bad_payload()
    items: list[BatchItem] = []
    count = 0
    for entry in payload["entry"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("changes"), list):
            raise _bad_payload()
        if not waba_id or entry.get("id") != waba_id:
            continue
        for change in entry["changes"]:
            if not isinstance(change, dict):
                raise _bad_payload()
            if change.get("field") != "messages":
                continue
            value = change.get("value")
            if not isinstance(value, dict) or value.get("messaging_product") != "whatsapp":
                raise _bad_payload()
            metadata = value.get("metadata")
            if not phone_id or not isinstance(metadata, dict) or metadata.get("phone_number_id") != phone_id:
                continue
            for field_name, event in (("messages", "message"), ("statuses", "status")):
                rows = value.get(field_name, [])
                if not isinstance(rows, list):
                    raise _bad_payload()
                for row in rows:
                    count += 1
                    if count > MAX_ITEMS:
                        raise _bad_payload()
                    item = _item(row, event=event, waba_id=waba_id, phone_id=phone_id, app_secret=secret)
                    if item is not None:
                        items.append(item)
    return tuple(items)


def selects(kind: str, config: Mapping[str, Any], item: BatchItem) -> bool:
    """Whether a trigger of ``kind`` with ``config`` wants ``item`` at all."""
    if kind == LEGACY_KIND:
        if item.event == "message":
            return bool(config.get("receive_messages", True))
        return bool(config.get("receive_statuses", False))
    if kind == MESSAGE_KIND:
        return item.event == "message"
    status = STATUS_KINDS.get(kind)
    return status is not None and item.event == "status" and item.status == status


def route(kind: str, config: Mapping[str, Any], item: BatchItem) -> dict[str, Any] | None:
    """The canonical item one trigger receives, or ``None`` when it does not want it.

    Every kind applies the trigger's allow list to the customer's number. An
    item from a number the list leaves out is still returned, without its
    text and with ``skip_reason``, so the ledger records it as skipped.
    """
    if not selects(kind, config, item):
        return None
    data = dict(item.data)
    allowed = config.get("allowed_senders")
    filtered = bool(allowed and item.sender not in allowed)
    if filtered:
        data.pop("text", None)
    return {
        "provider": "whatsapp",
        "resource": data["phone_id"],
        "id": item.message_id,
        "version": item.version,
        "data": data,
        "session_key": data["session_key"],
        **({"skip_reason": "sender_not_allowed"} if filtered else {}),
    }


def verify(request: IngressRequest, secrets: IngressSecrets, *, tolerance_s: int) -> Verified:  # noqa: ARG001
    """Verify and route a batch for one trigger.

    The receiver's shared ingress hook handles every delivery. This adapter
    keeps the per-trigger contract the provider registry requires of a push
    kind, using the same parse and routing rules.
    """
    batch = parse_batch(
        request, app_secret=secrets.signing_secret, waba_id=secrets.resource_id, phone_id=secrets.channel_id
    )
    kind = secrets.target_kind or LEGACY_KIND
    routed = (route(kind, secrets.target_config, item) for item in batch)
    return Verified(
        dedupe_suffix=hashlib.sha256(request.body).hexdigest(),
        source_items=tuple(item for item in routed if item is not None),
        response_body="",
        response_media_type="text/plain",
        response_status=200,
    )
