"""Shared HTTP helpers for the Kudosity components.

All components talk to the Kudosity V2 REST API at ``api.transmitmessage.com``
and authenticate with the account's API key in the ``x-api-key`` header
(Kudosity app -> Settings -> API Settings).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import httpx

API_BASE_URL = "https://api.transmitmessage.com"
USER_AGENT = "langflow-kudosity/1.0 (+https://www.langflow.org)"
TIMEOUT_SECONDS = 30
MISSING_KEY_MESSAGE = "Kudosity API key is required. Set the Kudosity API Key input."


def kudosity_headers(api_key: str) -> dict[str, str]:
    """Build request headers; the key goes in ``x-api-key`` with no ``Bearer`` prefix."""
    return {
        "x-api-key": api_key,
        "Accept": "application/json",
        "Content-Type": "application/json",
        # Identify the integration to the API; keeps traffic attributable.
        "User-Agent": USER_AGENT,
    }


def http_error_message(error: httpx.HTTPStatusError) -> str:
    """Describe a non-2xx Kudosity response, keeping the API's own message when there is one.

    An invalid or missing key returns 401: ``GET`` requests carry
    ``{"status": "Invalid api key"}`` and ``POST`` requests an empty body, in which case
    the HTTP reason phrase is used. Other errors carry a ``message`` or ``error`` field.
    """
    response = error.response
    detail = None
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        for key in ("message", "error", "status", "detail"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                detail = value.strip()
                break
            if isinstance(value, dict) and isinstance(value.get("message"), str):
                detail = value["message"]
                break
    reason = detail or response.reason_phrase or "request failed"
    return f"Kudosity API error {response.status_code}: {reason}"


def clean(value: Any) -> str:
    """Return a stripped string for optional text inputs (``None`` -> ``""``)."""
    return value.strip() if isinstance(value, str) else ""
