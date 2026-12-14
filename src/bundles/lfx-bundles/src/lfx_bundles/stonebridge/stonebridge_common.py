"""Shared HTTP plumbing for the Stonebridge YouTube components.

Each component runs one of Stonebridge's YouTube Actors on Apify with the user's
Apify API token and returns the run's dataset items. Every request goes to the
fixed host ``https://api.apify.com`` with the token in the ``Authorization``
header, never in the URL. Langflow does not contact YouTube itself; the Actor
reads YouTube on Apify's side.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

API_BASE_URL = "https://api.apify.com/v2"
DOCUMENTATION_URL = "https://apify.com/stonebridgeapi"
USER_AGENT = "langflow-stonebridge-youtube"

TRANSCRIPT_ACTOR = "stonebridgeapi~youtube-transcript-api"
SEARCH_ACTOR = "stonebridgeapi~youtube-search-scraper"
COMMENTS_ACTOR = "stonebridgeapi~youtube-comments-scraper"
VIDEO_DETAILS_ACTOR = "stonebridgeapi~youtube-video-details-scraper"
CHANNEL_ACTOR = "stonebridgeapi~youtube-channel-scraper"

# Apify waits at most 300 seconds for a synchronous run. The run itself is stopped
# after RUN_TIMEOUT_SECONDS, so it cannot keep running, and billing, after the wait ends.
RUN_TIMEOUT_SECONDS = 290
HTTP_TIMEOUT = httpx.Timeout(RUN_TIMEOUT_SECONDS + 30.0, connect=15.0)
# Most links, IDs or handles accepted in one run.
MAX_INPUTS = 50

APIFY_CREDENTIAL_INFO = (
    "Your Apify API token, from Apify Console > Settings > API & Integrations. "
    "Apify's free plan includes $5 of usage every month."
)

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: "Apify rejected the API token (401)",
    402: "Apify refused the run for a billing reason (402)",
    403: "Apify refused the request (403)",
    408: "The run took longer than the time limit (408); ask for fewer videos or results",
    429: "Apify rate limit exceeded (429)",
}


class StonebridgeAPIError(Exception):
    """An Apify request failed; the message is safe to show in the component output."""


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def split_inputs(value: Any) -> list[str]:
    """Split links, IDs or handles separated by commas or new lines; drop blanks and repeats."""
    parts = [str(item) for item in value] if isinstance(value, (list, tuple)) else re.split(r"[\n,]+", str(value or ""))
    items: list[str] = []
    for part in parts:
        item = part.strip()
        if item and item not in items:
            items.append(item)
    return items


def require_inputs(value: Any, what: str) -> list[str]:
    """Return the split inputs, or raise when there are none or more than ``MAX_INPUTS``."""
    items = split_inputs(value)
    if not items:
        msg = f"Enter at least one {what}."
        raise StonebridgeAPIError(msg)
    if len(items) > MAX_INPUTS:
        msg = f"Enter at most {MAX_INPUTS} links or IDs per run; got {len(items)}."
        raise StonebridgeAPIError(msg)
    return items


def clamp_int(value: Any, default: int, low: int, high: int) -> int:
    """Return ``value`` as an int within ``[low, high]``, or ``default`` when it is not a number."""
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(low, min(number, high))


def choice(value: Any, options: list[str], default: str) -> str:
    """Return ``value`` when it is one of ``options``, else ``default``."""
    text = str(value or "").strip()
    return text if text in options else default


def _redact(text: str, token: str) -> str:
    """Replace the API token in text with ***."""
    return text.replace(token, "***") if token else text


def _error_message(response: httpx.Response, token: str) -> str:
    """Build a short, token-free error message from a failed API response."""
    detail = ""
    try:
        body = response.json()
    except ValueError:
        detail = response.text.strip()
    else:
        error = body.get("error") if isinstance(body, dict) else None
        if isinstance(error, dict):
            detail = str(error.get("message") or error.get("type") or "")
    # Redact before truncating, so a token cut at the limit cannot leak in part.
    detail = _redact(detail, token)[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"Apify API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


async def run_actor(actor: str, actor_input: dict[str, Any], *, api_token: Any) -> list[dict[str, Any]]:
    """Run an Actor on Apify, wait for it to finish, and return its dataset items.

    Uses ``run-sync-get-dataset-items`` with a run timeout of ``RUN_TIMEOUT_SECONDS``,
    so Apify stops the run before its 300-second synchronous wait ends.

    Raises:
        StonebridgeAPIError: On a missing token, a transport error, a non-2xx status,
            or a body that is not a JSON list.
    """
    token = secret_value(api_token)
    if not token:
        msg = "Enter an Apify API token. Sign up for free at https://console.apify.com/sign-up to get one."
        raise StonebridgeAPIError(msg)
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
            response = await client.post(
                f"{API_BASE_URL}/acts/{actor}/run-sync-get-dataset-items",
                params={"timeout": RUN_TIMEOUT_SECONDS},
                json=actor_input,
                headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT},
            )
    except httpx.TimeoutException as exc:
        msg = f"The Apify run did not answer within {RUN_TIMEOUT_SECONDS + 30} seconds."
        raise StonebridgeAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the Apify API: {type(exc).__name__}: {_redact(str(exc), token)}"
        raise StonebridgeAPIError(msg) from exc
    if not response.is_success:
        raise StonebridgeAPIError(_error_message(response, token))
    try:
        items = response.json()
    except ValueError as exc:
        msg = "The Apify API returned a response that is not JSON."
        raise StonebridgeAPIError(msg) from exc
    if not isinstance(items, list):
        msg = "The Apify API returned an unexpected response shape."
        raise StonebridgeAPIError(msg)
    return [item for item in items if isinstance(item, dict)]
