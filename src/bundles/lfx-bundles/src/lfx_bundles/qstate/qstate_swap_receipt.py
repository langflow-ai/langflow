"""Get a post-quantum notary receipt for an executed swap from qstate."""

from __future__ import annotations

import re
from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import DropdownInput, FloatInput, MessageTextInput, Output
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.qstate.qstate_common import (
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    RECEIPT_CHAINS,
    QstateAPIError,
    qstate_post,
)

_EVM_TX = re.compile(r"^0x[0-9a-f]{64}$")
_COW_ORDER = re.compile(r"^0x[0-9a-f]{112}$")
_SOLANA_SIGNATURE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{64,90}$")
_QUOTE_ID = re.compile(r"^[A-Za-z0-9_\-]{4,80}$")


def receipt_payload(chain: Any, reference: Any, quote_id: Any) -> dict[str, Any]:
    """Build the request body, choosing tx_hash, order_uid or signature from the reference."""
    chain = str(chain or "").strip().lower()
    if chain not in RECEIPT_CHAINS:
        msg = f"Choose the chain from: {', '.join(RECEIPT_CHAINS)}; got {chain!r}."
        raise QstateAPIError(msg)
    reference = str(reference or "").strip()
    payload: dict[str, Any] = {"chain": chain}
    if chain == "solana":
        if not _SOLANA_SIGNATURE.match(reference):
            msg = f"Enter the Solana transaction signature of the swap; got {reference!r}."
            raise QstateAPIError(msg)
        payload["signature"] = reference
    else:
        reference = "0x" + reference.lower().removeprefix("0x")
        if _EVM_TX.match(reference):
            payload["tx_hash"] = reference
        elif _COW_ORDER.match(reference):
            payload["order_uid"] = reference
        else:
            msg = f"Enter the swap's transaction hash (0x + 64 hex) or CoW order uid (0x + 112 hex); got {reference!r}."
            raise QstateAPIError(msg)
    quote_id = str(quote_id or "").strip()
    if quote_id:
        if not _QUOTE_ID.match(quote_id):
            msg = f"Enter the quote_id from qstate Swap Quote; got {quote_id!r}."
            raise QstateAPIError(msg)
        payload["quote_id"] = quote_id
    return payload


class QstateSwapReceiptComponent(Component):
    """Issue a receipt for a swap that was executed on chain.

    qstate reads the transaction (or CoW order) from the chain, records what was
    swapped and the fee transfers, and signs the record with ML-DSA-87 and
    SLH-DSA-SHAKE-256f. The receipt can be checked later with qstate Verify Receipt.
    """

    display_name = "qstate Swap Receipt"
    description = (
        "Free post-quantum notary receipt (ML-DSA-87 + SLH-DSA) of an executed swap, read from the chain. "
        "Use it after signing and sending a qstate Swap Quote transaction."
    )
    documentation = DOCUMENTATION_URL
    icon = "Qstate"
    name = "QstateSwapReceipt"

    inputs = [
        DropdownInput(
            name="chain",
            display_name="Chain",
            info="The chain the swap was sent on.",
            options=RECEIPT_CHAINS,
            value="base",
            tool_mode=True,
        ),
        MessageTextInput(
            name="tx_hash",
            display_name="Transaction",
            info="The swap's EVM transaction hash, CoW order uid, or Solana transaction signature.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="quote_id",
            display_name="Quote ID",
            info="Optional quote_id from qstate Swap Quote, to match the receipt to its quote.",
            advanced=True,
            tool_mode=True,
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
        Output(display_name="Receipt", name="receipt", method="get_receipt"),
    ]

    def get_receipt(self) -> Data:
        """Return the signed record and its receipt as one ``Data``."""
        try:
            payload = receipt_payload(self.chain, self.tx_hash, self.quote_id)
            body = qstate_post(
                "/api/swap/receipt",
                payload,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
            )
        except QstateAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(data={"error": str(exc), "text": str(exc)})

        record = body.get("record")
        if not isinstance(record, dict):
            record = {}
        reference = record.get("tx_hash") or record.get("order_uid") or record.get("signature") or "the swap"
        text = f"Post-quantum receipt issued for {reference} on {record.get('chain', payload['chain'])}."
        if body.get("already_issued"):
            text = f"A receipt was already issued for {reference}; returning it."
        receipt = Data(data={**body, "text": text})
        self.status = receipt
        return receipt
