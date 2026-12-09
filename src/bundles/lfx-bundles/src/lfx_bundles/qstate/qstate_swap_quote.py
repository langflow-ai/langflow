"""Get a swap quote and an unsigned transaction from qstate."""

from __future__ import annotations

import re
from typing import Any

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, DropdownInput, FloatInput, IntInput, MessageTextInput, Output
from lfx.log.logger import logger
from lfx.schema.data import Data

from lfx_bundles.qstate.qstate_common import (
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    QUOTE_CHAINS,
    SWAP_SOURCES,
    QstateAPIError,
    format_amount,
    qstate_post,
)

_INTEGER = re.compile(r"^[0-9]{1,78}$")
_ADDRESS = re.compile(r"^[A-Za-z0-9:._\-]{20,128}$")
_NATIVE = {"native", "eth", "sol", "btc"}
_PARTNER = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,63}$")
MIN_SLIPPAGE_BPS = 1
MAX_SLIPPAGE_BPS = 1000


def _token(value: Any, label: str) -> str:
    token = str(value or "").strip()
    if token.lower() in _NATIVE:
        return token.lower()
    if not _ADDRESS.match(token):
        msg = f"Enter the {label} as a token address (EVM 0x..., Solana mint) or native; got {token!r}."
        raise QstateAPIError(msg)
    return token


def _wallet(value: Any, label: str) -> str:
    wallet = str(value or "").strip()
    if not _ADDRESS.match(wallet):
        msg = f"Enter the {label} as a wallet address; got {wallet!r}."
        raise QstateAPIError(msg)
    return wallet


def _chain(value: Any, label: str) -> str:
    chain = str(value or "").strip().lower()
    if chain not in QUOTE_CHAINS:
        msg = f"Choose the {label} from: {', '.join(QUOTE_CHAINS)}; got {chain!r}."
        raise QstateAPIError(msg)
    return chain


def summarize_quote(body: dict[str, Any]) -> str:
    """One line for people and agents: amounts, route and the fee."""
    fee = body.get("fee")
    if not isinstance(fee, dict):
        fee = {}
    route = body.get("source_name") or body.get("source") or "qstate"
    text = f"{format_amount(body.get('sell'))} -> {format_amount(body.get('buy'))} via {route}."
    if fee:
        percent, amount, recipient = fee.get("percent", "0.85%"), fee.get("amount", "?"), fee.get("recipient", "?")
        text += f" Fee {percent} ({amount} base units) to {recipient}."
    if body.get("transaction"):
        text += " Unsigned transaction included: sign and send it with the taker wallet."
    elif body.get("dry"):
        text += " Price only: no transaction."
    return text


class QstateSwapQuoteComponent(Component):
    """Quote a swap and build an unsigned transaction for the taker's own wallet.

    qstate compares 0x, KyberSwap, Velora, CoW, Jupiter, Relay, LI.FI, deBridge and
    THORChain and returns the best net route. The quote includes Tensorust's 0.85%
    integrator fee, already deducted from the quoted output and itemised under
    ``fee``. The component never signs or sends anything.
    """

    display_name = "qstate Swap Quote"
    description = (
        "Best-price swap quote with an unsigned transaction for your own wallet, on EVM chains, Solana or "
        "cross-chain. Free to call; includes a 0.85% integrator fee, itemised in the quote."
    )
    documentation = DOCUMENTATION_URL
    icon = "Qstate"
    name = "QstateSwapQuote"

    inputs = [
        DropdownInput(
            name="chain",
            display_name="Chain",
            info="The chain the taker sells on.",
            options=QUOTE_CHAINS,
            value="base",
            tool_mode=True,
        ),
        MessageTextInput(
            name="sell_token",
            display_name="Sell Token",
            info="The token to sell, as an address (EVM 0x..., Solana mint) or native.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="buy_token",
            display_name="Buy Token",
            info="The token to receive, as an address or native (on the destination chain, if set).",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="sell_amount",
            display_name="Sell Amount",
            info="A whole number of the sell token's base units, such as 1000000 for 1 USDC.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="taker",
            display_name="Taker Wallet",
            info="The wallet that signs and pays. The transaction is built for it.",
            required=True,
            tool_mode=True,
        ),
        DropdownInput(
            name="dest_chain",
            display_name="Destination Chain",
            info="Only for a cross-chain swap. Leave empty to swap on the same chain.",
            options=["", *QUOTE_CHAINS],
            value="",
            advanced=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="recipient",
            display_name="Recipient",
            info="The wallet that receives the bought token, if not the taker. "
            "Required when the destination chain uses another address format.",
            advanced=True,
            tool_mode=True,
        ),
        IntInput(
            name="slippage_bps",
            display_name="Slippage (bps)",
            info=f"Allowed slippage in basis points, from {MIN_SLIPPAGE_BPS} to {MAX_SLIPPAGE_BPS}. 50 is 0.5%.",
            value=50,
            advanced=True,
        ),
        DropdownInput(
            name="swap_source",
            display_name="Source",
            info="best compares every source that serves the route and returns the best net output.",
            options=SWAP_SOURCES,
            value="best",
            advanced=True,
        ),
        BoolInput(
            name="price_only",
            display_name="Price Only",
            info="Return the price without a transaction. Nothing is recorded.",
            value=False,
            advanced=True,
        ),
        MessageTextInput(
            name="partner",
            display_name="Partner ID",
            info="Optional revenue-share partner id registered with qstate. "
            "The partner receives up to half of the fee; the user pays 0.85% once.",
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
        Output(display_name="Quote", name="quote", method="get_quote"),
    ]

    def _payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chain": _chain(self.chain, "chain"),
            "sell_token": _token(self.sell_token, "sell token"),
            "buy_token": _token(self.buy_token, "buy token"),
        }
        amount = str(self.sell_amount or "").strip()
        if not _INTEGER.match(amount) or int(amount) == 0:
            msg = f"Enter the sell amount as a whole number of base units, such as 1000000 for 1 USDC; got {amount!r}."
            raise QstateAPIError(msg)
        payload["sell_amount"] = amount
        payload["taker"] = _wallet(self.taker, "taker wallet")
        if str(self.dest_chain or "").strip():
            payload["dest_chain"] = _chain(self.dest_chain, "destination chain")
        if str(self.recipient or "").strip():
            payload["recipient"] = _wallet(self.recipient, "recipient")
        if self.slippage_bps not in (None, ""):
            payload["slippage_bps"] = min(max(int(self.slippage_bps), MIN_SLIPPAGE_BPS), MAX_SLIPPAGE_BPS)
        source = str(self.swap_source or "best").strip().lower()
        if source not in SWAP_SOURCES:
            msg = f"Choose the source from: {', '.join(SWAP_SOURCES)}; got {source!r}."
            raise QstateAPIError(msg)
        if source != "best":
            payload["source"] = source
        partner = str(self.partner or "").strip().lower()
        if partner:
            if not _PARTNER.match(partner):
                msg = f"The partner id is lowercase letters, digits, - and _; got {partner!r}."
                raise QstateAPIError(msg)
            payload["partner"] = partner
        return payload

    def get_quote(self) -> Data:
        """Return the quote as one ``Data``, with a one-line summary as ``text``."""
        try:
            payload = self._payload()
            body = qstate_post(
                "/api/swap/quote",
                payload,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                params={"dry": "1"} if self.price_only else None,
            )
        except QstateAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return Data(data={"error": str(exc), "text": str(exc)})

        quote = Data(data={**body, "text": summarize_quote(body)})
        self.status = quote
        return quote
