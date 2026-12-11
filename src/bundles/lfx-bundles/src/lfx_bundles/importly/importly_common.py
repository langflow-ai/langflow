"""Shared HTTP plumbing for the Importly components.

Importly is a media API: it turns a video or audio link into a downloadable file,
a transcript, or metadata. Every component calls the fixed host
``https://api.importly.io`` with the API key as a bearer token. Answers are wrapped
as ``{"success": true, "data": {...}}``; request errors as
``{"success": false, "error", "code", "documentationUrl"}``.

Work runs as a job: ``POST /<endpoint>`` returns a ``jobId`` and a ``status``, and
``GET /<endpoint>/status?id=<jobId>`` reports it until it is ``completed`` or
``failed``. A failed job carries ``message``, ``code`` and ``documentationUrl``.
Polling is free.
"""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import urlsplit

import httpx

API_BASE_URL = "https://api.importly.io"
DOCUMENTATION_URL = "https://www.importly.io/docs"
ICON = "Clapperboard"
# Per-request network timeout. POST /transcribe with ``wait`` holds the request open for up to 60 seconds.
REQUEST_TIMEOUT_SECONDS = 75.0
# How long a component waits for its job by default, and how often it polls.
DEFAULT_WAIT_SECONDS = 180.0
JOB_POLL_SECONDS = 3.0
TERMINAL_STATUSES = frozenset({"completed", "failed"})

API_KEY_INFO = "Your Importly API key, from https://www.importly.io/dashboard/api-key. Free to try, no card required."
URL_INFO = "Link to a video or audio page, such as a YouTube, TikTok, X, Instagram, Vimeo or podcast episode URL."
MAX_COST_INFO = "The most this request may cost, in US dollars. Leave at 0 for no cap."
WAIT_INFO = "How long to wait for the job to finish, in seconds."

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300
_STATUS_LABELS = {
    401: "Importly rejected the API key (401)",
    402: "Importly account is out of credit (402)",
    429: "Importly rate limit exceeded (429)",
}


class ImportlyAPIError(Exception):
    """An Importly request failed; the message is safe to show in the component output."""


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def media_url(value: Any) -> str:
    """Return the stripped URL, or raise when it is not an absolute http(s) URL."""
    url = str(value or "").strip()
    try:
        parsed = urlsplit(url)
        valid = parsed.scheme in {"http", "https"} and bool(parsed.hostname)
    except ValueError:  # e.g. an unmatched bracket in the host
        valid = False
    if not valid:
        msg = f"Enter an absolute http(s) media URL, such as https://www.youtube.com/watch?v=...; got {url!r}."
        raise ImportlyAPIError(msg)
    return url


def max_cost(value: Any) -> float | None:
    """Return the cost cap in dollars, or ``None`` when it is unset or not positive."""
    try:
        cap = float(value or 0)
    except (TypeError, ValueError):
        return None
    return cap if cap > 0 else None


def as_dict(value: Any) -> dict[str, Any]:
    """Return ``value`` when it is a dict, otherwise an empty dict."""
    return value if isinstance(value, dict) else {}


def _redact(text: str, api_key: str) -> str:
    """Replace the API key in text with ***."""
    return text.replace(api_key, "***") if api_key else text


def _with_docs(message: str, body: dict[str, Any]) -> str:
    docs = body.get("documentationUrl")
    return f"{message} See {docs}" if docs else message


def _error_message(response: httpx.Response, api_key: str) -> str:
    """Build a short, key-free error message from a failed API response."""
    detail = ""
    body: dict[str, Any] = {}
    try:
        parsed = response.json()
    except ValueError:
        detail = response.text.strip()
    else:
        if isinstance(parsed, dict):
            body = parsed
            detail = str(body.get("error") or body.get("message") or body.get("code") or "")
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = _redact(detail, api_key)[:_ERROR_DETAIL_LIMIT]
    label = _STATUS_LABELS.get(response.status_code, f"Importly API error ({response.status_code})")
    code = body.get("code")
    if code and code not in label:
        label = f"{label} {code}"
    return _with_docs(f"{label}: {detail}" if detail else label, body)


async def _request(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    *,
    key: str,
    json: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send one request and return the ``data`` object of the answer."""
    headers = {"Authorization": f"Bearer {key}", "accept": "application/json"}
    try:
        if method == "POST":
            response = await client.post(f"{API_BASE_URL}{path}", json=json or {}, headers=headers)
        else:
            response = await client.get(f"{API_BASE_URL}{path}", params=params or {}, headers=headers)
    except httpx.TimeoutException as exc:
        msg = f"Importly request timed out after {REQUEST_TIMEOUT_SECONDS:g} seconds."
        raise ImportlyAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the Importly API: {type(exc).__name__}: {_redact(str(exc), key)}"
        raise ImportlyAPIError(msg) from exc
    if not response.is_success:
        raise ImportlyAPIError(_error_message(response, key))
    try:
        body = response.json()
    except ValueError as exc:
        msg = "Importly API returned a response that is not JSON."
        raise ImportlyAPIError(msg) from exc
    if not isinstance(body, dict) or body.get("success") is False:
        raise ImportlyAPIError(_error_message(response, key))
    data = body.get("data")
    if not isinstance(data, dict):
        msg = "Importly API returned an answer without a data object."
        raise ImportlyAPIError(msg)
    return data


async def _poll(client: httpx.AsyncClient, path: str, job: dict[str, Any], *, key: str) -> dict[str, Any]:
    while job.get("status") not in TERMINAL_STATUSES:
        await asyncio.sleep(JOB_POLL_SECONDS)
        job = await _request(client, "GET", f"{path}/status", key=key, params={"id": job["jobId"]})
    return job


async def run_job(path: str, payload: dict[str, Any], *, api_key: Any, wait_seconds: float) -> dict[str, Any]:
    """Start an Importly job and return it once it has completed.

    Empty values are left out of the request body. The job is polled until it
    completes, fails, or ``wait_seconds`` pass.

    Raises:
        ImportlyAPIError: On a missing key, a transport error, a non-2xx status, an
            answer without a ``data`` object, a failed job, or a job still running
            after the wait.
    """
    key = secret_value(api_key)
    if not key:
        msg = "Enter an Importly API key. Create one at https://www.importly.io/dashboard/api-key."
        raise ImportlyAPIError(msg)
    body = {name: value for name, value in payload.items() if value not in (None, "")}
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
        job = await _request(client, "POST", path, key=key, json=body)
        if job.get("status") not in TERMINAL_STATUSES:
            job_id = str(job.get("jobId") or "")
            if not job_id:
                msg = "Importly queued a job without a job id."
                raise ImportlyAPIError(msg)
            # HTTPX timeouts limit each network operation, so polling also needs an overall deadline.
            try:
                job = await asyncio.wait_for(_poll(client, path, job, key=key), timeout=max(wait_seconds, 1.0))
            except TimeoutError as exc:
                msg = (
                    f"Importly is still working on this request (job {job_id}). "
                    f"Raise the wait time or check GET {path}/status?id={job_id}."
                )
                raise ImportlyAPIError(msg) from exc
    if job.get("status") == "failed":
        code = job.get("code") or "JOB_FAILED"
        message = str(job.get("message") or job.get("error") or "The job failed.")[:_ERROR_DETAIL_LIMIT]
        raise ImportlyAPIError(_with_docs(f"Importly job failed ({code}): {message}", job))
    return job
