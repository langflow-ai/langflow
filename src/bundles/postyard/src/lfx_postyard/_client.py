"""What the Postyard components share."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, TypeVar

from lfx.inputs.inputs import SecretStrInput
from postyard import Postyard, PostyardApiError, PostyardConnectionError  # ty: ignore[missing-module-member]

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

T = TypeVar("T")

MAX_TEXT_CHARS = 50_000
SERVER_ERROR = 500
MESSAGE_FIELDS = (
    "id",
    "conversation_id",
    "mailbox_id",
    "direction",
    "folder",
    "from",
    "from_name",
    "to",
    "cc",
    "reply_to",
    "subject",
    "preview",
    "received_at",
    "is_read",
    "is_handled",
    "has_attachments",
)


def api_key_input() -> SecretStrInput:
    return SecretStrInput(
        name="postyard_api_key",
        display_name="Postyard API Key",
        required=True,
        info=(
            "Create one in Postyard under Agents & API. With the Read and draft preset, "
            "Postyard refuses every send with it."
        ),
    )


def run(api_key: str, action: Callable[[Postyard], T], *, send: bool = False) -> T:
    """Runs the action, and turns an API error into one a flow can show."""
    if not api_key:
        msg = "Postyard API key is required. Set the Postyard API Key input."
        raise ValueError(msg)
    try:
        with Postyard(api_key) as client:
            return action(client)
    except (PostyardApiError, PostyardConnectionError) as error:
        raise ValueError(_explained(error, send=send)) from error


def _explained(error: PostyardApiError | PostyardConnectionError, *, send: bool) -> str:
    unknown = isinstance(error, PostyardConnectionError) or (
        error.status >= SERVER_ERROR or error.code in ("idempotency_in_flight", "unexpected_response")
    )
    if send and unknown:
        return (
            f"The send may have happened: {error}. Before anything else, send the same draft again "
            f"with idempotency key {error.idempotency_key}"
        )
    if isinstance(error, PostyardApiError) and error.code == "missing_scope":
        return f"{error} This API key is not allowed to do that: leave the draft for a person to send."
    return str(error)


def checked_id(name: str, value: Any) -> str:
    """IDs go into URL paths, so anything that is not a UUID is refused before the request."""
    try:
        return str(uuid.UUID(str(value or "").strip()))
    except ValueError:
        msg = f"{name} must be an ID from an earlier Postyard result."
        raise ValueError(msg) from None


def addresses(value: Any) -> list[str]:
    return [part.strip() for part in str(value or "").replace(";", ",").split(",") if part.strip()]


def picked(record: Mapping[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {field: record[field] for field in fields if record.get(field) not in (None, [], "")}


def drafted(message: Mapping[str, Any]) -> dict[str, Any]:
    return {"draft": picked(message, MESSAGE_FIELDS), "sent": False, "note": "Saved as a draft. Nothing was sent."}
