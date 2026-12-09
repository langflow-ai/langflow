"""Verify a qstate notary receipt."""

from __future__ import annotations

from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MultilineInput, Output
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.qstate.qstate_common import (
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    QstateAPIError,
    parse_json_object,
    qstate_post,
    record_sha256,
)


def unwrap_receipt(value: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Split a qstate Swap Receipt answer into its receipt and swap record.

    A bare receipt, or ``{"receipt": ...}`` (the body qstate documents for
    ``POST /api/verify``), comes back with no record: only its signatures are checked.
    Any other object holding the receipt under ``receipt`` is a Swap Receipt answer,
    which must carry its signed swap record under ``record``.
    """
    inner = value.get("receipt")
    if "signature" in value or not isinstance(inner, dict):
        return value, None
    if set(value) == {"receipt"}:
        return inner, None
    record = value.get("record")
    if not isinstance(record, dict):
        msg = (
            "A qstate Swap Receipt answer must include its swap record as a JSON object under 'record'. "
            "To check the signatures only, pass the receipt itself."
        )
        raise QstateAPIError(msg)
    return inner, record


class QstateVerifyReceiptComponent(Component):
    """Check both signatures of a qstate receipt.

    A receipt is valid only when its ML-DSA-87 and SLH-DSA-SHAKE-256f signatures both
    verify against the notary key and the signed fields match. For a qstate Swap
    Receipt answer, the swap record must also hash to the signed value, so an edited
    record is caught. For a batch receipt, pass the item to also check its Merkle
    proof. An invalid receipt is a result (``valid: false``), not an error.
    """

    display_name = "qstate Verify Receipt"
    description = (
        "Verify a qstate post-quantum receipt: both signatures (ML-DSA-87 and SLH-DSA) and the signed fields. Free."
    )
    documentation = DOCUMENTATION_URL
    icon = "Qstate"
    name = "QstateVerifyReceipt"

    inputs = [
        MultilineInput(
            name="receipt",
            display_name="Receipt",
            info="The receipt JSON exactly as issued, or a whole qstate Swap Receipt answer, "
            "whose swap record is then checked against the signed hash.",
            required=True,
            tool_mode=True,
        ),
        MultilineInput(
            name="batch_item",
            display_name="Batch Item",
            info="Batch receipts only: the item JSON {hash, index, audit_path} to check against the batch root.",
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for qstate to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Verification", name="verification", method="verify_receipt"),
    ]

    def verify_receipt(self) -> Data:
        """Return the verification as one ``Data``; ``valid`` is true only when everything checks out."""
        try:
            receipt, record = unwrap_receipt(parse_json_object(self.receipt, "receipt"))
            payload: dict[str, Any] = {"receipt": receipt}
            if str(self.batch_item or "").strip():
                payload["item"] = parse_json_object(self.batch_item, "batch item")
            body = qstate_post(
                "/api/verify",
                payload,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                result_on_error_key="valid",
            )
        except QstateAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(data={"error": str(exc), "text": str(exc)})

        if record is not None:
            # The service checks the signatures over the receipt's hash; the record is checked here.
            record_matches = record_sha256(record) == str(receipt.get("hash") or "").lower()
            body = {**body, "record_matches_hash": record_matches}
            if not record_matches:
                body["valid"] = False
                text = "Not valid: the swap record does not match the hash the receipt signs."
                result = Data(data={**body, "text": text})
                self.status = result
                return result
        if body.get("valid") is True:
            text = "Valid: both signatures (ML-DSA-87 and SLH-DSA) verify and the signed fields match."
            if record is not None:
                text += " The swap record matches the signed hash."
        else:
            reason = body.get("error") or "a signature or a signed field does not match"
            text = f"Not valid: {reason}."
        result = Data(data={**body, "text": text})
        self.status = result
        return result
