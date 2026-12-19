"""Public data requests for the Tensorust bundle."""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import urlencode

import httpx
from lfx.schema.data import Data

ORIGIN = "https://tools.tensorust.com"
MAX_TERM_LENGTH = 100
Product = Literal["linkedin-jobs", "instagram-posts"]


def public_term(value: str, label: str) -> str:
    term = value.strip() if isinstance(value, str) else ""
    if not term or len(term) > MAX_TERM_LENGTH or not term.isprintable():
        msg = f"Enter 1 to {MAX_TERM_LENGTH} printable characters for {label}."
        raise ValueError(msg)
    return term


def browser_url(product: Product, **fields: str) -> str:
    return f"{ORIGIN}/{product}?channel=langflow#{urlencode(fields)}"


async def lookup(product: Product, payload: dict[str, Any]) -> dict[str, Any]:
    """A failed poll must not masquerade as an empty result in a scheduled flow."""
    url = f"{ORIGIN}/api/{product}?channel=langflow"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(25.0, connect=5.0), follow_redirects=False) as client:
            response = await client.post(url, json=payload)
    except httpx.RequestError:
        msg = "Tensorust public lookup failed. Coverage is unknown."
        raise ValueError(msg) from None
    if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
        msg = "Tensorust public lookup limit reached. Increase the interval between runs."
        raise ValueError(msg)
    if not response.is_success:
        msg = f"Tensorust public lookup returned HTTP {response.status_code}."
        raise ValueError(msg)
    try:
        result = response.json()
    except ValueError:
        result = None
    if not isinstance(result, dict):
        msg = "Tensorust returned an invalid response."
        raise TypeError(msg)
    return result


def schedule_metadata(event: Data | None) -> dict[str, str]:
    """Attach only the run ID and scheduled time locally; never send the event to the provider."""
    if not isinstance(event, Data) or event.data.get("kind") != "schedule":
        return {}
    payload = event.data.get("payload")
    scheduled_at = payload.get("scheduled_at") if isinstance(payload, dict) else None
    fields = {"event_id": event.data.get("event_id"), "scheduled_at": scheduled_at}
    return {key: value for key, value in fields.items() if isinstance(value, str)}
