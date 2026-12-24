"""Shared HTTP plumbing for the ScrapingRabbit components.

ScrapingRabbit is a web data API. Every component sends one GET request to the fixed
host ``https://api.scrapingrabbit.com/v1`` with the API key in the ``x-api-key`` header.
Successful answers are wrapped as ``{"success": true, "data": {...}}``; failures as
``{"success": false, "code": "...", "message": "..."}``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
from lfx.log.logger import logger
from lfx.schema.data import Data

if TYPE_CHECKING:
    from lfx.custom.custom_component.component import Component

API_BASE_URL = "https://api.scrapingrabbit.com/v1"
DOCUMENTATION_URL = "https://scrapingrabbit.com/docs"
# The API stops slow endpoints after 70 seconds and answers with its own message, so wait a little longer.
DEFAULT_TIMEOUT_SECONDS = 75.0

API_KEY_INFO = "Your ScrapingRabbit API key. Create one at https://scrapingrabbit.com/dashboard/keys."

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300


class ScrapingRabbitAPIError(Exception):
    """A ScrapingRabbit request failed; the message is safe to show in the component output."""


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def require_text(value: Any, label: str, example: str) -> str:
    """Return the stripped text, or raise when it is empty, so an empty input never sends a request."""
    text = str(value or "").strip()
    if not text:
        msg = f"Enter a value for {label}, such as {example}."
        raise ScrapingRabbitAPIError(msg)
    return text


def _redact(text: str, api_key: str) -> str:
    """Replace the API key in text with ***."""
    return text.replace(api_key, "***") if api_key else text


def _error_message(response: httpx.Response, api_key: str) -> str:
    """Build a short, key-free error message around the API's own message."""
    try:
        body = response.json()
    except ValueError:
        detail = response.text.strip()
    else:
        detail = str(body.get("message") or body.get("code") or "") if isinstance(body, dict) else ""
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = _redact(detail, api_key)[:_ERROR_DETAIL_LIMIT]
    label = f"ScrapingRabbit API error ({response.status_code})"
    return f"{label}: {detail}" if detail else label


async def scrapingrabbit_request(
    path: str,
    *,
    api_key: Any,
    timeout: float,
    params: dict[str, Any] | None = None,
) -> Any:
    """GET a ScrapingRabbit endpoint and return the ``data`` of the answer.

    Empty parameters are left out of the query string.

    Raises:
        ScrapingRabbitAPIError: On a missing or malformed key, a transport error, a non-2xx status,
            or an answer without ``data``.
    """
    key = secret_value(api_key)
    if not key:
        msg = "Enter a ScrapingRabbit API key. Create one at https://scrapingrabbit.com/dashboard/keys."
        raise ScrapingRabbitAPIError(msg)
    # httpx repeats a header value it refuses in its error, escaped, so _redact would not find the key there.
    if not (key.isascii() and key.isprintable()):
        msg = "The ScrapingRabbit API key contains characters that a key cannot have. Copy it again."
        raise ScrapingRabbitAPIError(msg)
    query = {name: value for name, value in (params or {}).items() if value not in (None, "")}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(
                f"{API_BASE_URL}{path}",
                params=query,
                headers={"x-api-key": key, "accept": "application/json"},
            )
    except httpx.TimeoutException as exc:
        msg = f"ScrapingRabbit request timed out after {timeout:g} seconds."
        raise ScrapingRabbitAPIError(msg) from exc
    except (httpx.RequestError, httpx.InvalidURL, UnicodeEncodeError) as exc:
        msg = f"Could not send the request to ScrapingRabbit: {type(exc).__name__}: {_redact(str(exc), key)}"
        raise ScrapingRabbitAPIError(msg) from exc
    if not response.is_success:
        raise ScrapingRabbitAPIError(_error_message(response, key))
    try:
        body = response.json()
    except ValueError as exc:
        msg = "ScrapingRabbit returned a response that is not JSON."
        raise ScrapingRabbitAPIError(msg) from exc
    if not isinstance(body, dict) or body.get("data") is None:
        msg = "ScrapingRabbit returned an answer without data."
        raise ScrapingRabbitAPIError(msg)
    return body["data"]


async def request_object(component: Component, path: str, params: dict[str, Any]) -> dict[str, Any]:
    """Send a component's request, with its key and timeout, and return the answer's object."""
    data = await scrapingrabbit_request(
        path,
        api_key=getattr(component, "api_key", None),
        timeout=float(getattr(component, "timeout", None) or DEFAULT_TIMEOUT_SECONDS),
        params=params,
    )
    if not isinstance(data, dict):
        msg = "ScrapingRabbit returned an unexpected response shape."
        raise ScrapingRabbitAPIError(msg)
    return data


async def error_data(component: Component, exc: ScrapingRabbitAPIError) -> Data:
    """Log a failure, show it as the component's status, and return it as a ``Data`` with ``error``."""
    await logger.aerror(str(exc))
    component.status = str(exc)
    return Data(data={"text": str(exc), "error": str(exc)})
