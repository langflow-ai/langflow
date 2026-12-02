"""Let a downstream plane say that a caller who is not a flow's owner acts as its owner, for one named purpose.

A flow owner and the principal that runs the flow are usually the same user. On a serving plane they are not: a
deployer owns the deployed flows and a service account of that deployer runs them. Two checks demand the exact owner:

* ``webhook``: the webhook route accepts an API key only from the flow's owner;
* ``memory_base_capture``: a run may fire the owner's memory-base hook only for an owner-equivalent principal, because
  that hook spends the owner's credentials and writes into the owner's knowledge base.

OSS never registers a predicate, so nothing is equivalent and both checks keep their exact-owner meaning. The purposes
are a closed list written at the call sites; they are not stored anywhere and are not share scopes. Everything else that
asks "is the caller the owner?" (tweaks, variable overrides, error details) keeps calling ``caller_owns_flow``, so
registering a predicate widens only the purposes listed here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, get_args

from lfx.log.logger import logger

from langflow.api.utils.execution_errors import caller_owns_flow

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from uuid import UUID

    from langflow.services.database.models.flow.model import FlowRead

OwnerEquivalencePurpose = Literal["webhook", "memory_base_capture"]
OWNER_EQUIVALENCE_PURPOSES = frozenset(get_args(OwnerEquivalencePurpose))

# The predicate is ``(flow_owner_id, caller_id, purpose) -> bool``, asked only when the caller is not the owner.
_predicate: Callable[[UUID, UUID, str], Awaitable[bool]] | None = None


def register_owner_equivalence(predicate: Callable[[UUID, UUID, str], Awaitable[bool]] | None) -> None:
    """Install the predicate, or remove it with ``None``. Process-wide; the last registration wins."""
    global _predicate  # noqa: PLW0603 - process-wide extension registration
    _predicate = predicate


async def caller_may_act_as_owner(flow: object, user: object, purpose: OwnerEquivalencePurpose) -> bool:
    """True for the flow's owner, or for a caller the registered predicate accepts for ``purpose``.

    Fails closed: with no predicate, or when it raises, a non-owner is not equivalent.
    """
    if purpose not in OWNER_EQUIVALENCE_PURPOSES:
        msg = f"unknown owner-equivalence purpose: {purpose!r}"
        raise ValueError(msg)
    if caller_owns_flow(flow, user):
        return True
    owner_id, caller_id = getattr(flow, "user_id", None), getattr(user, "id", None)
    if _predicate is None or owner_id is None or caller_id is None:
        return False
    try:
        return bool(await _predicate(owner_id, caller_id, purpose))
    except Exception:  # noqa: BLE001 - a failing extension must not widen access
        await logger.awarning("Owner-equivalence check failed for %s; treating the caller as a non-owner", purpose)
        return False


async def resolve_webhook_flow(flow_id_or_name: str, user: object) -> FlowRead:
    """The one flow a webhook call means for this caller, or a 404. The route runs the row returned here.

    The caller's own flow comes first, owner-scoped as the strict gate is. Otherwise, when a plane registered a
    predicate, every row with that id or endpoint name is a candidate and the predicate is asked about each one's
    owner: an endpoint name is unique per user, not per plane, so "the first match" could be another owner's flow.
    No accepted row, or more than one, is the same 404 a non-owner gets. Because the route runs this very row, the
    equivalence check and the run cannot be about different flows.
    """
    from fastapi import HTTPException, status

    from langflow.helpers.flow import get_flow_by_id_or_endpoint_name

    caller_id = getattr(user, "id", None)
    not_found = HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail=f"Flow identifier {flow_id_or_name} not found"
    )
    if caller_id is None:  # never an unscoped lookup: user_id=None would resolve any user's flow
        raise not_found
    try:
        return await get_flow_by_id_or_endpoint_name(flow_id_or_name, user_id=caller_id)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_404_NOT_FOUND or _predicate is None:
            raise
    accepted = [
        flow
        for flow in await _flows_with_id_or_endpoint_name(flow_id_or_name)
        if await caller_may_act_as_owner(flow, user, "webhook")
    ]
    if len(accepted) != 1:
        raise not_found
    return accepted[0]


async def webhook_caller_may_act_as_owner(flow_id_or_name: str, user: object) -> bool:
    """The webhook gate for a caller that is not the owner: does exactly one flow it means accept it as the owner?

    Nothing is looked up when no predicate is set. The route then resolves the same row with ``resolve_webhook_flow``.
    """
    if _predicate is None:
        return False
    from fastapi import HTTPException

    try:
        await resolve_webhook_flow(flow_id_or_name, user)
    except HTTPException:
        return False
    return True


async def _flows_with_id_or_endpoint_name(flow_id_or_name: str) -> list[FlowRead]:
    from uuid import UUID

    from lfx.services.deps import session_scope_readonly
    from sqlmodel import select

    from langflow.services.database.models.flow.model import Flow, FlowRead

    try:
        condition = Flow.id == UUID(flow_id_or_name)
    except ValueError:
        condition = Flow.endpoint_name == flow_id_or_name
    async with session_scope_readonly() as session:
        rows = (await session.exec(select(Flow).where(condition).order_by(Flow.id))).all()
    return [FlowRead.model_validate(row, from_attributes=True) for row in rows]


def webhook_connection_owner_id(flow_owner_id: str | UUID | None, caller_id: str | UUID | None) -> str | UUID | None:
    """Whose connections a webhook run resolves: the owner's when the owner called, the caller's otherwise.

    The webhook runs unattended under the owner's identity because in OSS only the owner may call it. A caller admitted
    through this seam acts as the owner for the gate only: it is never lent the owner's connections, and resolves its
    own under the same unattended (per-connection non-interactive opt-in) rule.
    """
    return caller_id if caller_id is not None else flow_owner_id


__all__ = [
    "OWNER_EQUIVALENCE_PURPOSES",
    "OwnerEquivalencePurpose",
    "caller_may_act_as_owner",
    "register_owner_equivalence",
    "resolve_webhook_flow",
    "webhook_caller_may_act_as_owner",
    "webhook_connection_owner_id",
]
