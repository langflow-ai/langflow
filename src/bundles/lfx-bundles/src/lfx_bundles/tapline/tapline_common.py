"""Shared HTTP plumbing for the Tapline components.

Tapline is a structured public web data API. Every component calls the fixed host
``https://api.tapline.sh`` with the API key in the ``X-API-Key`` header and a
``User-Agent`` that names this integration. Failures are answered as
``{"code", "message", "request_id"}``.
"""

from __future__ import annotations

from typing import Any

import httpx

API_BASE_URL = "https://api.tapline.sh"
DOCUMENTATION_URL = "https://tapline.sh/docs"
USER_AGENT = "langflow-tapline-bundle"
DEFAULT_TIMEOUT_SECONDS = 60.0

API_KEY_INFO = "Your Tapline API key. Sign up at https://tapline.sh/sign-up to get one."  # pragma: allowlist secret

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: "Tapline rejected the API key (401)",
    402: "Tapline account is out of credits (402)",
    404: "Tapline found nothing at that address (404)",
    429: "Tapline rate limit exceeded (429)",
}


class TaplineAPIError(Exception):
    """A Tapline request failed; the message is safe to show in the component output."""


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def _redact(text: str, api_key: str) -> str:
    """Replace the API key in text with ***."""
    return text.replace(api_key, "***") if api_key else text


def _error_message(response: httpx.Response, api_key: str) -> str:
    """Build a short, key-free error message from a failed API response."""
    detail = ""
    try:
        body = response.json()
    except ValueError:
        detail = response.text.strip()
    else:
        if isinstance(body, dict):
            detail = str(body.get("message") or body.get("code") or body.get("detail") or "")
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = _redact(detail, api_key)[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"Tapline API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


async def tapline_request(
    path: str,
    *,
    api_key: Any,
    timeout: float,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """GET a Tapline endpoint and return its JSON object.

    Empty parameters are left out of the query string.

    Raises:
        TaplineAPIError: On a missing key, a transport error, a non-2xx status, or a body
            that is not a JSON object.
    """
    key = secret_value(api_key)
    if not key:
        msg = "Enter a Tapline API key. Sign up at https://tapline.sh/sign-up to get one."
        raise TaplineAPIError(msg)
    query = {name: value for name, value in (params or {}).items() if value not in (None, "")}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(
                f"{API_BASE_URL}{path}",
                params=query,
                headers={"X-API-Key": key, "User-Agent": USER_AGENT, "accept": "application/json"},
            )
    except httpx.TimeoutException as exc:
        msg = f"Tapline request timed out after {timeout:g} seconds."
        raise TaplineAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the Tapline API: {type(exc).__name__}: {_redact(str(exc), key)}"
        raise TaplineAPIError(msg) from exc
    if not response.is_success:
        raise TaplineAPIError(_error_message(response, key))
    try:
        body = response.json()
    except ValueError as exc:
        msg = "Tapline API returned a response that is not JSON."
        raise TaplineAPIError(msg) from exc
    if not isinstance(body, dict):
        msg = "Tapline API returned an unexpected response shape."
        raise TaplineAPIError(msg)
    return body


def page_info(body: dict[str, Any]) -> dict[str, Any]:
    """Return the ``cursor`` for the next page and whether ``has_more`` pages exist."""
    pagination = body.get("pagination")
    cursor = (pagination.get("next_cursor") if isinstance(pagination, dict) else None) or None
    return {"cursor": cursor, "has_more": cursor is not None}
