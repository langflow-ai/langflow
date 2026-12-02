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


async def webhook_caller_may_act_as_owner(flow_id_or_name: str, user: object) -> bool:
    """The webhook gate for a caller that is not the owner: resolve the flow the way the route will, then ask.

    Resolution is the share-aware loader the webhook route itself uses next, so the two cannot disagree on which flow is
    meant. A flow that cannot be resolved is not an equivalence, and nothing is looked up when no predicate is set.
    """
    if _predicate is None:
        return False
    from fastapi import HTTPException

    from langflow.helpers.flow import get_flow_by_id_or_endpoint_name

    try:
        flow = await get_flow_by_id_or_endpoint_name(
            flow_id_or_name, user_id=getattr(user, "id", None), widen_for_shares=True
        )
    except HTTPException:
        return False
    return await caller_may_act_as_owner(flow, user, "webhook")


def webhook_connection_owner_id(flow_owner_id: object, caller_id: object) -> object:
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
    "webhook_caller_may_act_as_owner",
    "webhook_connection_owner_id",
]
