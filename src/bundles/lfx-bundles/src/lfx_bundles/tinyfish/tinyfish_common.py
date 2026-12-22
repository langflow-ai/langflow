"""Shared HTTP plumbing for the TinyFish components.

TinyFish Search (``https://api.search.tinyfish.ai``) and TinyFish Fetch
(``https://api.fetch.tinyfish.ai``) both take the API key as ``X-API-Key``.
Requests are tagged with ``X-TF-Client-Name`` so TinyFish can tell Langflow
traffic apart from other clients.
"""

from __future__ import annotations

from typing import Any

import httpx

SEARCH_URL = "https://api.search.tinyfish.ai"
FETCH_URL = "https://api.fetch.tinyfish.ai"
DOCUMENTATION_URL = "https://docs.tinyfish.ai"
CLIENT_NAME = "langflow"
DEFAULT_TIMEOUT_SECONDS = 60.0

API_KEY_INFO = "Your TinyFish API key. Create one at https://agent.tinyfish.ai/api-keys."

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: "TinyFish rejected the API key (401)",
    403: "TinyFish refused the request (403)",
    429: "TinyFish rate limit exceeded (429)",
}


class TinyFishAPIError(Exception):
    """A TinyFish request failed; the message is safe to show in the component output."""


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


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
            error = body.get("error")
            if isinstance(error, dict):
                detail = str(error.get("message") or error.get("code") or "")
            else:
                detail = str(error or body.get("message") or "")
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = _redact(detail, api_key)[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"TinyFish API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


def tinyfish_request(
    method: str,
    url: str,
    *,
    api_key: Any,
    timeout: float,
    params: dict[str, Any] | None = None,
    json: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send one request to a TinyFish API and return the JSON body.

    Raises:
        TinyFishAPIError: On a missing key, a transport error, a non-2xx status, or a body that is not a JSON object.
    """
    key = secret_value(api_key)
    if not key:
        msg = "Enter a TinyFish API key. Create one at https://agent.tinyfish.ai/api-keys."
        raise TinyFishAPIError(msg)
    # httpx quotes a header value it rejects, so a malformed key must not reach it.
    if not (key.isascii() and key.isprintable()):
        msg = "The TinyFish API key contains invalid characters. Copy it again."
        raise TinyFishAPIError(msg)
    headers = {"X-API-Key": key, "X-TF-Client-Name": CLIENT_NAME}
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request(method, url, params=params, json=json, headers=headers)
    except httpx.TimeoutException as exc:
        msg = f"TinyFish request timed out after {timeout:g} seconds."
        raise TinyFishAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the TinyFish API: {type(exc).__name__}"
        raise TinyFishAPIError(msg) from exc
    if not response.is_success:
        raise TinyFishAPIError(_error_message(response, key))
    try:
        body = response.json()
    except ValueError as exc:
        msg = "TinyFish API returned a response that is not JSON."
        raise TinyFishAPIError(msg) from exc
    if not isinstance(body, dict):
        msg = "TinyFish API returned an unexpected response shape."
        raise TinyFishAPIError(msg)
    return body
