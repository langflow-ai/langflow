"""Trigger persistence and lifecycle.

The trigger *row* is authoritative for state, binding, pinning, and identity.
The canvas node is authoritative only for the trigger's own configuration
fields, which reconciliation copies into ``config`` on every flow save (TRG-2's
schedule reconciler). That split is what lets a pinned trigger keep firing the
pinned version while its cron expression still tracks the canvas.

Authorization is deliberately NOT here: triggers ride the flow resource, and the
API layer holds the ``ensure_flow_permission`` calls so every guard is visible
next to the route it protects.
"""

from __future__ import annotations

import secrets
from copy import deepcopy
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlmodel import col, select

from langflow.services.base import Service
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.flow_version.exceptions import FlowVersionNotFoundError
from langflow.services.database.models.flow_version.model import FlowVersion
from langflow.services.database.models.trigger.model import Trigger
from langflow.services.database.models.trigger.schemas import (
    TriggerCreate,
    TriggerState,
    TriggerUpdate,
)
from langflow.services.triggers.cleanup import delete_triggers
from langflow.services.triggers.constants import (
    SLACK_TRIGGER_KINDS,
)
from langflow.services.triggers.error_codes import CodedTriggerError, TriggerErrorCode
from langflow.services.triggers.errors import TriggerNotFoundError
from langflow.services.triggers.locking import lock_trigger, lock_trigger_for_admission
from langflow.services.triggers.ownership import require_owned_connection
from langflow.services.triggers.providers.registry import canvas_only_kinds, push_mechanisms, source_kinds
from langflow.services.triggers.reconciliation import (
    NODE_REMOVED_ERROR,
    apply_config_verdict,
    schedule_pick_error,
    sync_display_name,
    trigger_node_on_canvas,
    validate_single_trigger_per_flow,
)
from langflow.services.triggers.schedule_config import (
    InvalidScheduleError,
    RunAtPassedError,
    has_timing,
    run_at_instant,
    schedule_timing_changed,
    validate_schedule_config,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.services.triggers.policy import TriggerPolicyContext

#: Bytes of entropy behind a trigger's public ingress address. The address is
#: unauthenticated and guessable-by-brute-force is the failure to avoid, so it
#: is a random 256-bit value rendered URL-safe, not a sequence or a UUID.
_PUBLIC_ID_BYTES = 24
_SIGNING_SECRET_BYTES = 32


def mint_public_id() -> str:
    """An opaque, URL-safe ingress address for one trigger."""
    return secrets.token_urlsafe(_PUBLIC_ID_BYTES)


def mint_signing_secret() -> str:
    """A shared secret for the generic HMAC verifier."""
    return secrets.token_urlsafe(_SIGNING_SECRET_BYTES)


#: Only these states are re-armable by ``enable``. ``dead`` is terminal: a dead
#: trigger is re-created, not resurrected, so the audit trail stays truthful.
_ENABLEABLE_STATES = frozenset(
    {
        TriggerState.PENDING.value,
        TriggerState.ACTIVE.value,
        TriggerState.PAUSED.value,
        TriggerState.ERROR.value,
        TriggerState.EXPIRED.value,
        TriggerState.NEEDS_RECONNECT.value,
    }
)


def _reject_mechanism(config: dict | None) -> None:
    """``config.mechanism_id`` is derived by the server, never chosen by a client.

    It decides which transport and which verifier a trigger is armed against, so
    accepting it from a request would let a caller point a trigger at a
    mechanism its connection cannot prove.
    """
    if config and "mechanism_id" in config:
        msg = "mechanism_id is derived from the trigger's connection and cannot be set."
        raise ValueError(msg)


def _check_schedule_can_arm(
    row: Trigger, flow_data: dict[str, Any] | None, *, now: datetime | None = None
) -> dict[str, Any]:
    """Return the validated schedule or explain why it cannot fire."""
    try:
        config = validate_schedule_config(row.config or {})
    except InvalidScheduleError as exc:
        # An unusable pick blanks the timing, and the user cannot see the cron
        # field: refuse with the picker's reason. Pausing clears the reason the
        # reconciler kept, so ask the saved node first.
        reason = schedule_pick_error(row, flow_data) or row.last_error
        if reason and not has_timing(row.config or {}):
            raise InvalidScheduleError(reason) from exc
        raise
    if "run_at" in config and run_at_instant(config) <= (now or datetime.now(timezone.utc)):
        msg = "The date and time to run at has already passed. Pick a later one."
        raise RunAtPassedError(msg)
    return config


async def _arm_slack(session: AsyncSession, row: Trigger, *, connection_ids: frozenset[UUID]) -> None:
    """Re-check a Slack trigger's filters, re-derive its connection and transport, and check it may run unattended.

    Re-derived rather than trusted: the connection can change between the save
    that recorded it and this enable (reinstalled, swapped for an app-level
    token, its background-runs consent withdrawn). The filters are re-checked
    too: a save that refused them stored them as entered, and arming those
    would leave an ``active`` trigger that can never match. Raises a
    ``ValueError`` with the owner-facing reason, which the route answers with 409.
    """
    from langflow.services.connection.oauth.config import deployment_context
    from langflow.services.triggers.providers.slack.arming import (
        bind_connection,
        check_ready_to_arm,
        resolve_arming,
    )
    from langflow.services.triggers.providers.slack.config import normalize_slack_config

    config = normalize_slack_config(row.kind, row.config or {})
    arming = await resolve_arming(session, owner_id=row.user_id, config=config, context=deployment_context())
    if arming.connection_id not in connection_ids:
        msg = "The source connection changed while enabling. Try again."
        raise ValueError(msg)
    await check_ready_to_arm(session, kind=row.kind, config=config, arming=arming)
    moved = bind_connection(row, arming.connection_id)
    if moved or config.get("mechanism_id") != arming.mechanism_id:
        row.config = {**config, "mechanism_id": arming.mechanism_id}
        session.add(row)


_run_user_resolver: Callable[..., Awaitable[UUID | None]] | None = None


def register_trigger_run_user_resolver(resolver: Callable[..., Awaitable[UUID | None]] | None) -> None:
    """Let an extension pick who runs a trigger's flow (never registered: the trigger owner runs it)."""
    global _run_user_resolver  # noqa: PLW0603 - explicit process-wide extension registration
    _run_user_resolver = resolver


class TriggerService(Service):
    """Data access for the ``trigger`` table."""

    name = "triggers_service"

    def __init__(self) -> None:
        self.set_ready()

    async def resolve_run_user_id(self, session: AsyncSession, *, flow_id: UUID, trigger_owner_id: UUID) -> UUID | None:
        """Return the user who will own the background job. OSS uses the trigger owner.

        A resolver registered with ``register_trigger_run_user_resolver`` (or an
        override) can look up the flow's deployment binding using the supplied
        session. Return None to refuse a run, or raise to retry a failed lookup.
        This hook applies only to flow execution. Source connections belong to
        the trigger owner.
        """
        if _run_user_resolver is not None:
            runner = await _run_user_resolver(session, flow_id=flow_id, trigger_owner_id=trigger_owner_id)
            return runner if isinstance(runner, UUID) else None
        return trigger_owner_id

    async def authorize_trigger(self, *, context: TriggerPolicyContext) -> None:
        """Enterprise approval/quota hook; OSS adds no restrictions.

        Raise TriggerPolicyError to refuse. Discovery is read-only. Dispatch
        retries carry one stable event id for idempotent quota checks. The
        shared provider/kind ceiling runs first and cannot be widened here.
        """
        _ = context

    async def get(self, session: AsyncSession, trigger_id: UUID) -> Trigger:
        row = await session.get(Trigger, trigger_id)
        if row is None:
            raise TriggerNotFoundError(str(trigger_id))
        return row

    async def list_for_flows(
        self,
        session: AsyncSession,
        *,
        flow_ids: list[UUID],
        limit: int = 100,
        offset: int = 0,
        provider: str | None = None,
        state: TriggerState | None = None,
    ) -> list[Trigger]:
        """List triggers on the given flows, newest first.

        An empty ``flow_ids`` returns an empty list without touching the
        database: a caller with no visible flows must not fall through to an
        unfiltered scan.
        """
        if not flow_ids:
            return []
        statement = (
            select(Trigger)
            .where(col(Trigger.flow_id).in_(flow_ids))
            .order_by(col(Trigger.created_at).desc(), col(Trigger.id).desc())
            .offset(offset)
            .limit(limit)
        )
        if provider is not None:
            statement = statement.where(Trigger.provider == provider)
        if state is not None:
            statement = statement.where(Trigger.state == state.value)
        return list((await session.exec(statement)).all())

    async def list_active(self, session: AsyncSession, *, kind: str | None = None) -> list[Trigger]:
        """Every armed trigger, optionally narrowed to one kind.

        Used by the schedule tick producer; kept here so the dispatcher never
        writes its own trigger queries.
        """
        statement = select(Trigger).where(Trigger.state == TriggerState.ACTIVE.value)
        if kind is not None:
            statement = statement.where(Trigger.kind == kind)
        return list((await session.exec(statement)).all())

    async def get_by_node(self, session: AsyncSession, *, flow_id: UUID, node_id: str) -> Trigger | None:
        statement = select(Trigger).where(Trigger.flow_id == flow_id, Trigger.node_id == node_id)
        return (await session.exec(statement)).first()

    async def create(self, session: AsyncSession, *, payload: TriggerCreate, owner_id: UUID) -> Trigger:
        if payload.kind in canvas_only_kinds():
            msg = f"A {payload.kind!r} trigger is created by adding its component to the flow, not through this API."
            raise ValueError(msg)
        if payload.state is TriggerState.ACTIVE:
            from langflow.services.triggers.policy import (
                TriggerPolicyContext,
                TriggerPolicyPurpose,
                require_trigger_allowed,
            )

            await require_trigger_allowed(
                TriggerPolicyContext(
                    user_id=owner_id, flow_id=payload.flow_id, kind=payload.kind, purpose=TriggerPolicyPurpose.ENABLE
                ),
                service=self,
            )
            await self._validate_saved_canvas(session, payload.flow_id)
        _reject_mechanism(payload.config)
        await self._validate_flow_version(session, flow_id=payload.flow_id, flow_version_id=payload.flow_version_id)
        if payload.connection_id is not None:
            await require_owned_connection(session, connection_id=payload.connection_id, owner_id=owner_id)
        config = payload.config
        if payload.kind == "schedule" and (config or payload.state is TriggerState.ACTIVE):
            config = validate_schedule_config(config)
        row = Trigger(
            flow_id=payload.flow_id,
            user_id=owner_id,
            name=payload.name,
            kind=payload.kind,
            provider=payload.provider,
            node_id=payload.node_id,
            connection_id=payload.connection_id,
            config=config,
            provider_state={},
            state=payload.state.value,
            binding_target=payload.binding_target.value,
            deployment_id=payload.deployment_id,
            flow_version_id=payload.flow_version_id,
            session_policy=payload.session_policy.value,
            concurrency_limit=payload.concurrency_limit,
            max_attempts=payload.max_attempts,
        )
        session.add(row)
        await session.flush()
        await session.refresh(row)
        return row

    async def update(self, session: AsyncSession, *, row: Trigger, payload: TriggerUpdate) -> Trigger:
        """Apply a partial update. Unset fields are left alone.

        ``exclude_unset`` (not ``exclude_none``) is the whole point: it is how a
        caller clears ``connection_id`` or unpins ``flow_version_id`` by sending
        an explicit null, without every other omitted field being nulled too.
        """
        changes = payload.model_dump(exclude_unset=True)
        if (row.kind in canvas_only_kinds() or "." in row.kind) and ({"config", "connection_id"} & changes.keys()):
            msg = "This trigger's configuration and connection are set on its component in the flow."
            raise ValueError(msg)
        if "config" in changes:
            _reject_mechanism(changes["config"])
        if changes.get("connection_id") is not None:
            await require_owned_connection(session, connection_id=changes["connection_id"], owner_id=row.user_id)
        if "flow_version_id" in changes:
            await self._validate_flow_version(session, flow_id=row.flow_id, flow_version_id=payload.flow_version_id)
        if "config" in changes and row.kind == "schedule":
            changes["config"] = validate_schedule_config(changes["config"])
            if row.state == TriggerState.ERROR.value:
                await self._validate_saved_canvas(session, row.flow_id)
            if schedule_timing_changed(row.config or {}, changes["config"]):
                row.next_fire_at = None
            # A schedule that validates clears the error a broken one left.
            apply_config_verdict(row, None)
        if "config" in changes and "name" not in changes:
            sync_display_name(row, changes["config"])
        for field, value in changes.items():
            setattr(row, field, value.value if hasattr(value, "value") else value)
        row.updated_at = datetime.now(timezone.utc)
        session.add(row)
        await session.flush()
        await session.refresh(row)
        return row

    async def set_state(self, session: AsyncSession, *, row: Trigger, state: TriggerState) -> Trigger:
        row.state = state.value
        # The removal reason is reconciliation's: only the save that brings the
        # node back clears it, so pausing again cannot be a way around it.
        if state is not TriggerState.ERROR and row.last_error != NODE_REMOVED_ERROR:
            row.last_error = None
        row.updated_at = datetime.now(timezone.utc)
        session.add(row)
        await session.flush()
        await session.refresh(row)
        return row

    async def enable(self, session: AsyncSession, *, row: Trigger) -> Trigger:
        row, connection_ids = await lock_trigger_for_admission(session, row.id)
        if row is None:
            msg = "The trigger no longer exists."
            raise ValueError(msg)
        if row.state not in _ENABLEABLE_STATES:
            msg = f"Trigger in state {row.state!r} cannot be enabled."
            raise ValueError(msg)
        from langflow.services.triggers.policy import (
            TriggerPolicyContext,
            TriggerPolicyPurpose,
            require_trigger_allowed,
        )

        await require_trigger_allowed(
            TriggerPolicyContext(
                user_id=row.user_id, flow_id=row.flow_id, kind=row.kind, purpose=TriggerPolicyPurpose.ENABLE
            ),
            service=self,
        )
        # Turning on a trigger a builder armed only to listen for a sample makes
        # it the owner's: its window stops holding it and later events run.
        from langflow.services.triggers.capture import promote_to_observe

        await promote_to_observe(session, trigger_id=row.id)
        flow = await self._validate_saved_canvas(session, row.flow_id)
        # Arming a trigger whose node is gone runs a flow with no trigger in it,
        # so every event fails. Removing a node pauses its trigger, so only a
        # paused one can have lost it; ask its saved canvas, reloaded under the
        # lock, too: a row paused before the removal reason existed lacks it.
        if row.last_error == NODE_REMOVED_ERROR or (
            row.state == TriggerState.PAUSED.value and not trigger_node_on_canvas(row, flow.data if flow else None)
        ):
            msg = "The trigger node was removed from the flow. Add it back to resume the trigger."
            raise CodedTriggerError(TriggerErrorCode.NODE_REMOVED, msg)
        if "." in row.kind and row.kind not in source_kinds() | SLACK_TRIGGER_KINDS:
            msg = "This trigger provider is unavailable. Install its integration bundle before enabling it."
            raise ValueError(msg)
        next_fire_at = None
        if row.kind == "schedule":
            from langflow.services.triggers.scheduler import schedule_clock

            # The deadline can pass between validation and arming. Use one instant for both.
            now = datetime.now(timezone.utc)
            config = _check_schedule_can_arm(row, flow.data if flow else None, now=now)
            if row.state != TriggerState.ACTIVE.value:
                next_fire_at = schedule_clock(config).next_after(now)
        if row.kind in SLACK_TRIGGER_KINDS:
            await _arm_slack(session, row, connection_ids=connection_ids)
        if row.kind in source_kinds():
            from langflow.services.triggers.source_arming import (
                check_ready,
                normalize_source_config,
                require_stored_credential,
                resolve_arming,
            )

            config = normalize_source_config(row.kind, row.config or {})
            arming = await resolve_arming(session, kind=row.kind, owner_id=row.user_id, config=config)
            if arming.connection_id not in connection_ids:
                msg = "The source connection changed while enabling. Try again."
                raise ValueError(msg)
            await check_ready(session, kind=row.kind, arming=arming, config=config)
            # Before any provider admission: an account nobody verified must
            # not take a receiver reservation its real owner then cannot get.
            await require_stored_credential(session, kind=row.kind, arming=arming)
            changed = (
                row.connection_id != arming.connection_id
                or (row.config or {}).get("mechanism_id") != arming.mechanism_id
            )
            if (
                row.state == TriggerState.ACTIVE.value
                and not changed
                and row.config == {**config, "mechanism_id": arming.mechanism_id}
                and arming.mechanism_id in push_mechanisms()
            ):
                return row
            row.connection_id = arming.connection_id
            row.config = {**config, "mechanism_id": arming.mechanism_id}
            if changed:
                row.provider_state = {}
            from langflow.services.triggers.providers.registry import get_provider

            extension = get_provider(row.provider or "")
            if extension is not None:
                if arming.mechanism_id in push_mechanisms():
                    if not row.public_id:
                        row.public_id = mint_public_id()
                    if not row.signing_secret_encrypted:
                        from langflow.services.auth.utils import encrypt_api_key

                        row.signing_secret_encrypted = encrypt_api_key(mint_signing_secret())
                if extension.prepare is not None:
                    await extension.prepare(session, row)
            if arming.mechanism_id in push_mechanisms() or (extension is not None and extension.validate_source):
                if not row.public_id:
                    row.public_id = mint_public_id()
                # The route commits this intent before any provider I/O. The
                # initializer then persists each recoverable stage separately.
                return await self.set_state(session, row=row, state=TriggerState.PENDING)
            session.add(row)
        # Re-arming starts from now rather than replaying paused ticks. An
        # idempotent enable on an active trigger must preserve its due tick.
        if row.state != TriggerState.ACTIVE.value:
            row.next_fire_at = next_fire_at
        return await self.set_state(session, row=row, state=TriggerState.ACTIVE)

    async def enable_and_activate(self, session: AsyncSession, *, row: Trigger) -> Trigger:
        """Enable ``row`` and, for a push source, finish its provider activation.

        A Microsoft or Google push source is left ``pending`` by :meth:`enable`;
        the intent is committed before any provider I/O, then the initializer
        subscribes and moves it to ``active`` (or records why it could not).
        This commits ``session``. Raises ``ValueError`` with an owner-facing
        reason when the trigger cannot be enabled.
        """
        from langflow.services.triggers.source_errors import SourceConfigurationError

        identifier = row.id
        observed = (row.user_id, row.flow_id, row.provider, row.kind, deepcopy(row.config), row.state)
        if row.provider == "whatsapp" and row.state in _ENABLEABLE_STATES:
            from langflow.services.triggers.providers.whatsapp.lifecycle import finish_pending_cleanup

            # Provider cleanup uses independent leased transactions, like activation.
            await session.commit()
            await finish_pending_cleanup(identifier)
        try:
            return await self.activate_push_source(session, row=await self.enable(session, row=row))
        except SourceConfigurationError as exc:
            if observed[2] != "whatsapp":
                raise
            await session.rollback()
            current = await lock_trigger(session, identifier)
            if (
                current is not None
                and (current.user_id, current.flow_id, current.provider, current.kind, current.config, current.state)
                == observed
            ):
                current.state = TriggerState.ERROR.value
                current.last_error = (
                    f"Source activation failed: {str(exc).removesuffix('.')}. Enable the trigger to retry."
                )
                current.updated_at = datetime.now(timezone.utc)
                session.add(current)
                await session.commit()
            raise

    async def activate_push_source(self, session: AsyncSession, *, row: Trigger) -> Trigger:
        """Finish a push source's activation after :meth:`enable`; any other trigger is returned as is.

        Commits ``session`` first, so callers must not hold a savepoint open
        across this call.
        """
        from langflow.services.triggers.providers.registry import get_provider

        extension = get_provider(row.provider or "")
        if (
            row.state != TriggerState.PENDING.value
            or row.kind not in source_kinds()
            or (
                (row.config or {}).get("mechanism_id") not in push_mechanisms()
                and (extension is None or extension.validate_source is None)
            )
        ):
            return row
        from langflow.services.triggers.source_runtime import initialize_source

        await session.commit()
        await initialize_source(row.id)
        await session.refresh(row)
        return row

    async def admin_pause(self, session: AsyncSession, *, row: Trigger) -> Trigger:
        """Pause ``row`` on an operator's behalf, exactly as :meth:`disable` would, and say so.

        The marker is what lets the owner see that an administrator paused it,
        and what an operator's bulk resume re-arms; a pause the owner chose is
        never resumed by the operator.
        """
        paused = await self.disable(session, row=row)
        paused.admin_paused_at = datetime.now(timezone.utc)
        session.add(paused)
        await session.flush()
        await session.refresh(paused)
        return paused

    async def disable(self, session: AsyncSession, *, row: Trigger) -> Trigger:
        row = await self._lock_for_mutation(session, row=row)
        if row.state == TriggerState.DEAD.value:
            msg = "A dead trigger cannot be disabled."
            raise ValueError(msg)
        # Retire the provider-side subscription with the trigger. A paused
        # trigger whose subscription is still live keeps costing the provider's
        # per-tenant quota and keeps delivering notifications this instance will
        # only reject.
        from langflow.services.triggers.subscriptions import revoke_for_trigger

        await revoke_for_trigger(session, trigger_id=row.id)
        # A pause asked for here is the caller's own, even on a trigger an
        # operator already paused: the operator's bulk resume must then leave it.
        row.admin_paused_at = None
        return await self.set_state(session, row=row, state=TriggerState.PAUSED)

    @staticmethod
    async def _validate_saved_canvas(session: AsyncSession, flow_id: UUID) -> Flow | None:
        flow = await session.get(Flow, flow_id, populate_existing=True)
        validate_single_trigger_per_flow(flow.data if flow is not None else None)
        return flow

    @staticmethod
    async def _lock_for_mutation(session: AsyncSession, *, row: Trigger) -> Trigger:
        current = await lock_trigger(session, row.id)
        if current is None:
            msg = "The trigger no longer exists."
            raise ValueError(msg)
        return current

    async def pin(self, session: AsyncSession, *, row: Trigger, flow_version_id: UUID | None) -> Trigger:
        """Pin the trigger to a flow version, or unpin with ``None``."""
        await self._validate_flow_version(session, flow_id=row.flow_id, flow_version_id=flow_version_id)
        row.flow_version_id = flow_version_id
        row.updated_at = datetime.now(timezone.utc)
        session.add(row)
        await session.flush()
        await session.refresh(row)
        return row

    async def rotate_signing_secret(self, session: AsyncSession, *, row: Trigger) -> str:
        """Mint (or replace) the trigger's ingress address and signing secret.

        The address is minted once and kept: rotating a leaked secret must not
        force every caller to be reconfigured with a new URL. The secret is
        replaced outright, with no grace window, because a secret is rotated
        precisely when the old one must stop working.

        Returns the plaintext secret. It is the only time it exists outside the
        caller's own storage - the row keeps it encrypted, and nothing reads it
        back except the ingress verifier.
        """
        from langflow.services.auth.utils import encrypt_api_key

        if not row.public_id:
            row.public_id = mint_public_id()
        secret = mint_signing_secret()
        row.signing_secret_encrypted = encrypt_api_key(secret)
        row.updated_at = datetime.now(timezone.utc)
        session.add(row)
        await session.flush()
        await session.refresh(row)
        return secret

    async def delete(self, session: AsyncSession, *, row: Trigger) -> None:
        await delete_triggers(session, trigger_ids=[row.id])
        await session.flush()

    @staticmethod
    async def _validate_flow_version(session: AsyncSession, *, flow_id: UUID, flow_version_id: UUID | None) -> None:
        if flow_version_id is None:
            return
        version = (await session.exec(select(FlowVersion).where(FlowVersion.id == flow_version_id))).first()
        if version is None or version.flow_id != flow_id:
            msg = "Flow version not found for this trigger's flow."
            raise FlowVersionNotFoundError(msg)
        if version.data is None:
            msg = "A trigger cannot pin a flow version without flow data."
            raise ValueError(msg)

    async def record_error(self, session: AsyncSession, *, row: Trigger, message: str) -> Trigger:
        row.last_error = message
        row.state = TriggerState.ERROR.value
        row.updated_at = datetime.now(timezone.utc)
        session.add(row)
        await session.flush()
        return row

    @staticmethod
    async def get_flow(session: AsyncSession, flow_id: UUID) -> Flow | None:
        return await session.get(Flow, flow_id)
