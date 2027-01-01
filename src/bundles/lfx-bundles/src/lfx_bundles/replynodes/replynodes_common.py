"""Shared HTTP plumbing for the ReplyNodes components.

ReplyNodes is an API for AI agents: web search, page scraping, site maps and
crawls, company search and brand data. Every component calls the fixed host
``https://api.replynodes.com`` with the API key as a Bearer token. Successful
responses are ``{"data": ...}``; failures are
``{"error": {"code", "message", "request_id"}}``.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import httpx
from lfx.schema.data import Data

API_BASE_URL = "https://api.replynodes.com"
DOCUMENTATION_URL = "https://docs.replynodes.com"
DEFAULT_TIMEOUT_SECONDS = 60.0
# Crawls load several pages, so they get a longer default.
CRAWL_TIMEOUT_SECONDS = 180.0

API_KEY_INFO = (
    "Your ReplyNodes API key. A free key includes 500 credits; create one at https://platform.replynodes.com/api-keys."
)

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: "ReplyNodes rejected the API key (401)",
    402: "ReplyNodes rejected the request: no credits left (402)",
    429: "ReplyNodes rate limit exceeded (429)",
}


class ReplyNodesAPIError(Exception):
    """A ReplyNodes request failed; the message is safe to show in the component output."""


def make_data(text: str, data: dict[str, Any] | None = None) -> Data:
    """Build a ``Data`` whose ``text`` is the given string and whose ``data`` holds the row fields."""
    return Data(data={**(data or {}), "text": text})


def error_data(message: str) -> Data:
    """Build the ``Data`` a component returns when a request fails."""
    return make_data(message, {"error": message})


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
        raise ReplyNodesAPIError(msg)
    return url


def bare_domain(value: Any) -> str:
    """Return a bare domain such as ``stripe.com`` from a domain or URL, or raise when none is found."""
    text = str(value or "").strip()
    if text:
        try:
            parsed = urlsplit(text if "://" in text else f"//{text}")
            host = (parsed.hostname or "").lower()
        except ValueError:
            host = ""
        if "." in host:
            return host.removeprefix("www.")
    msg = f"Enter a domain, such as stripe.com; got {text!r}."
    raise ReplyNodesAPIError(msg)


def clamp(value: Any, low: int, high: int, default: int) -> int:
    """Return ``value`` as an int limited to ``low``..``high``; ``default`` when it is not a number."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return min(max(number, low), high)


def _redact(text: str, api_key: str) -> str:
    """Replace the API key in text with ***."""
    return text.replace(api_key, "***") if api_key else text


def _error_detail(body: Any) -> str:
    """Pull the human-readable message out of the error shapes the API returns."""
    if not isinstance(body, dict):
        return ""
    error = body.get("error")
    if isinstance(error, dict):
        detail = str(error.get("message") or error.get("code") or "")
        code = error.get("code")
        return f"{detail} [{code}]" if code and detail != str(code) else detail
    return str(body.get("detail") or body.get("message") or error or "")


def _error_message(response: httpx.Response, api_key: str) -> str:
    """Build a short, key-free error message from a failed API response."""
    try:
        detail = _error_detail(response.json())
    except ValueError:
        detail = response.text.strip()
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = _redact(detail, api_key)[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"ReplyNodes API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


def replynodes_get(
    path: str,
    *,
    api_key: Any,
    timeout: float,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Call a ReplyNodes GET endpoint and return the ``data`` object of the response.

    Empty parameters are dropped from the query string.

    Raises:
        ReplyNodesAPIError: On a missing key, a transport error, a non-2xx status, or a body without a ``data`` object.
    """
    key = secret_value(api_key)
    if not key:
        msg = (
            "Enter a ReplyNodes API key. A free key includes 500 credits; "
            "create one at https://platform.replynodes.com/api-keys."
        )
        raise ReplyNodesAPIError(msg)
    query = {name: value for name, value in (params or {}).items() if value not in (None, "")}
    headers = {"Authorization": f"Bearer {key}"}
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request("GET", f"{API_BASE_URL}{path}", params=query, headers=headers)
    except httpx.TimeoutException as exc:
        msg = f"ReplyNodes request timed out after {timeout:g} seconds."
        raise ReplyNodesAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the ReplyNodes API: {type(exc).__name__}: {_redact(str(exc), key)}"
        raise ReplyNodesAPIError(msg) from exc
    if not response.is_success:
        raise ReplyNodesAPIError(_error_message(response, key))
    try:
        body = response.json()
    except ValueError as exc:
        msg = "ReplyNodes API returned a response that is not JSON."
        raise ReplyNodesAPIError(msg) from exc
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        msg = "ReplyNodes API returned an unexpected response shape."
        raise ReplyNodesAPIError(msg)
    return data
