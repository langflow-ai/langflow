"""Shared HTTP plumbing for the NestDaddy components.

NestDaddy is a web search and news search API with its own index. Both components
call the fixed host ``https://nestdaddy.com`` with a ``GET`` request and send the
API key as the ``X-API-Key`` header. The key is never put in the URL.
"""

from __future__ import annotations

from typing import Any

import httpx

API_BASE_URL = "https://nestdaddy.com"
DOCUMENTATION_URL = "https://nestdaddy.com/apis"
USER_AGENT = "langflow-nestdaddy"
DEFAULT_TIMEOUT_SECONDS = 30.0
MAX_RESULTS_LIMIT = 50

API_KEY_INFO = "Your NestDaddy API key, from https://nestdaddy.com/serp-api."

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: "NestDaddy rejected the API key (401)",
    403: "This NestDaddy plan does not include this endpoint (403)",
    429: "NestDaddy rate limit or monthly quota reached (429)",
}


class NestDaddyAPIError(Exception):
    """A NestDaddy request failed; the message is safe to show in the component output."""


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def clamp_results(value: Any, default: int = 5) -> int:
    """Return ``value`` as an int between 1 and ``MAX_RESULTS_LIMIT``."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return min(max(number, 1), MAX_RESULTS_LIMIT)


def _redact(text: str, api_key: str) -> str:
    return text.replace(api_key, "***") if api_key else text


def _error_message(response: httpx.Response, api_key: str) -> str:
    detail = ""
    try:
        body = response.json()
    except ValueError:
        detail = response.text.strip()
    else:
        if isinstance(body, dict):
            error = str(body.get("error") or "")
            message = str(body.get("message") or "")
            detail = f"{error}: {message}" if error and message and error != message else (message or error)
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = _redact(detail, api_key)[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"NestDaddy API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


def nestdaddy_get(path: str, *, api_key: Any, timeout: float, params: dict[str, Any]) -> dict[str, Any]:
    """Call a NestDaddy endpoint and return its JSON body.

    Raises:
        NestDaddyAPIError: On a missing key, a transport error, a non-2xx status, or a body
            that is not a JSON object.
    """
    key = secret_value(api_key)
    if not key:
        msg = "Enter a NestDaddy API key. Get one at https://nestdaddy.com/serp-api."
        raise NestDaddyAPIError(msg)
    headers = {"X-API-Key": key, "Accept": "application/json", "User-Agent": USER_AGENT}
    clean_params = {name: value for name, value in params.items() if value not in (None, "")}
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request("GET", f"{API_BASE_URL}{path}", params=clean_params, headers=headers)
    except httpx.TimeoutException as exc:
        msg = f"NestDaddy request timed out after {timeout:g} seconds."
        raise NestDaddyAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the NestDaddy API: {type(exc).__name__}: {_redact(str(exc), key)}"
        raise NestDaddyAPIError(msg) from exc
    if not response.is_success:
        raise NestDaddyAPIError(_error_message(response, key))
    try:
        body = response.json()
    except ValueError as exc:
        msg = "NestDaddy API returned a response that is not JSON."
        raise NestDaddyAPIError(msg) from exc
    if not isinstance(body, dict):
        msg = "NestDaddy API returned an unexpected response shape."
        raise NestDaddyAPIError(msg)
    results = body.get("results")
    if not isinstance(results, list):
        msg = "NestDaddy API returned a response without a results list."
        raise NestDaddyAPIError(msg)
    return body
