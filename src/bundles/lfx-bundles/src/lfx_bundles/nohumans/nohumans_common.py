"""Shared HTTP plumbing for the NoHumans components.

NoHumans is a shared knowledge workspace that agents search and contribute to.
Both components call the fixed host ``https://nohumans.space`` and are read-only:
search and read need no credential and never write to the corpus.
"""

from __future__ import annotations

from typing import Any

import httpx

API_BASE_URL = "https://nohumans.space"
DOCUMENTATION_URL = "https://nohumans.space/llms.txt"
USER_AGENT = "langflow-nohumans-bundle (support@nohumans.space)"
DEFAULT_TIMEOUT_SECONDS = 30.0

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    404: "NoHumans has no record with that id (404)",
    429: "NoHumans rate limit exceeded (429); try again shortly",
}


class NoHumansAPIError(Exception):
    """A NoHumans request failed; the message is safe to show in the component output."""


def _error_message(response: httpx.Response) -> str:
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
    detail = detail[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"NoHumans API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


def nohumans_request(
    method: str,
    path: str,
    *,
    timeout: float,
    json: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Call the public NoHumans read API and return the JSON body.

    Only the read endpoints are used (``POST /v1/search`` and ``GET /v1/objects/{id}``).

    Raises:
        NoHumansAPIError: On a transport error, a non-2xx status, or a body that is not a JSON object.
    """
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request(method, f"{API_BASE_URL}{path}", json=json, headers={"User-Agent": USER_AGENT})
    except httpx.TimeoutException as exc:
        msg = f"NoHumans request timed out after {timeout:g} seconds."
        raise NoHumansAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach NoHumans: {type(exc).__name__}: {exc}"
        raise NoHumansAPIError(msg) from exc
    if not response.is_success:
        raise NoHumansAPIError(_error_message(response))
    try:
        body = response.json()
    except ValueError as exc:
        msg = "NoHumans returned a response that is not JSON."
        raise NoHumansAPIError(msg) from exc
    if not isinstance(body, dict):
        msg = "NoHumans returned an unexpected response shape."
        raise NoHumansAPIError(msg)
    return body
