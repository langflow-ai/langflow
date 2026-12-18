"""Shared HTTP plumbing and inputs for the Taplio components.

Taplio is a LinkedIn growth platform. Every component calls the fixed host
``https://api.taplio.com/v1`` with a personal API key as a Bearer token.
Successful answers are wrapped as ``{"data": ..., "meta": {...}}``; failures as
``{"error": {"code", "message", "details"}}``. The API rejects empty optional
query values, so they are left out before the request goes out.
"""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
from lfx.io import FloatInput, IntInput, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

API_BASE_URL = "https://api.taplio.com/v1"
DOCUMENTATION_URL = "https://api.taplio.com/v1.json"
SOURCE = "langflow"
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_LIMIT = 10
MAX_LIMIT = 50

API_KEY_INFO = (
    "Your personal Taplio API key, from Taplio > Settings > Integrations (paid plans)."  # pragma: allowlist secret
)
# Appended to the description of every component that acts on LinkedIn under the user's name.
LINKEDIN_ACTION_NOTICE = (
    "This acts on the user's LinkedIn account under their name: "
    "call it only when the user explicitly asks for it, never on your own initiative."
)

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: "Taplio rejected the API key (401)",
    402: "This Taplio plan does not include this feature (402)",
    403: "This Taplio plan does not include this feature (403)",
    404: "Taplio could not find this item (404)",
    429: "Taplio rate limit or daily allowance reached (429)",
}
_ID = re.compile(r"^[A-Za-z0-9_:\-.]+$")


class TaplioAPIError(Exception):
    """A Taplio request failed; the message is safe to show in the component output."""


def api_key_input() -> SecretStrInput:
    return SecretStrInput(
        name="api_key",
        display_name="Taplio API Key",
        info=API_KEY_INFO,
        required=True,
    )


def timeout_input() -> FloatInput:
    return FloatInput(
        name="timeout",
        display_name="Timeout (seconds)",
        info="How long to wait for Taplio to answer.",
        value=DEFAULT_TIMEOUT_SECONDS,
        advanced=True,
    )


def limit_input() -> IntInput:
    return IntInput(
        name="limit",
        display_name="Max Results",
        info=f"How many items to return, from 1 to {MAX_LIMIT}.",
        value=DEFAULT_LIMIT,
        advanced=True,
        tool_mode=True,
    )


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def text_value(value: Any) -> str:
    """Return a component input as a stripped string (empty when unset)."""
    return str(value or "").strip()


def clamp_limit(value: Any) -> int:
    """Keep a page size between 1 and ``MAX_LIMIT``."""
    try:
        number = int(value or DEFAULT_LIMIT)
    except (TypeError, ValueError):
        number = DEFAULT_LIMIT
    return min(max(number, 1), MAX_LIMIT)


def required_id(value: Any, label: str) -> str:
    """Return an ID input, or raise when it is empty or cannot be a Taplio ID."""
    item_id = text_value(value)
    if not item_id:
        msg = f"Enter the {label}."
        raise TaplioAPIError(msg)
    if not _ID.match(item_id):
        msg = f"The {label} {item_id!r} is not a valid Taplio ID."
        raise TaplioAPIError(msg)
    return item_id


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
            details = error.get("details")
            if details:
                extra = details if isinstance(details, str) else json.dumps(details, ensure_ascii=False)
                detail = f"{detail} ({extra})" if detail else extra
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = _redact(detail, api_key)[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"Taplio API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


def _clean(values: dict[str, Any] | None) -> dict[str, Any]:
    """Drop empty values, which the Taplio API rejects."""
    return {name: value for name, value in (values or {}).items() if value not in (None, "")}


async def taplio_request(
    method: str,
    path: str,
    *,
    api_key: Any,
    timeout: Any,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Call the Taplio API and return the response envelope (``{}`` for a 204).

    Raises:
        TaplioAPIError: On a missing key, a transport error, a non-2xx status, or a body that is not a JSON object.
    """
    key = secret_value(api_key)
    if not key:
        msg = "Enter a Taplio API key. Find it in Taplio under Settings > Integrations."
        raise TaplioAPIError(msg)
    try:
        seconds = float(timeout or DEFAULT_TIMEOUT_SECONDS)
    except (TypeError, ValueError):
        seconds = DEFAULT_TIMEOUT_SECONDS
    headers = {
        "Authorization": f"Bearer {key}",
        "X-Taplio-Source": SOURCE,
        "Accept": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=seconds) as client:
            response = await client.request(
                method,
                f"{API_BASE_URL}{path}",
                params=_clean(params),
                json=_clean(json_body) if json_body is not None else None,
                headers=headers,
            )
    except httpx.TimeoutException as exc:
        msg = f"Taplio request timed out after {seconds:g} seconds."
        raise TaplioAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the Taplio API: {type(exc).__name__}: {_redact(str(exc), key)}"
        raise TaplioAPIError(msg) from exc
    if not response.is_success:
        raise TaplioAPIError(_error_message(response, key))
    if response.status_code == 204 or not response.content:  # noqa: PLR2004
        return {}
    try:
        body = response.json()
    except ValueError as exc:
        msg = "Taplio API returned a response that is not JSON."
        raise TaplioAPIError(msg) from exc
    if not isinstance(body, dict):
        msg = "Taplio API returned an unexpected response shape."
        raise TaplioAPIError(msg)
    return body


def envelope_object(body: dict[str, Any]) -> dict[str, Any]:
    """Return the ``data`` object of an answer, or raise when it is missing."""
    data = body.get("data")
    if not isinstance(data, dict):
        msg = "Taplio API returned an answer without a data object."
        raise TaplioAPIError(msg)
    return data


def envelope_list(body: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the ``data`` list of an answer, or raise when it is missing."""
    data = body.get("data")
    if not isinstance(data, list):
        msg = "Taplio API returned an answer without a data list."
        raise TaplioAPIError(msg)
    return [item for item in data if isinstance(item, dict)]


def with_text(data: dict[str, Any], text: str) -> dict[str, Any]:
    """Return a copy of ``data`` with a ``text`` key for ``Data(data=...)``.

    Same fields as ``Data(text=text, data=data)``: a ``text`` key already in
    ``data`` wins.
    """
    payload = dict(data)
    payload.setdefault("text", text)
    return payload


async def error_data(component: Any, exc: TaplioAPIError) -> Data:
    """Log the error, show it as the component status, and return it as a ``Data``."""
    await logger.aerror(str(exc))
    component.status = str(exc)
    return Data(data=with_text({"error": str(exc)}, str(exc)))


async def error_frame(component: Any, exc: TaplioAPIError) -> DataFrame:
    """Same as ``error_data``, as a one-row ``Table``."""
    return DataFrame([await error_data(component, exc)])


def item_data(item: dict[str, Any], text_field: str = "content") -> Data:
    """Wrap one API item as a ``Data`` whose ``text`` is its main text."""
    return Data(data=with_text(item, str(item.get(text_field) or "")))
