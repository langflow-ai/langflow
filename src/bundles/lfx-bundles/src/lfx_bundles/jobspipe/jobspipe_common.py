"""Shared HTTP plumbing for the JobsPipe components.

JobsPipe is a job-postings data API: live postings from 57 sources across 160+
countries in one normalized schema, plus a company tech-stack scanner. Every
component calls the fixed host ``https://api.jobspipe.dev`` with the API key as
a Bearer token.
"""

from __future__ import annotations

from typing import Any

import httpx

API_BASE_URL = "https://api.jobspipe.dev"
DOCUMENTATION_URL = "https://docs.jobspipe.dev"
DEFAULT_TIMEOUT_SECONDS = 60.0

API_KEY_INFO = (
    "Your JobsPipe API key, which starts with jp_live_. Create one in the dashboard under "
    "Settings > API Keys at https://jobspipe.dev. The Free plan includes 1,000 credits."
)

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: "JobsPipe rejected the API key (401)",
    402: "JobsPipe account is out of credits (402)",
    429: "JobsPipe rate limit exceeded (429)",
}


class JobsPipeAPIError(Exception):
    """A JobsPipe request failed; the message is safe to show in the component output."""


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


def _redact(text: str, api_key: str) -> str:
    """Replace the API key in text with ***."""
    return text.replace(api_key, "***") if api_key else text


def _error_detail(body: Any) -> str:
    """Pull the human-readable message out of the error shapes the API returns."""
    if not isinstance(body, dict):
        return ""
    return str(body.get("error") or body.get("message") or "")


def _error_message(response: httpx.Response, api_key: str) -> str:
    """Build a short, key-free error message from a failed API response."""
    try:
        detail = _error_detail(response.json())
    except ValueError:
        detail = response.text.strip()
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = _redact(detail, api_key)[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"JobsPipe API error ({response.status_code})")
    return f"{label}: {detail}" if detail else label


def jobspipe_request(
    method: str,
    path: str,
    *,
    api_key: Any,
    timeout: float,
    json: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Call the JobsPipe API and return the JSON body.

    Raises:
        JobsPipeAPIError: On a missing key, a transport error, a non-2xx status, or a body that is not a JSON object.
    """
    key = secret_value(api_key)
    if not key:
        msg = "Enter a JobsPipe API key. Create one at https://jobspipe.dev under Settings > API Keys."
        raise JobsPipeAPIError(msg)
    headers = {"Authorization": f"Bearer {key}"}
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request(method, f"{API_BASE_URL}{path}", json=json, headers=headers)
    except httpx.TimeoutException as exc:
        msg = f"JobsPipe request timed out after {timeout:g} seconds."
        raise JobsPipeAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the JobsPipe API: {type(exc).__name__}: {_redact(str(exc), key)}"
        raise JobsPipeAPIError(msg) from exc
    if not response.is_success:
        raise JobsPipeAPIError(_error_message(response, key))
    try:
        body = response.json()
    except ValueError as exc:
        msg = "JobsPipe API returned a response that is not JSON."
        raise JobsPipeAPIError(msg) from exc
    if not isinstance(body, dict):
        msg = "JobsPipe API returned an unexpected response shape."
        raise JobsPipeAPIError(msg)
    return body


def run_job_search(
    payload: dict[str, Any],
    *,
    api_key: Any,
    timeout: float,
    include_description: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """POST ``/v1/jobs/search`` and return ``(jobs, metadata)``.

    The job ``description`` is the largest field by far, so it is dropped unless asked for.

    Raises:
        JobsPipeAPIError: When the request fails or the response has no ``data`` list.
    """
    body = jobspipe_request("POST", "/v1/jobs/search", api_key=api_key, timeout=timeout, json=payload)
    jobs = body.get("data")
    if not isinstance(jobs, list):
        msg = "JobsPipe API returned a search response without a data list."
        raise JobsPipeAPIError(msg)
    rows = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        row = {key: value for key, value in job.items() if value is not None}
        if not include_description:
            row.pop("description", None)
        rows.append(row)
    metadata = body.get("metadata")
    return rows, metadata if isinstance(metadata, dict) else {}


def clamp(value: Any, low: int, high: int, default: int) -> int:
    """Return ``value`` as an int within ``[low, high]``, or ``default`` when it is not a number."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(number, low), high)
