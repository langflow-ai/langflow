"""Shared HTTP plumbing for the SupaBird components.

SupaBird is a social media growth agent. Every component calls the fixed host
``https://api.supabird.io`` (REST API ``/v1``) with the API key sent as a Bearer
token. Failures come back as ``{"error": "<code>", "message": "<text>"}``.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

API_BASE_URL = "https://api.supabird.io"
DOCUMENTATION_URL = "https://api.supabird.io/v1/docs"
DEFAULT_TIMEOUT_SECONDS = 30.0
# A call that takes longer than about 20 seconds answers 202 with a job id; the job is
# polled until it finishes or this many seconds pass.
JOB_WAIT_SECONDS = 240.0
JOB_POLL_SECONDS = 4.0
# A 429 is retried once when the API asks for a wait no longer than this many seconds.
MAX_RETRY_AFTER_SECONDS = 30.0

API_KEY_INFO = (
    "Your SupaBird API key. Create one in SupaBird under Profile > API & Apps "
    "(https://x.supabird.io). The API needs a SupaBird Pro or trial account."  # pragma: allowlist secret
)

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300


class SupaBirdAPIError(Exception):
    """A SupaBird request failed; the message is safe to show in the component output."""


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def _redact(text: str, api_key: str) -> str:
    """Replace the API key in text with ***."""
    return text.replace(api_key, "***") if api_key else text


def _retry_after(response: httpx.Response) -> float | None:
    """Return the ``Retry-After`` header of a response in seconds, if it is a number."""
    try:
        return max(0.0, float(response.headers.get("Retry-After", "")))
    except ValueError:
        return None


def _error_message(response: httpx.Response, api_key: str) -> str:
    """Build a short, key-free error message from a failed API response."""
    code = ""
    detail = ""
    try:
        body = response.json()
    except ValueError:
        detail = response.text.strip()
    else:
        if isinstance(body, dict):
            code = str(body.get("error") or "")
            detail = str(body.get("message") or "")
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = _redact(detail, api_key)[:_ERROR_DETAIL_LIMIT]
    status = response.status_code
    if status == httpx.codes.UNAUTHORIZED:
        label = "SupaBird rejected the API key (401)"
    elif status == httpx.codes.PAYMENT_REQUIRED and code == "credits_exhausted":
        label = "SupaBird credits are used up (402)"
    elif status == httpx.codes.PAYMENT_REQUIRED:
        label = "SupaBird Pro or trial needed (402)"
    elif status == httpx.codes.TOO_MANY_REQUESTS:
        wait = _retry_after(response)
        label = "SupaBird rate limit exceeded (429)"
        if wait is not None:
            label += f", retry after {wait:g} seconds"
    else:
        label = f"SupaBird API error ({status})"
    return f"{label}: {detail}" if detail else label


async def _send(
    method: str,
    path: str,
    *,
    key: str,
    timeout: float,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> httpx.Response:
    """Send one request, retrying once after a short 429 ``Retry-After``; return a 2xx response."""
    for attempt in (1, 2):
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.request(
                    method,
                    f"{API_BASE_URL}{path}",
                    params=params or None,
                    json=json_body,
                    headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
                )
        except httpx.TimeoutException as exc:
            msg = f"SupaBird request timed out after {timeout:g} seconds."
            raise SupaBirdAPIError(msg) from exc
        except httpx.RequestError as exc:
            msg = f"Could not reach the SupaBird API: {type(exc).__name__}: {_redact(str(exc), key)}"
            raise SupaBirdAPIError(msg) from exc
        wait = _retry_after(response) if response.status_code == httpx.codes.TOO_MANY_REQUESTS else None
        if wait is not None and wait <= MAX_RETRY_AFTER_SECONDS and attempt == 1:
            await asyncio.sleep(wait)
            continue
        if not response.is_success:
            raise SupaBirdAPIError(_error_message(response, key))
        return response
    msg = "SupaBird request failed."  # pragma: no cover - the loop always returns or raises
    raise SupaBirdAPIError(msg)  # pragma: no cover


def _json_object(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError as exc:
        msg = "SupaBird API returned a response that is not JSON."
        raise SupaBirdAPIError(msg) from exc
    if not isinstance(body, dict):
        msg = "SupaBird API returned an unexpected answer."
        raise SupaBirdAPIError(msg)
    return body


async def _poll_job(job_id: str, *, key: str, timeout: float) -> dict[str, Any]:
    """Poll ``GET /v1/jobs/{id}`` until the job leaves ``running``."""
    while True:
        await asyncio.sleep(JOB_POLL_SECONDS)
        job = _json_object(await _send("GET", f"/v1/jobs/{job_id}", key=key, timeout=timeout))
        status = job.get("status")
        if status == "failed":
            detail = _redact(str(job.get("error") or "the job failed"), key)[:_ERROR_DETAIL_LIMIT]
            msg = f"SupaBird job {job_id} failed: {detail}"
            raise SupaBirdAPIError(msg)
        if status != "running":
            return job


async def supabird_request(
    method: str,
    path: str,
    *,
    api_key: Any,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    wait_for_job: bool = True,
) -> dict[str, Any]:
    """Call a SupaBird endpoint and return the JSON object of the finished answer.

    Empty query parameters are left out. A ``202`` answer carries a ``job_id``; with
    ``wait_for_job`` it is polled until it finishes or ``JOB_WAIT_SECONDS`` pass, so a
    job is never returned as if it were the result. A ``429`` with a short
    ``Retry-After`` is retried once.

    Raises:
        SupaBirdAPIError: On a missing key, a transport error, a non-2xx status, a
            failed job, or a job still running after the wait.
    """
    key = secret_value(api_key)
    if not key:
        msg = "Enter a SupaBird API key. Create one in SupaBird under Profile > API & Apps."
        raise SupaBirdAPIError(msg)
    query = {name: value for name, value in (params or {}).items() if value not in (None, "")}
    response = await _send(method, path, key=key, timeout=timeout, params=query, json_body=json_body)
    data = _json_object(response)
    if response.status_code != httpx.codes.ACCEPTED or not wait_for_job:
        return data

    job_id = str(data.get("job_id") or "")
    if not job_id or not all(char.isalnum() or char in "_-" for char in job_id):
        msg = "SupaBird started a job without a usable job id."
        raise SupaBirdAPIError(msg)
    # HTTPX timeouts limit each network operation, so polling also needs an overall deadline.
    try:
        return await asyncio.wait_for(_poll_job(job_id, key=key, timeout=timeout), timeout=JOB_WAIT_SECONDS)
    except asyncio.TimeoutError as exc:
        msg = f"SupaBird is still working on this request (job {job_id}). Try again in a minute."
        raise SupaBirdAPIError(msg) from exc
