"""Shared HTTP plumbing for the Tensorust components.

Two fixed hosts, both run by Tensorust:

* ``https://router.tensorust.com``: the model router (``/v1/route``, ``/v1/models``,
  ``/v1/usage``) and the grounding check (``/v1/grounding``). Without a key both answer
  as a rate-limited demo; a ``trk_`` key unlocks full use and metered billing.
* ``https://shop.tensorust.com``: the business screen (``/api/v1/kyb/screen``). The key
  ``preview`` is a free sandbox with the same fields.

Only message text, candidate model ids and the names to screen are sent. Provider API keys
never leave Langflow.
"""

from __future__ import annotations

from typing import Any

import httpx

ROUTER_BASE_URL = "https://router.tensorust.com"
SHOP_BASE_URL = "https://shop.tensorust.com"
ROUTER_DOCS_URL = "https://router.tensorust.com/v1/benchmark"
SCREEN_DOCS_URL = "https://shop.tensorust.com/providers"
USER_AGENT = "langflow-tensorust"
DEFAULT_TIMEOUT_SECONDS = 10.0
SCREEN_PREVIEW_KEY = "preview"
SCREEN_BATCH_LIMIT = 25

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: "Tensorust rejected the API key (401)",
    429: "Tensorust rate limit exceeded (429); add an API key or try again shortly",
}


class TensorustAPIError(Exception):
    """A Tensorust request failed; the message is safe to show in the component output."""


def _error_message(response: httpx.Response) -> str:
    detail = ""
    try:
        body = response.json()
    except ValueError:
        detail = response.text.strip()
    else:
        if isinstance(body, dict):
            err = body.get("error") or body.get("message") or ""
            if isinstance(err, dict):
                err = err.get("message") or ""
            detail = str(err)
    detail = detail[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"Tensorust API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


def tensorust_request(
    method: str,
    url: str,
    *,
    timeout: float,
    payload: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Send one request to a Tensorust endpoint and return the JSON object it answers with.

    Raises:
        TensorustAPIError: On a transport error, a non-2xx status, or a body that is not a JSON object.
    """
    all_headers = {"Accept": "application/json", "User-Agent": USER_AGENT, **(headers or {})}
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request(method, url, params=params, json=payload, headers=all_headers)
    except httpx.TimeoutException as exc:
        msg = f"Tensorust request timed out after {timeout:g} seconds."
        raise TensorustAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the Tensorust API: {type(exc).__name__}: {exc}"
        raise TensorustAPIError(msg) from exc
    if not response.is_success:
        raise TensorustAPIError(_error_message(response))
    try:
        body = response.json()
    except ValueError as exc:
        msg = "Tensorust API returned a response that is not JSON."
        raise TensorustAPIError(msg) from exc
    if not isinstance(body, dict):
        msg = "Tensorust API returned an unexpected response shape."
        raise TensorustAPIError(msg)
    return body


def router_headers(api_key: str | None) -> dict[str, str]:
    """Bearer auth for the router host; no header at all means the keyless demo."""
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


def secret_value(value: Any) -> str:
    """The plain string of a ``SecretStrInput`` value (str or pydantic ``SecretStr``), stripped."""
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    raw = getter() if callable(getter) else value
    return str(raw or "").strip()
