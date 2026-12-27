"""Shared HTTP plumbing for the Grades.com components.

Grades.com collects the customer reviews of a business from Google and other review sites in one
place. Every component sends one request to the fixed host ``https://app.grades.com`` (the
Grades.com Reviews API, ``/api/v1``) with the API key as a Bearer token, and never follows
redirects. Error messages are safe to show: the key is redacted from every message.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

import httpx

API_BASE_URL = "https://app.grades.com/api/v1"
DOCUMENTATION_URL = "https://www.grades.com/integrations"
API_KEYS_URL = "https://my.grades.com/connect"
DEFAULT_TIMEOUT_SECONDS = 60.0
USER_AGENT = "langflow-grades"

API_KEY_INFO = (
    f"Your Grades.com API key. Create one at {API_KEYS_URL}"  # pragma: allowlist secret
    " with the reviews:read, reviews:write and companies:read scopes."
)
BUSINESS_ID_INFO = "The ID of the business (location), from the Grades.com Businesses component."

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: f"Grades.com rejected the API key (401). Check the key at {API_KEYS_URL}",
    403: "Grades.com refused the request (403). Check the key's scopes and the plan",
}


class GradesAPIError(Exception):
    """A Grades.com request failed; the message is safe to show in the component output."""


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def uuid_param(value: Any, label: str) -> str:
    """Return the value as a UUID string. IDs go into the URL path, so only a real UUID passes."""
    try:
        return str(uuid.UUID(str(value or "").strip()))
    except ValueError:
        msg = f"{label} must be an ID such as 4b2551e3-0000-4000-8000-000000000000."
        raise GradesAPIError(msg) from None


def date_param(value: Any, label: str) -> str | None:
    """Return a ``YYYY-MM-DD`` date, or None when the value is empty."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        msg = f"{label} must be a date such as 2026-12-01."
        raise GradesAPIError(msg) from None


def int_param(value: Any, label: str, low: int, high: int) -> int | None:
    """Return a whole number between low and high, or None when the value is empty."""
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        msg = f"{label} must be a whole number from {low} to {high}."
        raise GradesAPIError(msg) from None
    if number != number or not low <= number <= high or number != int(number):  # noqa: PLR0124 (NaN)
        msg = f"{label} must be a whole number from {low} to {high}."
        raise GradesAPIError(msg)
    return int(number)


def _redact(text: str, api_key: str) -> str:
    """Replace the API key in text with ***."""
    return text.replace(api_key, "***") if api_key else text


def _clip(text: str, api_key: str) -> str:
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    return _redact(text.strip(), api_key)[:_ERROR_DETAIL_LIMIT]


def _error_message(response: httpx.Response, api_key: str) -> str:
    """Build a short, key-free error message from a failed API response."""
    label = _STATUS_LABELS.get(response.status_code)
    if label:
        return f"{label}."
    detail = ""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        detail = str(body.get("detail") or body.get("title") or body.get("message") or "")
    detail = _clip(detail, api_key)
    if response.status_code == 429:  # noqa: PLR2004
        detail = detail or "Grades.com rate limit reached."
        wait = str(response.headers.get("retry-after", "")).strip()
        if wait.isdigit():
            detail += f" Try again in {wait} seconds."
    return f"{detail or 'The request did not work.'} (Grades.com, error {response.status_code})"


async def grades_call(
    method: str,
    path: str,
    *,
    api_key: Any,
    timeout: float,
    params: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send one request to the Grades.com Reviews API and return the JSON object it answered.

    Empty query parameters are left out of the request.

    Raises:
        GradesAPIError: On a missing key, a transport error, a non-2xx status, or an answer
            that is not a JSON object.
    """
    key = secret_value(api_key)
    if not key or not key.isascii() or any(char.isspace() for char in key):
        msg = f"Enter a Grades.com API key. Create one at {API_KEYS_URL}."
        raise GradesAPIError(msg)
    query = {name: value for name, value in (params or {}).items() if value not in (None, "")}
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            response = await client.request(
                method,
                API_BASE_URL + path,
                params=query or None,
                json=body,
                headers={
                    "authorization": f"Bearer {key}",
                    "accept": "application/json",
                    "user-agent": USER_AGENT,
                },
            )
    except httpx.TimeoutException as exc:
        msg = f"Grades.com did not answer within {timeout:g} seconds. Please try again."
        raise GradesAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach Grades.com: {type(exc).__name__}: {_clip(str(exc), key)}"
        raise GradesAPIError(msg) from exc
    if not response.is_success:
        raise GradesAPIError(_error_message(response, key))
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        msg = "Grades.com sent an answer this component could not read. Please try again."
        raise GradesAPIError(msg)
    return data


def as_object(value: Any) -> dict[str, Any]:
    """Return the value when it is a JSON object, else an empty dict."""
    return value if isinstance(value, dict) else {}
