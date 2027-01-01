"""Shared HTTP plumbing for the Automatio components.

Automatio runs web agents: a task described in plain words goes to an agent that searches,
opens pages and writes up what it found. Web search and page reading are also available as
single calls. Every component calls the fixed host ``https://automatio.ai`` with the API key
as a Bearer token.
"""

from __future__ import annotations

from typing import Any

import httpx

API_BASE_URL = "https://automatio.ai/api/v1"
DOCUMENTATION_URL = "https://automatio.ai/api-docs"
API_KEYS_URL = "https://automatio.ai/integrations?tab=api-keys"
DEFAULT_TIMEOUT_SECONDS = 60.0

API_KEY_INFO = f"Your Automatio API key. Create one at {API_KEYS_URL}."  # pragma: allowlist secret

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300


class AutomatioAPIError(Exception):
    """An Automatio request failed; the message is safe to show in the component output.

    ``retryable`` is true when the failure can pass by itself, so the same request may be repeated.
    ``task_id`` names the task that was already started when a later request failed.
    """

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.task_id = ""


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def _clip(text: str, api_key: str) -> str:
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    return text.strip().replace(api_key, "***")[:_ERROR_DETAIL_LIMIT]


def _error_message(status_code: int, body: Any, api_key: str) -> str:
    """Build a short, key-free message from a refusal and the fix the API names for it."""
    said = body.get("error") if isinstance(body, dict) else None
    if not isinstance(said, str) or not said.strip():
        return f"Automatio API error ({status_code})."
    remedy = body.get("remedy")
    action = remedy.get("action") if isinstance(remedy, dict) else None
    message = f"{said.strip().rstrip('.')}."
    if isinstance(action, str) and action.strip():
        message = f"{message} {action.strip()}"
    return f"Automatio API error ({status_code}): {_clip(message, api_key)}"


async def automatio_request(
    method: str,
    path: str,
    *,
    api_key: Any,
    timeout: float,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send one request to the Automatio API and return the JSON object it answers with.

    Raises:
        AutomatioAPIError: On a missing key, a transport error, a non-2xx status, or an answer
            that is not a JSON object.
    """
    key = secret_value(api_key)
    if not key:
        msg = f"Enter an Automatio API key. Create one at {API_KEYS_URL}."
        raise AutomatioAPIError(msg)
    if not (key.isascii() and key.isprintable()):
        msg = f"The Automatio API key holds a character no key has. Copy it again from {API_KEYS_URL}."
        raise AutomatioAPIError(msg)
    try:
        # httpx follows no redirects by default, so the key goes to automatio.ai only.
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.request(
                method,
                f"{API_BASE_URL}/{path}",
                json=payload,
                headers={"authorization": f"Bearer {key}", "accept": "application/json"},
            )
    except httpx.TimeoutException as exc:
        msg = f"Automatio did not answer within {timeout:g} seconds."
        raise AutomatioAPIError(msg, retryable=True) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach Automatio: {type(exc).__name__}: {_clip(str(exc), key)}"
        raise AutomatioAPIError(msg, retryable=True) from exc

    try:
        body = response.json()
    except ValueError:
        body = None
    if not response.is_success:
        status = response.status_code
        raise AutomatioAPIError(
            _error_message(status, body, key),
            retryable=status == httpx.codes.TOO_MANY_REQUESTS or status >= httpx.codes.INTERNAL_SERVER_ERROR,
        )
    if not isinstance(body, dict):
        msg = "Automatio returned an answer in an unexpected shape."
        raise AutomatioAPIError(msg)
    return body


async def automatio_tool(tool: str, params: dict[str, Any], *, api_key: Any, timeout: float) -> dict[str, Any]:
    """Call one Automatio data tool and return its ``data`` object."""
    body = await automatio_request(
        "POST", "query", api_key=api_key, timeout=timeout, payload={"tool": tool, "params": params}
    )
    data = body.get("data")
    if body.get("success") is False or not isinstance(data, dict):
        detail = body.get("error")
        msg = (
            _clip(detail, secret_value(api_key))
            if isinstance(detail, str) and detail.strip()
            else "Automatio returned an answer without data."
        )
        raise AutomatioAPIError(msg)
    return data
