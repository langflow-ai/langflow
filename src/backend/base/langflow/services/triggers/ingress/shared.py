"""Shared receivers: one provider callback address used by several triggers.

Some providers accept only one callback address per account. A delivery to
that address names the account, not a trigger, so it has to reach every
trigger listening on that account. A provider opts in by supplying
``TriggerProvider.shared_ingress``. The ingress route then hands that hook every
delivery for the provider instead of resolving one trigger by its public id.

The work is split so the anonymous route keeps its rules in one place:

* The route reads the bounded body, charges the budgets, commits once, audits,
  and answers every refusal with the same ``404``.
* The provider's ``shared_ingress(session, request, public_id)`` hook verifies
  the delivery before it reads the database, finds the receiver the public id
  names, and answers a verification handshake. It returns a
  :class:`SharedDelivery`, returns ``None`` when no receiver uses that
  address, or raises ``IngressRejected``.
* The delivery's ``routes`` callback runs only after the receiver's budget is
  charged. It lists the member triggers and the canonical items each one gets.
* :func:`fan_out` appends each member's items in the request's transaction. A
  member whose settings or state changed while the delivery was in flight is
  skipped without failing the others.

Nothing here runs a flow or calls the provider back. The dispatcher runs each
member's flow afterwards, as that member's owner.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from lfx.log.logger import logger

from langflow.services.triggers.constants import AUDIT_INGRESS_ACCEPT, AUDIT_INGRESS_REJECT
from langflow.services.triggers.source_items import validate_source_items

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.services.database.models.trigger.model import Trigger

#: Audit reasons specific to shared receivers. The shared ones (bad signature,
#: body too large, rate limited) come from the verifiers.
REASON_UNKNOWN_RECEIVER = "unknown_receiver"
REASON_STORAGE_FAILED = "storage_failed"

#: A receiver key names a counter and an audit row, so it is bounded and kept
#: to characters that cannot be mistaken for a separator in either. The length
#: matches ``trigger_subscription.provider_subscription_id``.
_RECEIVER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,254}$")

#: How many trigger ids an audit row lists. The counts are always exact; the
#: list is for an operator following one delivery, not a complete index.
_AUDITED_TRIGGER_IDS = 20


@dataclass(frozen=True)
class SharedRoute:
    """The canonical items one member trigger receives from a shared delivery.

    ``expected_config`` and ``expected_connection_id`` are the member's
    configuration and connection as the provider read them when it chose
    ``items``. ``None`` is a member read without a connection, and it is
    compared like any other value. The append is refused when the stored
    configuration, connection, or state differs once the member's row is
    locked. Items chosen under an old filter never reach a trigger whose filter
    changed, and items chosen for one account never reach a trigger rebound to
    another account under the same connection handle.
    """

    trigger_id: UUID
    items: tuple[dict[str, Any], ...]
    expected_config: dict[str, Any]
    expected_connection_id: UUID | None


@dataclass(frozen=True)
class SharedDelivery:
    """A delivery the provider verified for a receiver several triggers share.

    ``receiver`` is the receiver's stable, nonsecret key. It names the
    per-receiver rate-limit budget and appears in the audit row.

    A verification handshake sets ``handshake`` and leaves ``routes`` unset. An
    event delivery sets ``routes``: a callback the route awaits after the
    receiver's budget is charged, with the request's session, to list each
    member trigger and its items. ``response_*`` is the acknowledgment sent
    after the commit, bounded like ``Verified``'s.
    """

    receiver: str
    handshake: str | None = None
    handshake_media_type: str = "text/plain"
    routes: Callable[[AsyncSession], Awaitable[Sequence[SharedRoute]]] | None = None
    response_body: str | None = None
    response_media_type: str = "application/json"
    response_status: int = 202


@dataclass(frozen=True)
class SharedFanOut:
    """What one verified shared delivery did."""

    #: Members that took at least one item. A redelivery still matches; the
    #: ledger's dedupe keys decide whether it created rows.
    matched: tuple[UUID, ...]
    created: int
    #: Members whose row no longer matched the route when it was locked: a
    #: paused or removed trigger, a changed configuration or connection, or a
    #: trigger that does not belong to this provider's push mechanism.
    skipped: tuple[UUID, ...]


def valid_receiver(value: object) -> bool:
    return isinstance(value, str) and _RECEIVER.fullmatch(value) is not None


def validate_routes(routes: Sequence[SharedRoute], *, provider: str) -> None:
    """Reject a malformed route list before any member is written.

    A provider bug must not deliver half a batch, so every route and every item
    is checked first. Raises ``ValueError``.
    """
    seen: set[UUID] = set()
    for route in routes:
        if (
            not isinstance(route, SharedRoute)
            or not isinstance(route.expected_config, dict)
            or not (route.expected_connection_id is None or isinstance(route.expected_connection_id, UUID))
        ):
            msg = "A shared delivery returned an invalid route."
            raise ValueError(msg)
        if route.trigger_id in seen:
            msg = "A shared delivery routed one trigger twice."
            raise ValueError(msg)
        seen.add(route.trigger_id)
        validate_source_items(route.items, provider=provider)


def _is_member(row: Trigger | None, *, provider: str) -> bool:
    """Whether a route may write to this locked trigger at all.

    The provider chose the members, but a delivery verified for one provider
    must never write to another provider's trigger, or to one of its own
    triggers armed on a different mechanism. The same confused-deputy check
    ``intake.resolve_target`` applies to a public id.
    """
    from langflow.services.triggers.providers.registry import get_provider

    extension = get_provider(provider)
    if row is None or extension is None or row.provider != provider:
        return False
    spec = next((spec for spec in extension.kinds if spec.kind == row.kind), None)
    return (
        spec is not None
        and spec.push_mechanism is not None
        and (row.config or {}).get("mechanism_id") == spec.push_mechanism
    )


async def fan_out(session: AsyncSession, *, provider: str, routes: Sequence[SharedRoute]) -> SharedFanOut:
    """Append each member's items in the request's transaction.

    The caller commits once for the whole delivery, so it is durable for every
    matched member or for none, and the acknowledgment is sent only after that
    commit. A member refused while the delivery was in flight is skipped alone.

    There is deliberately no savepoint per member. On SQLite a SAVEPOINT opened
    before the transaction's first write starts the transaction itself, and
    releasing it commits. The first member would then be durable even when a
    later member's write failed and the provider was told to retry.

    Members are locked in trigger id order, whatever order the provider listed
    them in, so two deliveries to one receiver cannot deadlock on each other.
    Each member is checked on its locked row, so a member deleted or rebound
    after the provider read it is skipped, and a live member whose items were
    all duplicates still counts as matched.
    """
    from langflow.services.triggers.locking import lock_trigger
    from langflow.services.triggers.source_delivery import append_and_advance

    matched: list[UUID] = []
    skipped: list[UUID] = []
    created = 0
    for route in sorted(routes, key=lambda route: route.trigger_id):
        if not route.items:
            continue
        row = await lock_trigger(session, route.trigger_id)
        if row is None or not _is_member(row, provider=provider) or row.connection_id != route.expected_connection_id:
            skipped.append(route.trigger_id)
            continue
        try:
            created += await append_and_advance(
                session,
                trigger_id=route.trigger_id,
                items=list(route.items),
                cursor=None,
                expected_config=route.expected_config,
            )
        except RuntimeError:
            # append_and_advance refuses a row whose configuration or state
            # changed after the provider read it, and it does so before it
            # writes anything, so the skipped member leaves nothing to undo.
            # Paused, removed, and reconfigured members stop receiving at once;
            # the others still do.
            skipped.append(route.trigger_id)
            await logger.adebug("Trigger %s: shared delivery skipped a member that changed", route.trigger_id)
            continue
        matched.append(route.trigger_id)
    return SharedFanOut(matched=tuple(matched), created=created, skipped=tuple(skipped))


async def audit_delivery(
    *,
    accepted: bool,
    provider: str,
    public_id: str,
    receiver: str | None = None,
    reason: str | None = None,
    fanout: SharedFanOut | None = None,
) -> None:
    """One audit row per delivery to a shared receiver.

    Like the Slack app route, the row names the receiver rather than one
    trigger, with the members it reached listed in ``details``.
    """
    from langflow.services.authorization.audit import audit_decision

    details: dict[str, Any] = {
        "provider": provider,
        # The public id is the address being probed, not a secret.
        "public_id": public_id,
        "receiver": receiver,
        "reason": reason,
    }
    if fanout is not None:
        details.update(
            {
                "matched": len(fanout.matched),
                "created": fanout.created,
                "skipped": len(fanout.skipped),
                "trigger_ids": [str(trigger_id) for trigger_id in fanout.matched[:_AUDITED_TRIGGER_IDS]],
                "skipped_trigger_ids": [str(trigger_id) for trigger_id in fanout.skipped[:_AUDITED_TRIGGER_IDS]],
            }
        )
    try:
        await audit_decision(
            user_id=None,
            action=AUDIT_INGRESS_ACCEPT if accepted else AUDIT_INGRESS_REJECT,
            obj=f"trigger_ingress:{provider}",
            result="allow" if accepted else "deny",
            details=details,
        )
    except Exception:  # noqa: BLE001 - an audit failure must not turn a durable delivery into a retry
        await logger.aexception("Could not audit a shared %s delivery", provider)
