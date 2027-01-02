"""Shared HTTP plumbing for the Spicrawl components.

Spicrawl is a web scraping API. Every component calls the fixed host
``https://api.spicrawl.com`` with the API key as a Bearer token.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import httpx

API_BASE_URL = "https://api.spicrawl.com"
DOCUMENTATION_URL = "https://docs.spicrawl.com"
KEYS_URL = "https://app.spicrawl.com/dashboard/keys"
DEFAULT_TIMEOUT_SECONDS = 60.0

API_KEY_INFO = f"Your Spicrawl API key. Create one at {KEYS_URL}."  # pragma: allowlist secret

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 500


class SpicrawlAPIError(Exception):
    """A Spicrawl request failed; the message is safe to show in the component output."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def split_list(value: Any) -> list[str]:
    """Split a comma- or newline-separated input into a list of non-empty strings."""
    if isinstance(value, (list, tuple)):
        items = [str(item) for item in value]
    else:
        items = str(value or "").replace("\n", ",").split(",")
    return [item.strip() for item in items if item.strip()]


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
        raise SpicrawlAPIError(msg)
    return url


def _problem(response: httpx.Response, api_key: str) -> SpicrawlAPIError:
    """Turn a failed response (``application/problem+json``) into a short, key-free error."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        body = {}
    diagnostics = body.get("diagnostics")
    hint = diagnostics.get("hint") if isinstance(diagnostics, dict) else None
    detail = str(body.get("detail") or body.get("title") or response.text.strip())
    if hint:
        detail = f"{detail} Hint: {hint}"
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = detail.replace(api_key, "***")[:_ERROR_DETAIL_LIMIT]
    if response.status_code == httpx.codes.UNAUTHORIZED:
        label = f"Spicrawl rejected the API key (401). Check the key at {KEYS_URL}"
    else:
        label = f"Spicrawl API error ({response.status_code})"
    if body.get("code"):
        label = f"{label} {body['code']}"
    message = f"{label}: {detail}" if detail else label
    return SpicrawlAPIError(message, retryable=body.get("retryable") is True)


def spicrawl_request(
    method: str,
    path: str,
    *,
    api_key: Any,
    timeout: float,
    params: dict[str, Any] | None = None,
    json: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Call the Spicrawl API and return the JSON body.

    Raises:
        SpicrawlAPIError: On a missing key, a transport error, a non-2xx status, or a body that is not a JSON object.
    """
    key = secret_value(api_key)
    if not key:
        msg = f"Enter a Spicrawl API key. Create one at {KEYS_URL}."
        raise SpicrawlAPIError(msg)
    if timeout <= 0:
        msg = "Enter a timeout greater than 0 seconds."
        raise SpicrawlAPIError(msg)
    headers = {"Authorization": f"Bearer {key}"}
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request(method, f"{API_BASE_URL}{path}", params=params, json=json, headers=headers)
    except httpx.TimeoutException as exc:
        msg = f"Spicrawl request timed out after {timeout:g} seconds."
        raise SpicrawlAPIError(msg, retryable=True) from exc
    except httpx.RequestError as exc:
        # The exception text is left out: for a malformed header it quotes the key.
        msg = f"Could not reach the Spicrawl API ({type(exc).__name__})."
        raise SpicrawlAPIError(msg, retryable=True) from exc
    except ValueError as exc:
        # A key with characters a header cannot carry. The exception text could quote the key.
        msg = "Could not send the request: check that the API key was copied correctly."
        raise SpicrawlAPIError(msg) from exc
    if not response.is_success:
        raise _problem(response, key)
    try:
        body = response.json()
    except ValueError as exc:
        msg = "Spicrawl API returned a response that is not JSON."
        raise SpicrawlAPIError(msg) from exc
    if not isinstance(body, dict):
        msg = "Spicrawl API returned an unexpected response shape."
        raise SpicrawlAPIError(msg)
    return body
