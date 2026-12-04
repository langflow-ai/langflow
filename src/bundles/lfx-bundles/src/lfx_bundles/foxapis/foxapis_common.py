"""Shared request helper for the FoxAPIs components (https://foxapis.com/docs)."""

from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import quote

import httpx

BASE_URL = "https://api.foxapis.com"
USER_AGENT = "lfx-bundles-foxapis/0.1.0"
_PENDING = {"queued", "running", "pending", "processing"}


class FoxAPIsError(RuntimeError):
    """Raised when FoxAPIs answers with an error or no key was given."""


def call(
    api_key: str | None,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    query: dict[str, Any] | None = None,
    timeout: float = 60.0,
    poll_seconds: float = 90.0,
) -> Any:
    """Call one FoxAPIs endpoint and return its JSON answer.

    Empty values are left out. A 202 answer carries a job id: the helper polls the job until it is done.
    """
    if not api_key:
        msg = "Add a FoxAPIs API key. Free starting credits: https://foxapis.com/trial"
        raise FoxAPIsError(msg)
    params = {k: v for k, v in (query or {}).items() if v not in (None, "")}
    payload = {k: v for k, v in body.items() if v not in (None, "")} if body is not None else None
    response = httpx.request(
        method,
        BASE_URL + path,
        params=params or None,
        json=payload,
        headers={"Authorization": f"Bearer {api_key}", "User-Agent": USER_AGENT},
        timeout=timeout,
    )
    if response.status_code >= 400:  # noqa: PLR2004
        msg = f"FoxAPIs {response.status_code}: {response.text[:200]}"
        raise FoxAPIsError(msg)
    try:
        data = response.json() if response.text else None
    except json.JSONDecodeError:
        data = {"raw": response.text}
    if response.status_code == 202 and isinstance(data, dict) and data.get("job_id"):  # noqa: PLR2004
        return _wait_for_job(api_key, str(data["job_id"]), timeout, poll_seconds)
    return data


def _wait_for_job(api_key: str, job_id: str, timeout: float, poll_seconds: float) -> Any:
    deadline = time.monotonic() + poll_seconds
    while time.monotonic() < deadline:
        last = call(api_key, "GET", "/v1/jobs/" + quote(job_id, safe=""), timeout=timeout)
        state = last.get("status") if isinstance(last, dict) else None
        if state == "error":
            detail = str(last.get("error") or last.get("detail") or "no reason given")[:200]
            msg = f"FoxAPIs job {job_id} failed: {detail}"
            raise FoxAPIsError(msg)
        if state not in _PENDING:
            return last
        time.sleep(3)
    msg = (
        f"FoxAPIs job {job_id} was still running after {poll_seconds:.0f} seconds. "
        "It keeps running: read it later with GET /v1/jobs/{job_id} instead of submitting it again."
    )
    raise FoxAPIsError(msg)
