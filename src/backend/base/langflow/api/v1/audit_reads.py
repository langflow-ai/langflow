"""The request and response contract shared by the resource-specific audit read APIs.

Parsing is strict on purpose: the Control Plane translates these events into its
public API, and a filter that is silently ignored returns a feed that looks
complete but is not. Unknown parameters, empty values, malformed identifiers or
timestamps, unsupported values, and a cursor reused with other filters all answer 400.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastapi import HTTPException, status
from pydantic import BaseModel, field_serializer
from sqlalchemy import func
from sqlalchemy.orm import aliased
from sqlmodel import and_, col, or_, select

from langflow.services.audit.operations import UNKNOWN_RESOURCE_ID
from langflow.services.audit.query import MAX_PAGE_SIZE, AuditCursorError, AuditEventFilters, list_audit_events
from langflow.services.audit.vocabulary import AuditActorType, AuditEventType, AuditOperation, AuditResult
from langflow.services.database.models.audit_event.model import (
    ACTING_ISSUER_MAX_LENGTH,
    ACTING_SUBJECT_MAX_LENGTH,
    REPRESENTED_ISSUER_MAX_LENGTH,
    REPRESENTED_SUBJECT_MAX_LENGTH,
    AuditEvent,
    as_utc,
)
from langflow.services.deps import get_authorization_service

if TYPE_CHECKING:
    from collections.abc import Collection
    from enum import Enum

    from fastapi import Request
    from sqlalchemy.sql.elements import ColumnElement
    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.services.audit.query import AuditEventPage
    from langflow.services.audit.vocabulary import AuditResourceType
    from langflow.services.database.models.user.model import User

DEFAULT_PAGE_SIZE = 50
_REPEATABLE: dict[str, type[Enum]] = {
    "operation": AuditOperation,
    "event_type": AuditEventType,
    "result": AuditResult,
    "actor_type": AuditActorType,
}
_SINGLE_UUIDS = ("user_id", "actor_id", "request_id")
_TEXT_LIMITS = {
    "acting_subject": ACTING_SUBJECT_MAX_LENGTH,
    "acting_issuer": ACTING_ISSUER_MAX_LENGTH,
    "represented_subject": REPRESENTED_SUBJECT_MAX_LENGTH,
    "represented_issuer": REPRESENTED_ISSUER_MAX_LENGTH,
}
_RFC3339 = re.compile(
    r"^(?P<base>\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2})(?:\.(?P<fraction>\d{1,6}))?(?P<offset>[Zz]|[+-]\d{2}:\d{2})$"
)


def bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


def parse_uuid(name: str, value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        msg = f"{name} must be a UUID"
        raise bad_request(msg) from exc


def parse_timestamp(name: str, value: str) -> datetime:
    """RFC 3339 with a mandatory offset; Python 3.10 cannot parse ``Z`` or short fractions itself."""
    match = _RFC3339.fullmatch(value)
    if match is None:
        msg = f"{name} must be an RFC 3339 timestamp with a timezone offset"
        raise bad_request(msg)
    offset = match["offset"].upper().replace("Z", "+00:00")
    fraction = f".{match['fraction'].ljust(6, '0')}" if match["fraction"] else ""
    try:
        return datetime.fromisoformat(f"{match['base'].replace('t', 'T')}{fraction}{offset}").astimezone(timezone.utc)
    except (OverflowError, ValueError) as exc:
        msg = f"{name} is not a valid timestamp"
        raise bad_request(msg) from exc


def parse_limit(value: str | None) -> int:
    if value is None:
        return DEFAULT_PAGE_SIZE
    msg = f"limit must be an integer from 1 through {MAX_PAGE_SIZE}"
    if not (value.isascii() and value.isdigit()):
        raise bad_request(msg)
    try:
        parsed = int(value)
    except ValueError as exc:  # More digits than int() will convert.
        raise bad_request(msg) from exc
    if not 1 <= parsed <= MAX_PAGE_SIZE:
        raise bad_request(msg)
    return parsed


@dataclass(frozen=True)
class AuditReadQuery:
    filters: AuditEventFilters
    cursor: str | None
    limit: int


#: Authentication, not filtering: ``APIKeyQuery`` reads this from the query string.
_AUTH_PARAMS = frozenset({"x-api-key"})

#: Query keys the ``FlattenQueryStringMiddleware`` middleware must hand over whole.
#: Identity filters and free-text searches can contain commas and are never lists.
VERBATIM_QUERY_PARAMS = frozenset({"q", *_TEXT_LIMITS})


def group_query_params(
    request: Request, allowed: set[str], repeatable: Collection[str] | None = None
) -> dict[str, list[str]]:
    """Group the query string by key, answering 400 for unknown, empty or repeated keys."""
    may_repeat = _REPEATABLE if repeatable is None else repeatable
    grouped: dict[str, list[str]] = {}
    for key, value in request.query_params.multi_items():
        if key in _AUTH_PARAMS:
            continue
        if key not in allowed:
            msg = f"Unknown query parameter: {key}"
            raise bad_request(msg)
        if value == "":
            msg = f"Empty value for query parameter: {key}"
            raise bad_request(msg)
        grouped.setdefault(key, []).append(value)
    for key, values in grouped.items():
        if key not in may_repeat and len(values) > 1:
            msg = f"Query parameter may appear once: {key}"
            raise bad_request(msg)
    return grouped


def _enum_values(key: str, values: list[str], allowed_values: frozenset[Enum] | None = None) -> frozenset[Any]:
    enum = _REPEATABLE[key]
    try:
        parsed = frozenset(enum(value) for value in values)
    except ValueError as exc:
        msg = f"Unsupported value for {key}"
        raise bad_request(msg) from exc
    if allowed_values is not None and not parsed.issubset(allowed_values):
        msg = f"Unsupported value for {key}"
        raise bad_request(msg)
    return parsed


def validate_identity_filter(values: dict[str, str], prefix: str) -> None:
    issuer = f"{prefix}_issuer"
    subject = f"{prefix}_subject"
    for key in (issuer, subject):
        if key in values and len(values[key]) > _TEXT_LIMITS[key]:
            msg = f"{key} is longer than {_TEXT_LIMITS[key]} characters"
            raise bad_request(msg)
    if issuer in values and subject not in values:
        msg = f"{issuer} must be paired with {subject}"
        raise bad_request(msg)


def parse_audit_query(
    request: Request,
    *,
    resource_type: AuditResourceType,
    id_param: str,
    allowed_operations: frozenset[AuditOperation],
    allowed_event_types: frozenset[AuditEventType],
    allowed_results: frozenset[AuditResult],
) -> AuditReadQuery:
    """Turn the raw query string into filters, or answer 400."""
    allowed = {id_param, *_REPEATABLE, *_SINGLE_UUIDS, *_TEXT_LIMITS, "since", "until", "cursor", "limit"}
    grouped = group_query_params(request, allowed)
    single = {key: values[0] for key, values in grouped.items() if key not in _REPEATABLE}
    for prefix in ("acting", "represented"):
        validate_identity_filter(single, prefix)
    since = parse_timestamp("since", single["since"]) if "since" in single else None
    until = parse_timestamp("until", single["until"]) if "until" in single else None
    if since is not None and until is not None and until <= since:
        msg = "until must be later than since"
        raise bad_request(msg)
    uuids = {key: parse_uuid(key, single[key]) for key in (id_param, *_SINGLE_UUIDS) if key in single}
    allowed_enums: dict[str, frozenset[Enum]] = {
        "operation": allowed_operations,
        "event_type": allowed_event_types,
        "result": allowed_results,
    }
    enums = {
        key: _enum_values(key, values, allowed_enums.get(key)) for key, values in grouped.items() if key in _REPEATABLE
    }
    filters = AuditEventFilters(
        resource_type=resource_type,
        resource_id=uuids.get(id_param),
        operations=enums.get("operation", allowed_operations),
        event_types=enums.get("event_type", allowed_event_types),
        results=enums.get("result", allowed_results),
        actor_types=enums.get("actor_type", frozenset()),
        user_id=uuids.get("user_id"),
        actor_id=uuids.get("actor_id"),
        acting_issuer=single.get("acting_issuer"),
        acting_subject=single.get("acting_subject"),
        represented_issuer=single.get("represented_issuer"),
        represented_subject=single.get("represented_subject"),
        request_id=uuids.get("request_id"),
        since=since,
        until=until,
    )
    return AuditReadQuery(filters=filters, cursor=single.get("cursor"), limit=parse_limit(single.get("limit")))


async def read_audit_page(
    session: AsyncSession,
    query: AuditReadQuery,
    visibility: ColumnElement[bool] | None,
) -> AuditEventPage:
    try:
        return await list_audit_events(
            session, query.filters, limit=query.limit, cursor=query.cursor, visibility=visibility
        )
    except AuditCursorError as exc:
        raise bad_request(str(exc)) from exc


async def plugin_decides_visibility() -> bool:
    """True when a registered plugin may widen reads; the OSS pass-through never does."""
    authz = get_authorization_service()
    return bool(await authz.supports_cross_user_fetch() and await authz.is_enabled())


# The same table read from the caller's side, so the window can be correlated.
#: The same table read from the resource's side, to find where its current life began.
_Incarnation = aliased(AuditEvent)


def _newest(operation: AuditOperation) -> Any:
    """When this resource last completed that operation, correlated per row."""
    return (
        select(func.max(col(_Incarnation.timestamp)))
        .where(
            col(_Incarnation.resource_id) == col(AuditEvent.resource_id),
            col(_Incarnation.resource_type) == col(AuditEvent.resource_type),
            col(_Incarnation.operation) == operation.value,
            col(_Incarnation.result) == AuditResult.SUCCEEDED.value,
        )
        .scalar_subquery()
    )


async def owner_visibility(
    user: User, owned_resource_ids: Any, *, resource_id: UUID | None = None
) -> ColumnElement[bool] | None:
    """The OSS floor: events the caller made, and events on what they own in its current life.

    Superusers read everything, and so does a caller a plugin authorized, because
    then the plugin, not ownership, decides what is visible.

    Ownership is of a UUID, and a UUID can be reused: ``PUT /flows/{id}`` and
    ``PUT /projects/{id}`` create at an id the caller chooses, and a delete frees
    that id, for another resource type as much as for the same one. Owning the id
    today therefore cannot grant everything ever recorded for it, or re-creating a
    deleted resource would hand its previous owners' trails to whoever asked.

    The window is the resource's current life, read from the events themselves:

    * the newest ``create`` is where the current life began, and it is part of it;
    * a newer ``delete`` means that create belonged to a life that has since
      ended — the current one started after it, with a create nobody recorded
      (auditing off, or ``create`` excluded), so the window opens *after* the
      delete and the previous owner's rows stay theirs;
    * with neither recorded, the id was never freed, so nothing can have leaked
      into it and the whole stored history belongs to the resource that is there.

    Retention makes that last case ordinary rather than exotic: it deletes by age,
    so a long-lived resource loses its create first, and default and starter
    projects never record one. Reuse always needs a delete, and retention sweeps
    the rows before a delete along with it, so opening fully when no boundary
    survives cannot expose a previous life.

    The nil id is never owned. A failure with no id to name is filed under it, by
    every caller, so a resource created at that id would otherwise read every
    other caller's failed create. Those rows reach their own author through the
    branch below, and nobody else.

    ``resource_id`` keeps the same window over a plugin's decision when the read
    names one resource. The plugin decides who may read that id, but it decides
    against the resource holding it *now*, and the domain it resolves is the
    container the resource is in — one the caller can choose. So a caller with
    ``flow:create`` and ``flow:audit_read`` scoped to their own Project could
    re-create a deleted Flow id there and inherit the previous owner's whole
    trail, which only a global grant is meant to read. A Project is no different:
    ``?project_id=X`` resolves to ``project:X``, and a plugin that cannot decide
    that domain outright resolves it through the workspace X is in *now* — which
    a caller names when they re-create the id. Both named-resource reads
    therefore keep the window. The unfiltered feed keeps its plugin decision
    untouched: it names no id a caller could claim, and that is where a grant
    meant to read every life still reads them all.
    """
    if user.is_superuser:
        return None
    began, ended = _newest(AuditOperation.CREATE), _newest(AuditOperation.DELETE)
    current_life = or_(
        and_(began.is_(None), ended.is_(None)),
        and_(began.isnot(None), or_(ended.is_(None), began > ended), col(AuditEvent.timestamp) >= began),
        and_(ended.isnot(None), or_(began.is_(None), ended >= began), col(AuditEvent.timestamp) > ended),
    )
    if await plugin_decides_visibility():
        # A named-resource window prevents inheriting another owner's old
        # trail through UUID reuse. It must still retain the caller's own
        # events after deletion, just as the owner-filtered branch does.
        return or_(current_life, col(AuditEvent.user_id) == user.id) if resource_id is not None else None
    owned = and_(
        col(AuditEvent.resource_id) != UNKNOWN_RESOURCE_ID,
        col(AuditEvent.resource_id).in_(owned_resource_ids),
        current_life,
    )
    return or_(owned, col(AuditEvent.user_id) == user.id)


class AuditActorRead(BaseModel):
    type: str
    id: UUID | None
    user_id: UUID | None
    represented_issuer: str | None
    represented_subject: str | None
    acting_issuer: str | None
    acting_subject: str | None


def actor_of(event: AuditEvent) -> AuditActorRead:
    """Expose stored acting and represented identities as separate API fields."""
    return AuditActorRead(
        type=event.actor_type,
        id=event.actor_id,
        user_id=event.user_id,
        represented_issuer=event.represented_issuer,
        represented_subject=event.represented_subject,
        acting_issuer=event.acting_issuer,
        acting_subject=event.acting_subject,
    )


class AuditEventReadBase(BaseModel):
    id: UUID
    timestamp: datetime
    action: str
    operation: str
    event_type: str
    result: str
    error_code: str | None
    request_id: UUID
    actor: AuditActorRead
    details: dict[str, Any]

    @field_serializer("timestamp")
    def _rfc3339(self, value: datetime) -> str:
        # Full precision: the order is (timestamp, id), and a rounded timestamp would let
        # a client re-sorting a page disagree with the order the server returned.
        return as_utc(value).isoformat(timespec="microseconds").replace("+00:00", "Z")


def base_fields(event: AuditEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "timestamp": event.timestamp,
        "action": event.action,
        "operation": event.operation,
        "event_type": event.event_type,
        "result": event.result,
        "error_code": event.error_code,
        "request_id": event.request_id,
        "actor": actor_of(event),
        "details": event.details,
    }


def openapi_parameters(id_param: str, id_description: str) -> list[dict[str, Any]]:
    """Document the strictly parsed query string, which the handler reads itself."""

    def param(name: str, description: str, schema: dict[str, Any]) -> dict[str, Any]:
        return {"name": name, "in": "query", "required": False, "description": description, "schema": schema}

    def many(name: str, enum: type[Enum]) -> dict[str, Any]:
        values = [member.value for member in enum]
        return param(name, "Repeatable; values are ORed.", {"type": "array", "items": {"enum": values}})

    return [
        param(id_param, id_description, {"type": "string", "format": "uuid"}),
        many("operation", AuditOperation),
        many("event_type", AuditEventType),
        many("result", AuditResult),
        param("user_id", "Exact Langflow account.", {"type": "string", "format": "uuid"}),
        many("actor_type", AuditActorType),
        param("actor_id", "Exact authenticated principal or credential.", {"type": "string", "format": "uuid"}),
        param("acting_subject", "Exact authenticated-actor subject.", {"type": "string"}),
        param("acting_issuer", "Authenticated-actor issuer; requires acting_subject.", {"type": "string"}),
        param("represented_subject", "Exact represented-user subject.", {"type": "string"}),
        param("represented_issuer", "Represented-user issuer; requires represented_subject.", {"type": "string"}),
        param("request_id", "Exact request correlation id.", {"type": "string", "format": "uuid"}),
        param("since", "Inclusive RFC 3339 timestamp.", {"type": "string", "format": "date-time"}),
        param("until", "Exclusive RFC 3339 timestamp, later than since.", {"type": "string", "format": "date-time"}),
        param("cursor", "Opaque cursor from the previous page.", {"type": "string"}),
        param("limit", "Page size.", {"type": "integer", "minimum": 1, "maximum": MAX_PAGE_SIZE, "default": 50}),
    ]
