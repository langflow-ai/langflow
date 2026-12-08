"""Shared HTTP plumbing for the SocialTap components.

SocialTap is a social media scraper API. Every component calls the fixed host
``https://socialtap.dev`` with the API key in the ``x-api-key`` header, at
``/v1/<platform>/<endpoint>``. Successful answers are ``{"data": ..., "meta": {...}}``,
with a ``page`` object when ``data`` is a list; failures are
``{"error": {"code", "message", ...}}``.
"""

from __future__ import annotations

from typing import Any

import httpx
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

API_BASE_URL = "https://socialtap.dev"
DOCUMENTATION_URL = "https://socialtap.dev/docs/?ref=oss-langflow"
DEFAULT_TIMEOUT_SECONDS = 60.0
# Transcribing a video without captions can take longer than reading a page.
TRANSCRIPT_TIMEOUT_SECONDS = 120.0

API_KEY_INFO = "Your SocialTap API key. Sign up at https://socialtap.dev/signup/?ref=oss-langflow to get one."

# Upper bound on the response text echoed into an error message.
_ERROR_DETAIL_LIMIT = 300


class SocialTapAPIError(Exception):
    """A SocialTap request failed; the message is safe to show in the component output."""


def secret_value(value: Any) -> str:
    """Unwrap a ``SecretStr``-like value into a stripped plain string (empty when unset)."""
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value or "").strip()


def require_text(value: Any, message: str) -> str:
    """Return the stripped input, or raise with ``message`` when it is empty."""
    text = str(value or "").strip()
    if not text:
        raise SocialTapAPIError(message)
    return text


def platform_path(platform: Any, platforms: list[str], endpoint: str) -> str:
    """Return ``/v1/<platform>/<endpoint>``, or raise when the platform is not one of ``platforms``."""
    name = str(platform or "").strip().lower()
    if name not in platforms:
        msg = f"Choose a platform from: {', '.join(platforms)}; got {name!r}."
        raise SocialTapAPIError(msg)
    return f"/v1/{name}/{endpoint}"


def error_data(error: SocialTapAPIError) -> Data:
    """Return a failed request as a ``Data`` with the message as ``text`` and ``error``."""
    return Data(data={"text": str(error), "error": str(error)})


def _redact(text: str, api_key: str) -> str:
    """Replace the API key in text with ***."""
    return text.replace(api_key, "***") if api_key else text


def _error_message(response: httpx.Response, api_key: str) -> str:
    """Build a short, key-free error message from a failed API response."""
    detail = ""
    try:
        body = response.json()
    except ValueError:
        detail = response.text.strip()
    else:
        error = body.get("error") if isinstance(body, dict) else None
        if isinstance(error, dict):
            code, message = error.get("code"), error.get("message")
            detail = f"{code}: {message}" if code and message else str(message or code or "")
    # Redact before truncating, so a key cut at the limit cannot leak in part.
    detail = _redact(detail, api_key)[:_ERROR_DETAIL_LIMIT]
    label = f"SocialTap API error ({response.status_code})"
    return f"{label}: {detail}" if detail else label


async def socialtap_request(
    path: str,
    *,
    api_key: Any,
    timeout: float,
    params: dict[str, Any],
) -> dict[str, Any]:
    """GET a SocialTap endpoint and return the whole answer: ``data``, ``meta`` and, for lists, ``page``.

    Empty parameters are left out of the query string.

    Raises:
        SocialTapAPIError: On a missing key, a transport error, a non-2xx status, or
            an answer without ``data``.
    """
    key = secret_value(api_key)
    if not key:
        msg = "Enter a SocialTap API key. Sign up at https://socialtap.dev/signup/?ref=oss-langflow to get one."
        raise SocialTapAPIError(msg)
    query = {name: value for name, value in params.items() if value not in (None, "")}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(
                f"{API_BASE_URL}{path}",
                params=query,
                headers={"x-api-key": key, "accept": "application/json"},
            )
    except httpx.TimeoutException as exc:
        msg = f"SocialTap request timed out after {timeout:g} seconds."
        raise SocialTapAPIError(msg) from exc
    except httpx.RequestError as exc:
        msg = f"Could not reach the SocialTap API: {type(exc).__name__}: {_redact(str(exc), key)}"
        raise SocialTapAPIError(msg) from exc
    if not response.is_success:
        raise SocialTapAPIError(_error_message(response, key))
    try:
        body = response.json()
    except ValueError as exc:
        msg = "SocialTap API returned a response that is not JSON."
        raise SocialTapAPIError(msg) from exc
    if not isinstance(body, dict) or body.get("data") is None:
        msg = "SocialTap API returned an answer without data."
        raise SocialTapAPIError(msg)
    return body


class PageCache:
    """The outcome of the last page a list component fetched, keyed by the request.

    A list component has two outputs, the items and Page Info, that read the same
    page, so both see one answer: the page, or the same error. Each run starts a new
    cache, and other inputs (another handle, query or cursor, as an agent calling the
    tool sends) fetch again.
    """

    def __init__(self) -> None:
        self._key: tuple[str, tuple[tuple[str, str], ...]] | None = None
        self._outcome: dict[str, Any] | SocialTapAPIError = {}

    async def fetch(self, path: str, *, api_key: Any, timeout: float, params: dict[str, str]) -> dict[str, Any]:
        key = (path, tuple(sorted(params.items())))
        if key != self._key:
            try:
                self._outcome = await _list_page(path, api_key=api_key, timeout=timeout, params=params)
            except SocialTapAPIError as exc:
                self._outcome = exc
            self._key = key
        if isinstance(self._outcome, SocialTapAPIError):
            raise self._outcome
        return self._outcome


async def _list_page(path: str, *, api_key: Any, timeout: float, params: dict[str, str]) -> dict[str, Any]:
    page = await socialtap_request(path, api_key=api_key, timeout=timeout, params=params)
    if not isinstance(page["data"], list):
        msg = "SocialTap API returned a list answer without a list of items."
        raise SocialTapAPIError(msg)
    return page


def page_rows(page: dict[str, Any]) -> DataFrame:
    """Return one row per item of a list answer."""
    return DataFrame([Data(data=item) for item in page["data"] if isinstance(item, dict)])


def page_info(page: dict[str, Any]) -> Data:
    """Return the ``next_cursor`` for the next page and whether ``has_more`` pages exist."""
    info = page.get("page")
    if not isinstance(info, dict):
        info = {}
    return Data(data={"next_cursor": info.get("next_cursor"), "has_more": bool(info.get("has_more"))})
