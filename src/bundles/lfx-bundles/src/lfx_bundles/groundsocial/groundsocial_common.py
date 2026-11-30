"""Shared HTTP plumbing for the Groundsocial components.

Groundsocial is an API for public social and web data. Every component calls the
fixed host ``https://api.groundsocial.dev`` with the API key as a Bearer token.
Successful answers are the platform's own JSON object (no envelope); failures are
``{"error": {"code", "message", "hint", "retryable", ...}}`` with a 4xx/5xx status.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urlsplit

import httpx

API_BASE_URL = "https://api.groundsocial.dev"
DOCUMENTATION_URL = "https://groundsocial.dev/docs"
DEFAULT_TIMEOUT_SECONDS = 60.0

API_KEY_INFO = (
    "Your Groundsocial API key (starts with gs_live_). "  # pragma: allowlist secret
    "Sign up at https://groundsocial.dev/app/sign-in?new=1 to get one."
)

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: "Groundsocial rejected the API key (401)",
    402: "Groundsocial account is out of credits (402)",
    429: "Groundsocial rate limit exceeded (429)",
}


class GroundsocialAPIError(Exception):
    """A Groundsocial request failed; the message is safe to show in the component output."""


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def path_segment(value: str) -> str:
    """Encode an id or URL as one path segment (Groundsocial accepts either in ``{id}``)."""
    return quote(value, safe="")


def parse_http_url(value: Any, example: str) -> tuple[str, str]:
    """Return ``(url, host)`` for an absolute http(s) URL, or raise with a hint showing ``example``."""
    url = str(value or "").strip()
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        valid = parsed.scheme in {"http", "https"} and bool(host)
    except ValueError:  # e.g. an unmatched bracket in the host
        host, valid = "", False
    if not valid:
        msg = f"Enter an absolute http(s) URL, such as {example}; got {url!r}."
        raise GroundsocialAPIError(msg)
    return url, host.removeprefix("www.").removeprefix("m.")


def host_matches(host: str, *domains: str) -> bool:
    """Whether ``host`` is one of ``domains`` or a subdomain of one."""
    return any(host == d or host.endswith(f".{d}") for d in domains)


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
        GroundsocialAPIError: On a missing key, a transport error, a non-2xx status,
            or an answer that is not a JSON object.
    """
    key = secret_value(api_key)
    if not key:
        msg = "Enter a Groundsocial API key. Sign up at https://groundsocial.dev/app/sign-in?new=1 to get one."
        raise GroundsocialAPIError(msg)
    query = {name: value for name, value in (params or {}).items() if value not in (None, "")}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(
                f"{API_BASE_URL}{path}",
                params=query,
                headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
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
