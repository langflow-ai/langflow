"""Shared HTTP plumbing for the Groundsocial components.

Groundsocial is a social and web data API. Every component calls the fixed host
``https://api.groundsocial.dev`` with the API key as a Bearer token. Successful
answers are the endpoint's JSON body; failures are
``{"error": {"code", "message", "hint", "retryable", ...}}``. Not-found targets and
upstream failures are not charged.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

API_BASE_URL = "https://api.groundsocial.dev"
DOCUMENTATION_URL = "https://groundsocial.dev/docs"
DEFAULT_TIMEOUT_SECONDS = 60.0

API_KEY_INFO = (
    "Your Groundsocial API key. Sign in at https://groundsocial.dev/app to create one; "  # pragma: allowlist secret
    "new accounts get 100 free credits."
)

# An API path on the fixed host: /v1/ followed by path segments, no traversal, no query string.
_PATH = re.compile(r"^/v1/[A-Za-z0-9_\-.~@:%]+(?:/[A-Za-z0-9_\-.~@:%]+)*$")
# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: "Groundsocial rejected the API key (401)",
    402: "Groundsocial account is out of credits or hit a spend cap (402)",
    404: "Groundsocial found nothing for this target (404, not charged)",
    429: "Groundsocial rate limit exceeded (429)",
}


class GroundsocialAPIError(Exception):
    """A Groundsocial request failed; the message is safe to show in the component output."""


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def bare_handle(value: Any) -> str:
    """Return the handle without surrounding whitespace or a leading ``@``, or raise when it is empty."""
    handle = str(value or "").strip().removeprefix("@").strip()
    if not handle:
        msg = "Enter a handle, a username or a profile URL, such as nasa."
        raise GroundsocialAPIError(msg)
    return handle


def api_path(value: Any) -> str:
    """Validate an endpoint path such as ``/v1/reddit/posts/1y1u285`` and return it."""
    path = str(value or "").strip()
    if path and not path.startswith("/"):
        path = f"/{path}"
    encoded_traversal = "%2e" in path.lower() or "%2f" in path.lower() or "%5c" in path.lower()
    if not _PATH.match(path) or encoded_traversal or any(part in {".", ".."} for part in path.split("/")):
        msg = "Enter an endpoint path that starts with /v1/, such as /v1/reddit/subreddits/python/posts."
        raise GroundsocialAPIError(msg)
    return path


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
        error = body.get("error") if isinstance(body, dict) else None
        if isinstance(error, dict):
            detail = str(error.get("message") or error.get("code") or "")
            hint = str(error.get("hint") or "")
            if hint:
                detail = f"{detail} {hint}".strip()
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = _redact(detail, api_key)[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"Groundsocial API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


async def groundsocial_request(
    path: str,
    *,
    api_key: Any,
    timeout: float,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """GET a Groundsocial endpoint and return its JSON object.

    Empty parameters are left out of the query string.

    Raises:
        GroundsocialAPIError: On a missing key, an invalid path, a transport error, a
            non-2xx status, or an answer that is not a JSON object.
    """
    key = secret_value(api_key)
    if not key:
        msg = "Enter a Groundsocial API key. Sign in at https://groundsocial.dev/app to create one."
        raise GroundsocialAPIError(msg)
    path = api_path(path)
    query = {name: value for name, value in (params or {}).items() if value not in (None, "")}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(
                f"{API_BASE_URL}{path}",
                params=query,
                headers={"Authorization": f"Bearer {key}", "accept": "application/json"},
            )
    except httpx.TimeoutException as exc:
        msg = f"Groundsocial request timed out after {timeout:g} seconds."
        raise GroundsocialAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the Groundsocial API: {type(exc).__name__}: {_redact(str(exc), key)}"
        raise GroundsocialAPIError(msg) from exc
    if not response.is_success:
        raise GroundsocialAPIError(_error_message(response, key))
    try:
        body = response.json()
    except ValueError as exc:
        msg = "Groundsocial API returned a response that is not JSON."
        raise GroundsocialAPIError(msg) from exc
    if not isinstance(body, dict):
        msg = "Groundsocial API returned an answer that is not a JSON object."
        raise GroundsocialAPIError(msg)
    return body
