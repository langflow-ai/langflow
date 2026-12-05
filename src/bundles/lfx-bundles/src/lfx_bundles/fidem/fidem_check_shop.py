"""Check which company runs an online shop with Fidem, before an agent pays it.

Fidem is a free lookup API at the fixed host ``https://fidemcheck.com``. For a
shop domain it answers which company runs it and whether that company is in an
official register (EU VIES, UK Companies House), plus domain age, TLS
certificate, stated return window, open phishing lists and whether robots.txt
lets AI agents in. Each fact carries its source and date.

No API key is needed (50 lookups a day per IP address). An optional key is sent
as ``Authorization: Bearer <key>``. Only the shop's domain is sent, never the
rest of the URL.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

import httpx
from lfx.custom.custom_component.component import Component
from lfx.io import FloatInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data

API_URL = "https://fidemcheck.com/api/v1/shop"
DOCUMENTATION_URL = "https://fidemcheck.com/for-agents.html"
USER_AGENT = "lfx-bundles-fidem"
DEFAULT_TIMEOUT_SECONDS = 20.0
DEFAULT_MAX_WAIT_SECONDS = 45.0
# A first lookup of an unseen domain answers lookup_status "in_progress" (or "busy")
# with retry_after_seconds. Each wait is capped, and the whole wait by max_wait.
MAX_RETRY_AFTER_SECONDS = 60.0
DEFAULT_RETRY_AFTER_SECONDS = 15.0
PARTIAL_STATUSES = ("in_progress", "busy")

API_KEY_INFO = (
    "Optional. Leave empty for the free lookup (50 a day per IP address). "
    "A Fidem API key raises that limit."  # pragma: allowlist secret
)

_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_PRIVATE_TLDS = ("local", "internal", "localhost", "lan", "home", "corp", "test", "invalid", "example")
_MAX_DOMAIN_INPUT = 2048
_MAX_DOMAIN_LENGTH = 253
# Upper bound on the API text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300


class FidemAPIError(Exception):
    """A Fidem lookup failed; the message is safe to show and never contains the API key."""


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def clean_domain(value: Any) -> str:
    """Return the lower-case host of a bare domain or URL.

    Anything that is not a public domain name is refused: IP addresses,
    localhost and private suffixes, credentials and ports are never sent.
    """
    text = str(value or "").strip().lower()
    if not text:
        msg = "Give the shop's domain, for example tienda-demo.fidemcheck.com."
        raise FidemAPIError(msg)
    if len(text) > _MAX_DOMAIN_INPUT:
        msg = "The domain is too long."
        raise FidemAPIError(msg)
    text = re.sub(r"^[a-z][a-z0-9+.-]*://", "", text)
    text = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if "@" in text:
        msg = "Give the shop's domain without a user name or password."
        raise FidemAPIError(msg)
    text = text.split(":", 1)[0].rstrip(".")
    text = text.removeprefix("www.")
    labels = text.split(".")
    if len(text) > _MAX_DOMAIN_LENGTH or len(labels) < 2 or not all(_LABEL.match(label) for label in labels):  # noqa: PLR2004
        msg = f"{text!r} is not a shop domain. Give one such as tienda-demo.fidemcheck.com."
        raise FidemAPIError(msg)
    if labels[-1].isdigit():
        msg = "Give the shop's domain name, not an IP address."
        raise FidemAPIError(msg)
    if labels[-1] in _PRIVATE_TLDS:
        msg = "Give a public shop domain."
        raise FidemAPIError(msg)
    return text


def _redact(text: str, api_key: str) -> str:
    return text.replace(api_key, "***") if api_key else text


async def _get(client: httpx.AsyncClient, domain: str, headers: dict[str, str], key: str) -> tuple[int, Any]:
    """GET one lookup and return the status code and the JSON body (``None`` when it is not JSON)."""
    try:
        response = await client.get(API_URL, params={"domain": domain}, headers=headers)
    except httpx.TimeoutException as exc:
        msg = "Fidem took too long to answer. Try again in a moment."
        raise FidemAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach fidemcheck.com: {type(exc).__name__}: {_redact(str(exc), key)}"
        raise FidemAPIError(msg) from exc
    try:
        return response.status_code, response.json()
    except ValueError:
        return response.status_code, None


async def fidem_lookup(
    domain: str,
    *,
    api_key: Any = None,
    max_wait: float = DEFAULT_MAX_WAIT_SECONDS,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Look up a shop domain at Fidem and return the JSON answer.

    A domain Fidem has never seen can first answer ``lookup_status`` "in_progress"
    or "busy" with ``retry_after_seconds``. The lookup waits that long (at most
    60 seconds each time) and asks again, until the answer is complete or the next
    wait plus one request ``timeout`` would pass ``max_wait``, so the agent does not
    act on a partial answer without knowing it.

    Raises:
        FidemAPIError: On a transport error, a rejected key, a rate limit, an error
            answer, or a body that is not a JSON object.
    """
    key = secret_value(api_key)
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    deadline = time.monotonic() + max(0.0, float(max_wait))
    # Redirects are never followed, so the key cannot be forwarded to another host.
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        while True:
            status, body = await _get(client, domain, headers, key)
            if status == httpx.codes.UNAUTHORIZED:
                msg = "Fidem did not accept the API key. Check it, or remove it to use the free lookup."
                raise FidemAPIError(msg)
            if status == httpx.codes.TOO_MANY_REQUESTS:
                if isinstance(body, dict) and body.get("error") == "monthly_quota_exceeded":
                    msg = "This Fidem API key has used its lookups for the month."
                    raise FidemAPIError(msg)
                msg = "Too many Fidem lookups from this connection today. Add a Fidem API key or try tomorrow."
                raise FidemAPIError(msg)
            if not isinstance(body, dict):
                msg = f"Fidem answered with status {status} and no readable data. Try again in a moment."
                raise FidemAPIError(msg)
            if body.get("error") or not httpx.codes.is_success(status):
                detail = body.get("detail") or body.get("error") or f"status {status}"
                detail = _redact(str(detail), key)[:_ERROR_DETAIL_LIMIT]
                msg = f"Fidem could not check {domain}: {detail}"
                raise FidemAPIError(msg)
            if body.get("lookup_status") not in PARTIAL_STATUSES:
                return body
            try:
                wait = float(body.get("retry_after_seconds") or DEFAULT_RETRY_AFTER_SECONDS)
            except (TypeError, ValueError):
                wait = DEFAULT_RETRY_AFTER_SECONDS
            wait = min(max(wait, 0.0), MAX_RETRY_AFTER_SECONDS)
            # The next request can last up to the client timeout, so it counts against max_wait too.
            if time.monotonic() + wait + timeout > deadline:
                return body
            await asyncio.sleep(wait)


def summary(answer: dict[str, Any]) -> str:
    """One plain line for the model, placed before the full JSON."""
    domain = answer.get("domain", "")
    decision = answer.get("decision", "no_data")
    if decision == "verified" and answer.get("identity_verified") is True:
        line = (
            f"{domain}: identity verified and signed by Fidem. "
            "This clears the identity check only: check the payee and the amount before paying."
        )
    elif decision == "fictitious_demo":
        line = f"{domain}: Fidem's fictitious demo shop. Never pay it."
    elif decision in ("revoked", "expired", "invalid_file"):
        line = f"{domain}: there was a verification and it no longer holds ({decision})."
    else:
        line = (
            f"{domain}: identity not verified ({decision}). "
            "This is not a sign of fraud: most shops have not done it. Tell the user and let them decide."
        )
    lists = answer.get("phishing_lists")
    if isinstance(lists, dict) and lists.get("code") == "listed":
        line += " The domain is on an open list of active phishing sites: do not pay."
    if answer.get("lookup_status") in PARTIAL_STATUSES:
        line += " The lookup had not finished: some facts may be missing."
    return line


class FidemCheckShopComponent(Component):
    """Check an online shop by its domain with Fidem.

    Only the shop's domain is sent to ``fidemcheck.com``. The component never
    opens a connection to the shop itself.
    """

    display_name = "Fidem Check Shop"
    description = (
        "Check an online shop by its domain before paying it or sending it personal data: which company runs it, "
        "whether that company is in an official register, domain age, certificate, return window and phishing lists, "
        "each fact with its source and date. Branch on `decision`: only `verified` with `identity_verified` true "
        "means Fidem signed the shop's identity. That clears the identity check only: it does not confirm who "
        "receives the money or approve the payment. Any other decision means not verified, which is not a sign of fraud. "
        "Never pay `fictitious_demo` or a domain whose `phishing_lists.code` is `listed`. "
        "Fidem gives no score and no buying advice. Works without an API key."
    )
    documentation = DOCUMENTATION_URL
    icon = "Fidem"
    name = "FidemCheckShop"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="Fidem API Key",
            info=API_KEY_INFO,
            required=False,
        ),
        MessageTextInput(
            name="domain",
            display_name="Shop Domain",
            info=(
                "The shop's domain or any URL on it, such as tienda-demo.fidemcheck.com "
                "or https://tienda-demo.fidemcheck.com/product/1. Only the domain is sent."
            ),
            required=True,
            tool_mode=True,
        ),
        FloatInput(
            name="max_wait",
            display_name="Max Wait (seconds)",
            info=(
                "A domain Fidem has never seen can take a few seconds to check. "
                "How long to keep asking before returning a partial answer, marked as such."
            ),
            value=DEFAULT_MAX_WAIT_SECONDS,
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for each answer from Fidem.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Shop Check", name="shop_check", method="check_shop"),
    ]

    async def check_shop(self) -> Data:
        """Return Fidem's answer as one ``Data``: a summary line plus the full JSON as ``text``."""
        try:
            domain = clean_domain(self.domain)
            max_wait = DEFAULT_MAX_WAIT_SECONDS if self.max_wait is None else float(self.max_wait)
            answer = await fidem_lookup(
                domain,
                api_key=self.api_key,
                max_wait=max_wait,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
            )
        except FidemAPIError as exc:
            # The message can echo what the user typed, so only a fixed line goes to the log.
            await logger.aerror("Fidem shop check failed; the error is in the component output.")
            self.status = str(exc)
            return Data(text=str(exc), data={"error": str(exc)})

        result = Data(text=summary(answer) + "\n" + json.dumps(answer, ensure_ascii=False), data=answer)
        self.status = result
        return result
