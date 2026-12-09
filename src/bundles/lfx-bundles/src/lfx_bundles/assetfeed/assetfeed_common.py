"""Shared HTTP plumbing for the AssetFeed components.

Every component calls the fixed host ``https://api.assetfeed.com`` with the API key
as a Bearer token. Embeddings, rerank and OCR use the OpenAI-compatible models API
under ``/api/v1/models``; the AI detector uses ``/api/v1/ai-detector/checks``.
"""

from __future__ import annotations

from typing import Any

import httpx

API_BASE_URL = "https://api.assetfeed.com"
MODELS_BASE_URL = f"{API_BASE_URL}/api/v1/models"
AI_DETECTOR_URL = f"{API_BASE_URL}/api/v1/ai-detector/checks"
DOCUMENTATION_URL = "https://assetfeed.com/models"
DEFAULT_TIMEOUT_SECONDS = 60.0

API_KEY_DISPLAY_NAME = "AssetFeed API Key"
API_KEY_INFO = "Your AssetFeed API key."
MISSING_API_KEY_MESSAGE = "Enter an AssetFeed API key."

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: "AssetFeed rejected the API key (401)",
    402: "Not enough AssetFeed credits (402)",
    429: "AssetFeed rate limit exceeded (429)",
}


class AssetFeedAPIError(Exception):
    """An AssetFeed request failed; the message is safe to show in the component output."""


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


def timeout_seconds(value: Any) -> float:
    """Return a positive timeout in seconds, falling back to the default."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SECONDS
    return seconds if seconds > 0 else DEFAULT_TIMEOUT_SECONDS


def _redact(text: str, api_key: str) -> str:
    """Replace the API key in text with ***."""
    return text.replace(api_key, "***") if api_key else text


def _error_detail(body: Any) -> str:
    """Pull the human-readable message out of the error shapes the API returns."""
    if not isinstance(body, dict):
        return ""
    error = body.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or error.get("type") or "")
    return str(body.get("message") or body.get("detail") or error or "")


def _error_message(response: httpx.Response, api_key: str) -> str:
    """Build a short, key-free error message from a failed API response."""
    try:
        detail = _error_detail(response.json())
    except ValueError:
        detail = response.text.strip()
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = _redact(detail, api_key)[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"AssetFeed API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


def assetfeed_post(url: str, *, api_key: Any, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    """POST a JSON body to the AssetFeed API and return the JSON object it answers with.

    Raises:
        AssetFeedAPIError: On a missing key, a transport error, a non-2xx status, or a body that is not a JSON object.
    """
    key = secret_value(api_key)
    if not key:
        raise AssetFeedAPIError(MISSING_API_KEY_MESSAGE)
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request("POST", url, json=payload, headers=headers)
    except httpx.TimeoutException as exc:
        msg = f"AssetFeed request timed out after {timeout:g} seconds."
        raise AssetFeedAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the AssetFeed API: {type(exc).__name__}: {_redact(str(exc), key)}"
        raise AssetFeedAPIError(msg) from exc
    if not response.is_success:
        raise AssetFeedAPIError(_error_message(response, key))
    try:
        body = response.json()
    except ValueError as exc:
        msg = "AssetFeed API returned a response that is not JSON."
        raise AssetFeedAPIError(msg) from exc
    if not isinstance(body, dict):
        msg = "AssetFeed API returned an unexpected response shape."
        raise AssetFeedAPIError(msg)
    return body
