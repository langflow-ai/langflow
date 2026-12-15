"""Input checks and error wording shared by the workflow tools."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeVar
from uuid import UUID

from lfx.mcp.client import LangflowAPIError

if TYPE_CHECKING:
    from collections.abc import Awaitable

T = TypeVar("T")

_DEFAULT_STATUS_MESSAGES: dict[int, str] = {
    400: "Langflow rejected the request",
    401: "The API key is missing or invalid",
    403: "This user is not allowed to do that",
    404: "Not found, or not visible to this user",
    409: "Conflict with the current state",
    413: "The payload is too large for this server",
    422: "Invalid input",
    429: "Too many requests; wait and retry",
}
_SERVER_ERROR = "Langflow failed to complete the request; retry later"
FLOW_HINTS: dict[int, str] = {404: "Flow not found, or not visible to this user"}


class ToolInputError(ValueError):
    """A tool argument failed validation before any request was sent."""


class ToolCallError(RuntimeError):
    """A Langflow request failed; the message says what to do next."""


def require_uuid(value: Any, field: str) -> str:
    """Return ``value`` as a canonical UUID string, so it is safe to place in a URL path."""
    try:
        return str(UUID(str(value).strip()))
    except (TypeError, ValueError) as exc:
        msg = f"{field} must be a UUID, got {value!r}"
        raise ToolInputError(msg) from exc


def require_text(value: Any, field: str, *, max_length: int) -> str:
    """Return a stripped, non-empty string no longer than ``max_length``."""
    text = str(value or "").strip()
    if not text:
        msg = f"{field} must not be empty"
        raise ToolInputError(msg)
    if len(text) > max_length:
        msg = f"{field} must be at most {max_length} characters"
        raise ToolInputError(msg)
    return text


def describe_api_error(exc: LangflowAPIError, hints: dict[int, str] | None = None) -> str:
    """Turn an API failure into one sentence an agent can act on."""
    status = exc.status_code
    base = (hints or {}).get(status) or _DEFAULT_STATUS_MESSAGES.get(status)
    if base is None:
        base = _SERVER_ERROR if status >= 500 else f"Langflow answered {status}"  # noqa: PLR2004
    return f"{base} (HTTP {status}): {exc.detail}" if exc.detail else f"{base} (HTTP {status})"


async def call_api(request: Awaitable[T], hints: dict[int, str] | None = None) -> T:
    """Await a client request and re-raise an API failure as a readable tool error."""
    try:
        return await request
    except LangflowAPIError as exc:
        raise ToolCallError(describe_api_error(exc, hints)) from exc


def clip(text: Any, limit: int) -> str:
    """Return ``text`` as a string cut to ``limit`` characters, marking the cut."""
    value = text if isinstance(text, str) else str(text)
    if len(value) <= limit:
        return value
    return f"{value[:limit]}... [{len(value) - limit} more characters]"
