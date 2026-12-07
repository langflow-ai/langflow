"""Shared HTTP plumbing for the qstate components.

qstate is a swap quote and post-quantum notary API for AI agents, run by Tensorust.
These components call only its free endpoints on the fixed host
``https://qstate.tensorust.com``: swap quotes, swap receipts and receipt
verification. None of them needs an API key, holds a wallet, or signs or sends
anything. A swap quote returns an unsigned transaction for the user's own wallet,
and nothing moves until that wallet signs and sends it.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from decimal import Context, Decimal, localcontext
from typing import Any

import httpx

API_BASE_URL = "https://qstate.tensorust.com"
DOCUMENTATION_URL = "https://qstate.tensorust.com/"
USER_AGENT = "langflow-qstate"
DEFAULT_TIMEOUT_SECONDS = 60.0

# Chains a quote can sell on. Bitcoin is sold through a THORChain deposit address.
QUOTE_CHAINS = [
    "ethereum",
    "base",
    "arbitrum",
    "optimism",
    "polygon",
    "bsc",
    "avalanche",
    "linea",
    "solana",
    "bitcoin",
]
# Chains a swap receipt can be read from (EVM transactions and CoW orders, Solana signatures).
RECEIPT_CHAINS = QUOTE_CHAINS[:-1]
SWAP_SOURCES = ["best", "0x", "kyberswap", "velora", "cow", "jupiter", "relay", "lifi", "debridge", "thorchain"]

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
# A receipt with its two signatures is about 75 KB of JSON.
MAX_JSON_INPUT_CHARS = 400_000
_MAX_DECIMALS = 255
_AMOUNT_PRECISION = 400
# ECMAScript Number::toString switches to exponent form outside 1e-7 < |x| < 1e21.
_JS_MAX_PLAIN_EXPONENT = 21
_JS_MIN_PLAIN_EXPONENT = -6
_JS_MAX_SAFE_INTEGER = 2**53
# A surrogate left in a decoded str has no pair; JSON.stringify writes it as an escape.
_LONE_SURROGATE = re.compile(r"[\ud800-\udfff]")
_STATUS_LABELS = {
    429: "qstate rate limit exceeded (429); try again shortly",
    451: "qstate refused the request because an address in it is on the OFAC SDN list (451)",
}


class QstateAPIError(Exception):
    """A qstate request failed; the message is safe to show in the component output."""


def _error_message(response: httpx.Response) -> str:
    detail = ""
    try:
        body = response.json()
    except ValueError:
        detail = response.text.strip()
    else:
        if isinstance(body, dict):
            detail = str(body.get("error") or body.get("message") or "")
    detail = detail[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"qstate API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


def qstate_post(
    path: str,
    payload: dict[str, Any],
    *,
    timeout: float,
    params: dict[str, str] | None = None,
    result_on_error_key: str | None = None,
) -> dict[str, Any]:
    """POST ``payload`` to a qstate endpoint and return the JSON body.

    Args:
        path: Endpoint path on the fixed qstate host.
        payload: The JSON body.
        timeout: Seconds to wait for an answer.
        params: Optional query parameters.
        result_on_error_key: When an error status carries a JSON object with this key,
            return the object as a result instead of raising (``valid`` for verification).

    Raises:
        QstateAPIError: On a transport error, a non-2xx status, or a body that is not a JSON object.
    """
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request("POST", f"{API_BASE_URL}{path}", params=params, json=payload, headers=headers)
    except httpx.TimeoutException as exc:
        msg = f"qstate request timed out after {timeout:g} seconds."
        raise QstateAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the qstate API: {type(exc).__name__}: {exc}"
        raise QstateAPIError(msg) from exc
    try:
        body = response.json()
    except ValueError:
        body = None
    if not response.is_success:
        if result_on_error_key and isinstance(body, dict) and result_on_error_key in body:
            return body
        raise QstateAPIError(_error_message(response))
    if body is None:
        msg = "qstate API returned a response that is not JSON."
        raise QstateAPIError(msg)
    if not isinstance(body, dict):
        msg = "qstate API returned an unexpected response shape."
        raise QstateAPIError(msg)
    return body


def parse_json_object(value: Any, label: str) -> dict[str, Any]:
    """Parse a JSON object from text (or accept a dict), or raise a readable error."""
    if isinstance(value, dict):
        return value
    text = str(value or "").strip()
    if not text:
        msg = f"Enter the {label} as JSON."
        raise QstateAPIError(msg)
    if len(text) > MAX_JSON_INPUT_CHARS:
        msg = f"The {label} is too large ({len(text)} characters; the limit is {MAX_JSON_INPUT_CHARS})."
        raise QstateAPIError(msg)
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        msg = f"The {label} is not valid JSON: {exc}"
        raise QstateAPIError(msg) from exc
    if not isinstance(parsed, dict):
        msg = f"The {label} must be a JSON object."
        raise QstateAPIError(msg)
    return parsed


def format_amount(side: Any) -> str:
    """Render ``{"amount", "decimals", "symbol"}`` in whole units, such as ``0.01 ETH``.

    Without ``decimals`` the amount is left in base units and labelled as such.
    """
    if not isinstance(side, dict):
        return "?"
    amount = str(side.get("amount") or "?")
    symbol = str(side.get("symbol") or side.get("token") or "")
    decimals = side.get("decimals")
    if isinstance(decimals, int) and 0 <= decimals <= _MAX_DECIMALS and amount.isascii() and amount.isdigit():
        # Token amounts run to 78 digits; the default 28-digit context would round them.
        with localcontext(Context(prec=_AMOUNT_PRECISION)):
            whole = format(Decimal(amount).scaleb(-decimals).normalize(), "f")
        return f"{whole} {symbol}".strip()
    return f"{amount} base units of {symbol}" if symbol else f"{amount} base units"


def js_number(value: float) -> str:
    """Format a number the way JavaScript's ``JSON.stringify`` does (ECMAScript Number::toString)."""
    if not math.isfinite(value):
        return "null"
    if value == 0:
        return "0"
    if value < 0:
        return "-" + js_number(-value)
    # repr gives the shortest digits that round-trip, which is what ECMAScript uses too.
    digits_tuple, exponent = Decimal(repr(value)).normalize().as_tuple()[1:]
    digits = "".join(map(str, digits_tuple))
    k = len(digits)
    n = k + int(exponent)  # value = 0.digits * 10**n
    if k <= n <= _JS_MAX_PLAIN_EXPONENT:
        return digits + "0" * (n - k)
    if 0 < n <= _JS_MAX_PLAIN_EXPONENT:
        return digits[:n] + "." + digits[n:]
    if _JS_MIN_PLAIN_EXPONENT < n <= 0:
        return "0." + "0" * -n + digits
    sign = "+" if n - 1 > 0 else "-"
    mantissa = digits if k == 1 else digits[0] + "." + digits[1:]
    return f"{mantissa}e{sign}{abs(n - 1)}"


def js_string(value: str) -> str:
    """Quote a string the way JavaScript's ``JSON.stringify`` does: raw non-ASCII, lone surrogates escaped."""
    return _LONE_SURROGATE.sub(lambda match: f"\\u{ord(match.group()):04x}", json.dumps(value, ensure_ascii=False))


def canonical_json(value: Any) -> str:
    """Serialize like the qstate service's ``canonicalJson``: sorted keys, no whitespace, raw non-ASCII."""
    if isinstance(value, dict):
        # JavaScript sorts keys by UTF-16 code unit, which differs from code point order past U+FFFF.
        pairs = sorted(
            ((str(key), item) for key, item in value.items()),
            key=lambda pair: pair[0].encode("utf-16-be", "surrogatepass"),
        )
        items = (f"{js_string(key)}:{canonical_json(item)}" for key, item in pairs)
        return "{" + ",".join(items) + "}"
    if isinstance(value, list):
        return "[" + ",".join(canonical_json(item) for item in value) + "]"
    if isinstance(value, str):
        return js_string(value)
    if isinstance(value, bool) or value is None:
        return json.dumps(value)
    if isinstance(value, int):
        # JSON numbers are doubles in JavaScript: integers past 2**53 lose digits and past 1e21 use exponent form.
        return str(value) if abs(value) <= _JS_MAX_SAFE_INTEGER else js_number(float(value))
    if isinstance(value, float):
        return js_number(value)
    return json.dumps(value, ensure_ascii=False)


def record_sha256(record: dict[str, Any]) -> str:
    """The SHA-256 a qstate swap receipt signs: the hex digest of the record's canonical JSON."""
    return hashlib.sha256(canonical_json(record).encode("utf-8")).hexdigest()
