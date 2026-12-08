"""Shared HTTP plumbing for the Sitelas components.

Sitelas builds and runs small-business websites. Every component calls the
Sitelas REST API at ``https://sitelas.com/api/v1`` with a personal API key
(``stl_pat_...``) as a Bearer token. Failures answer
``{"error": {"code", "message"}}`` with an HTTP status of 400 or more.

The ``SITELAS_BASE_URL`` environment variable points the components at another
Sitelas deployment, such as a local development server.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
import uuid
from typing import Any
from urllib.parse import quote

import httpx

DEFAULT_BASE_URL = "https://sitelas.com"
DOCUMENTATION_URL = "https://sitelas.com/docs/agents#rest-api"
DEFAULT_TIMEOUT_SECONDS = 30.0
# Starting an assistant request answers at once, but give it room.
START_TIMEOUT_SECONDS = 120.0
# How long Ask Assistant waits for the result before returning the request as
# still working, and how often it checks. One request can take several minutes.
DEFAULT_WAIT_SECONDS = 600
POLL_SECONDS = 5.0
# Worth one retry of the start request: no answer, or the service briefly unavailable.
_RETRY_STATUSES = frozenset({0, 502, 503, 504})
_ERROR_DETAIL_LIMIT = 300
_REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._:-]{1,100}")

API_KEY_INFO = (
    "Your Sitelas API key (stl_pat_...). Create one at sitelas.com → Dashboard → Account → API keys. "
    "Creating a site, asking the assistant and reading an assistant request need a key with read & write "
    "permission; listing sites, templates and submissions works with a read-only key."
)
SITE_ID_INFO = "The site id from Sitelas List Sites."


class SitelasAPIError(Exception):
    """A Sitelas request failed; the message is safe to show in the component output."""

    def __init__(self, message: str, *, code: str = "error", status: int = 0, detail: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.detail = detail or message

    def as_dict(self) -> dict[str, Any]:
        """The error as the API shapes it, for a component's output."""
        return {"error": {"code": self.code, "message": self.detail}}


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def base_url() -> str:
    """The Sitelas deployment to call: ``SITELAS_BASE_URL`` or https://sitelas.com."""
    return (os.getenv("SITELAS_BASE_URL") or DEFAULT_BASE_URL).strip().rstrip("/")


def path_segment(value: Any, label: str) -> str:
    """Return ``value`` stripped and URL-escaped for a path, or raise when it is empty."""
    text = str(value or "").strip()
    if not text:
        msg = f"Enter the {label}."
        raise SitelasAPIError(msg, code="invalid_input")
    return quote(text, safe="")


def split_list(value: Any) -> list[str]:
    """Split a comma- or newline-separated input into a list of non-empty strings."""
    if isinstance(value, (list, tuple)):
        items = [str(item) for item in value]
    else:
        items = str(value or "").replace("\n", ",").split(",")
    return [item.strip() for item in items if item.strip()]


def _redact(text: str, api_key: str) -> str:
    return text.replace(api_key, "***") if api_key else text


def _error_from_response(response: httpx.Response, api_key: str) -> SitelasAPIError:
    code = "http_error"
    message = ""
    try:
        body = response.json()
    except ValueError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        code = str(error.get("code") or code)
        message = str(error.get("message") or "")
    if not message:
        message = " ".join((response.text or response.reason_phrase or "Request failed").split())
    message = _redact(message, api_key)[:_ERROR_DETAIL_LIMIT]
    return SitelasAPIError(
        f"{message} ({code}, HTTP {response.status_code})", code=code, status=response.status_code, detail=message
    )


async def sitelas_request(
    method: str,
    path: str,
    *,
    api_key: Any,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    params: dict[str, Any] | None = None,
    json: dict[str, Any] | None = None,
) -> Any:
    """Call ``/api/v1{path}`` and return the decoded JSON body.

    Raises:
        SitelasAPIError: On a missing key, a transport error, an HTTP status of 400
            or more (carrying the API's error code), or an answer that is not JSON.
    """
    key = secret_value(api_key)
    if not key:
        msg = "Enter a Sitelas API key. Create one at sitelas.com → Dashboard → Account → API keys."
        raise SitelasAPIError(msg, code="missing_api_key")
    url = f"{base_url()}/api/v1{path}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.request(
                method,
                url,
                params={name: value for name, value in (params or {}).items() if value not in (None, "")},
                json=json,
                headers={
                    "Authorization": f"Bearer {key}",
                    "Accept": "application/json",
                    "User-Agent": "langflow-sitelas",
                },
            )
    except httpx.TimeoutException as exc:
        msg = f"Sitelas did not answer within {timeout:g} seconds."
        raise SitelasAPIError(msg, code="timeout") from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach Sitelas: {type(exc).__name__}: {_redact(str(exc), key)}"
        raise SitelasAPIError(msg, code="network_error") from exc
    if response.status_code >= 400:  # noqa: PLR2004
        raise _error_from_response(response, key)
    if not response.content:
        return {}
    try:
        return response.json()
    except ValueError as exc:
        msg = f"Sitelas returned a response that is not JSON (HTTP {response.status_code})."
        raise SitelasAPIError(msg, code="invalid_response", status=response.status_code) from exc


def as_rows(payload: Any) -> list[dict[str, Any]]:
    """Return the dict entries of a list answer (empty when the answer is not a list)."""
    if not isinstance(payload, list):
        return []
    return [item for item in payload if isinstance(item, dict)]


async def ask_assistant(
    site_id: str,
    instruction: str,
    *,
    api_key: Any,
    image_urls: list[str] | None = None,
    wait_seconds: float = DEFAULT_WAIT_SECONDS,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Start an assistant request and wait for it, up to about ``wait_seconds``.

    The request is started with ``wait: false`` and a ``request_id`` (the one
    given, or a new one), so a retry after a dropped connection returns the same
    request instead of starting (and charging for) a second one. The start is
    retried once on no answer or a 502/503/504; if the retry gets no answer
    either, the result has status ``unknown`` with the ``request_id`` and a
    ``note`` on resending it with that id. It is then checked every ``POLL_SECONDS``
    until its status is no longer ``working`` or the deadline passes; a request
    still running is returned with status ``working`` and its ``id``. If a status
    check fails, the request is returned with a ``note`` saying it is still running.
    """
    deadline = time.monotonic() + max(0.0, float(wait_seconds))

    def left() -> float:
        return deadline - time.monotonic()

    request_id = str(request_id or "").strip()
    if request_id and not _REQUEST_ID_PATTERN.fullmatch(request_id):
        msg = "The request id may only use letters, digits and . _ : - (up to 100 characters)."
        raise SitelasAPIError(msg, code="invalid_input")
    request_id = request_id or uuid.uuid4().hex
    body: dict[str, Any] = {"instruction": instruction, "wait": False, "request_id": request_id}
    if image_urls:
        body["image_urls"] = list(image_urls)[:5]
    path = f"/sites/{path_segment(site_id, 'site id')}/assistant"
    try:
        task = await sitelas_request(
            "POST", path, api_key=api_key, timeout=min(START_TIMEOUT_SECONDS, max(15.0, left())), json=body
        )
    except SitelasAPIError as exc:
        if exc.status not in _RETRY_STATUSES or exc.code == "missing_api_key":
            raise
        # Same request_id: if the first attempt reached Sitelas, this returns that
        # request rather than starting (and charging for) another.
        try:
            task = await sitelas_request("POST", path, api_key=api_key, timeout=15.0, json=body)
        except SitelasAPIError as retry_exc:
            if retry_exc.status not in _RETRY_STATUSES:
                raise
            return {
                "status": "unknown",
                "request_id": request_id,
                "site_id": str(site_id).strip(),
                "note": (
                    "Sitelas did not answer, so this request may or may not have started. Do not send it as a "
                    "new request. To find out without paying twice, call sitelas_ask_assistant again with the "
                    f"same site_id, instruction and image_urls and request_id '{request_id}': it returns the "
                    "existing request if it started, or starts it once if it did not."
                ),
            }
    if not isinstance(task, dict):
        msg = "Sitelas returned an assistant answer that is not an object."
        raise SitelasAPIError(msg, code="invalid_response")

    while task.get("status") == "working" and left() > 0:
        await asyncio.sleep(min(POLL_SECONDS, left()))
        try:
            latest = await sitelas_request(
                "GET",
                f"/assistant/tasks/{path_segment(task.get('id'), 'request id')}",
                api_key=api_key,
                timeout=max(1.0, min(DEFAULT_TIMEOUT_SECONDS, left())),
            )
        except SitelasAPIError as exc:
            return {
                **task,
                "note": (
                    f"Could not check on the request just now ({exc.message}). "
                    "It is still running: check it later with its id. Do not send it again."
                ),
            }
        if isinstance(latest, dict):
            task = latest
    if task.get("status") == "working" and "note" not in task:
        task = {
            **task,
            "note": "Still working. Check it later with Sitelas Get Request and this id. Do not send it again.",
        }
    return task
