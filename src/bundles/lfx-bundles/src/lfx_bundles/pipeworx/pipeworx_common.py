"""Shared HTTP plumbing for the Pipeworx components.

Pipeworx is an open MCP gateway that gives AI agents live data from public
sources. Both components call the fixed host ``https://gateway.pipeworx.io``.
They work anonymously; an optional API key, sent as ``X-API-Key``, raises the
anonymous limits.
"""

from __future__ import annotations

from typing import Any

import httpx

API_BASE_URL = "https://gateway.pipeworx.io"
DOCUMENTATION_URL = "https://pipeworx.io/docs"
USER_AGENT = "langflow-pipeworx-bundle"
DEFAULT_TIMEOUT_SECONDS = 90.0

API_KEY_INFO = "Optional. Leave empty to call Pipeworx anonymously. A Pipeworx API key raises the anonymous limits."

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: "Pipeworx rejected the API key (401)",
    402: "Pipeworx account is out of credits (402)",
    429: "Pipeworx rate limit exceeded (429); an API key raises the anonymous limits",
}


class PipeworxAPIError(Exception):
    """A Pipeworx request failed; the message is safe to show in the component output."""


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
                error = error.get("message")
            detail = str(body.get("message") or error or "")
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = _redact(detail, api_key)[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"Pipeworx API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


def pipeworx_request(
    method: str,
    path: str,
    *,
    api_key: Any,
    timeout: float,
    params: dict[str, Any] | None = None,
    json: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Call the Pipeworx gateway and return the JSON body.

    Raises:
        PipeworxAPIError: On a transport error, a non-2xx status, or a body that is not a JSON object.
    """
    key = secret_value(api_key)
    headers = {"User-Agent": USER_AGENT}
    if key:
        headers["X-API-Key"] = key
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request(method, f"{API_BASE_URL}{path}", params=params, json=json, headers=headers)
    except httpx.TimeoutException as exc:
        msg = f"Pipeworx request timed out after {timeout:g} seconds."
        raise PipeworxAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach Pipeworx: {type(exc).__name__}: {_redact(str(exc), key)}"
        raise PipeworxAPIError(msg) from exc
    if not response.is_success:
        raise PipeworxAPIError(_error_message(response, key))
    try:
        body = response.json()
    except ValueError as exc:
        msg = "Pipeworx returned a response that is not JSON."
        raise PipeworxAPIError(msg) from exc
    if not isinstance(body, dict):
        msg = "Pipeworx returned an unexpected response shape."
        raise PipeworxAPIError(msg)
    return body
