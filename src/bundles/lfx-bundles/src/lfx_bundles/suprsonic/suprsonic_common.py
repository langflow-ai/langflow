"""Shared HTTP plumbing for the Suprsonic components.

Suprsonic is one API key for the web data and enrichment calls AI agents make: Google results (web, News, Scholar,
Shopping, Maps places and reviews), web scraping, company enrichment and email verification. Every component calls
the fixed host ``https://suprsonic.ai`` with the API key as a Bearer token. Answers come in one envelope
(``success``, ``data``, ``error``); a refused request (bad key, no credits, rate limit) answers its error under
``detail``.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import httpx

API_BASE_URL = "https://suprsonic.ai"
DOCUMENTATION_URL = "https://suprsonic.ai/docs/api"
DEFAULT_TIMEOUT_SECONDS = 60.0

API_KEY_INFO = "Your Suprsonic API key (omk_...). Create one at https://suprsonic.ai/get-api-key."

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: "Suprsonic rejected the API key (401)",
    402: "Suprsonic account has no credits left (402)",
    429: "Suprsonic rate limit exceeded (429)",
}


class SuprsonicAPIError(Exception):
    """A Suprsonic request failed; the message is safe to show in the component output."""


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def require_http_url(value: Any) -> str:
    """Return the stripped URL, or raise when it is not an absolute http(s) URL."""
    url = str(value or "").strip()
    try:
        parsed = urlsplit(url)
        valid = parsed.scheme in {"http", "https"} and bool(parsed.hostname)
    except ValueError:  # e.g. an unmatched bracket in the host
        valid = False
    if not valid:
        msg = f"Enter an absolute http(s) URL, such as https://example.com; got {url!r}."
        raise SuprsonicAPIError(msg)
    return url


def _redact(text: str, api_key: str) -> str:
    """Replace the API key in text with ***."""
    return text.replace(api_key, "***") if api_key else text


def _error_detail(body: Any) -> str:
    """Pull the human-readable message out of the error shapes the API returns."""
    if not isinstance(body, dict):
        return ""
    error = body.get("error") if isinstance(body.get("error"), dict) else body.get("detail")
    if isinstance(error, dict):
        title = str(error.get("title") or "")
        detail = str(error.get("detail") or "")
        return f"{title}: {detail}" if title and detail else title or detail
    return str(error or body.get("message") or "")


def _error_message(response: httpx.Response, api_key: str) -> str:
    """Build a short, key-free error message from a failed API response."""
    try:
        detail = _error_detail(response.json())
    except ValueError:
        detail = response.text.strip()
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = _redact(detail, api_key)[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"Suprsonic API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


def suprsonic_request(path: str, *, api_key: Any, timeout: float, json: dict[str, Any]) -> dict[str, Any]:
    """POST to the Suprsonic API and return the answer's ``data`` object.

    Raises:
        SuprsonicAPIError: On a missing key, a transport error, a non-2xx status, an unsuccessful answer, or a body
            that is not the expected JSON envelope.
    """
    key = secret_value(api_key)
    if not key:
        msg = "Enter a Suprsonic API key. Create one at https://suprsonic.ai/get-api-key."
        raise SuprsonicAPIError(msg)
    headers = {"Authorization": f"Bearer {key}", "User-Agent": "langflow-suprsonic"}
    payload = {name: value for name, value in json.items() if value not in (None, "")}
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request("POST", f"{API_BASE_URL}{path}", json=payload, headers=headers)
    except httpx.TimeoutException as exc:
        msg = f"Suprsonic request timed out after {timeout:g} seconds."
        raise SuprsonicAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the Suprsonic API: {type(exc).__name__}: {_redact(str(exc), key)}"
        raise SuprsonicAPIError(msg) from exc
    if not response.is_success:
        raise SuprsonicAPIError(_error_message(response, key))
    try:
        body = response.json()
    except ValueError as exc:
        msg = "Suprsonic API returned a response that is not JSON."
        raise SuprsonicAPIError(msg) from exc
    if not isinstance(body, dict):
        msg = "Suprsonic API returned an unexpected response shape."
        raise SuprsonicAPIError(msg)
    if body.get("success") is False:
        detail = _redact(_error_detail(body), key)[:_ERROR_DETAIL_LIMIT]
        msg = f"Suprsonic could not complete the request: {detail}" if detail else "Suprsonic request failed."
        raise SuprsonicAPIError(msg)
    data = body.get("data")
    if not isinstance(data, dict):
        msg = "Suprsonic API returned an answer without a data object."
        raise SuprsonicAPIError(msg)
    return data
