"""Keep trigger rows in step with the trigger nodes on a flow's canvas.

The split this module enforces:

* the **canvas node** is authoritative for the trigger's *configuration* — the
  cron expression, the timezone, the catch-up policy;
* the **trigger row** is authoritative for everything else — armed state, the
  pinned version, the binding, the connection, the ledger it owns.

So a save copies configuration onto the row and never arms, pauses, or moves a
pin. Editing a schedule takes effect at the next tick; it does not silently
re-arm a trigger the owner paused.

The one state a save does touch is the configuration's validity verdict, and it
touches it symmetrically (see :func:`apply_config_verdict`): a broken schedule,
or a Slack trigger whose connection can no longer be armed, takes an armed
trigger out of service, and fixing it puts the trigger back.

Provider triggers (Slack) additionally get their ``provider``, their
``connection_id`` and their ``config.mechanism_id`` from the save: the node
names a connection by its portable handle, and which Slack transport the trigger
runs on follows from what that handle resolves to for the flow owner
(``providers/slack/arming.py``). Nothing is decrypted to decide it.

Reconciliation must never fail a save. A flow is the user's document; a trigger
that cannot be reconciled is logged and left alone, exactly as the webhook flag
recompute does today.
"""

from __future__ import annotations

import json
import re
import secrets
from typing import TYPE_CHECKING, Any

from croniter import croniter
from lfx.log.logger import logger
from sqlalchemy.exc import DBAPIError

from langflow.services.database.models.flow.utils import is_signed_webhook
from langflow.services.database.models.trigger.model import Trigger
from langflow.services.database.models.trigger.schemas import TriggerSessionPolicy, TriggerState
from langflow.services.triggers.constants import (
    GOOGLE_SOURCE_KINDS,
    KIND_INBOUND_WEBHOOK,
    KIND_SLACK_MESSAGE,
    KIND_SLACK_REACTION,
    MICROSOFT_SOURCE_KINDS,
    POLICY_BLOCKED_ERROR,
    PROVIDER_SLACK,
    SLACK_TRIGGER_KINDS,
)
from langflow.services.triggers.error_codes import (
    GROUPED_TRIGGER_ERROR,
    MULTIPLE_TRIGGERS_ERROR,
    NODE_REMOVED_ERROR,
    SOURCE_SETTINGS_CHANGED_ERROR,
    CodedTriggerError,
    TriggerErrorCode,
)
from langflow.services.triggers.locking import lock_trigger
from langflow.services.triggers.providers.registry import component_kind, get_kind, source_kinds
from langflow.services.triggers.schedule_config import (
    InvalidScheduleError,
    schedule_summary,
    schedule_timing_changed,
    validate_schedule_config,
)

if TYPE_CHECKING:
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession

#: Component type -> trigger kind, for the core trigger components.
TRIGGER_COMPONENT_KINDS: dict[str, str] = {
    "InboundWebhookTrigger": "inbound_webhook",
    "ScheduleTrigger": "schedule",
}

#: ``(bundle, component class)`` -> trigger kind, for provider trigger
#: components shipped in a bundle. A bundle node is saved as
#: ``ext:<bundle>:<Class>@<slot>``; the bundle is part of the key so a class
#: of the same name in another bundle is never taken for these.
BUNDLE_TRIGGER_COMPONENT_KINDS: dict[tuple[str, str], str] = {
    ("slack", "SlackOnMessageTriggerComponent"): KIND_SLACK_MESSAGE,
    ("slack", "SlackOnReactionTriggerComponent"): KIND_SLACK_REACTION,
    ("microsoft", "MicrosoftOnMailTriggerComponent"): "microsoft.mail",
    ("microsoft", "MicrosoftOnCalendarTriggerComponent"): "microsoft.calendar",
    ("microsoft", "MicrosoftOnFileTriggerComponent"): "microsoft.file",
    ("google", "GoogleOnCalendarTriggerComponent"): "google.calendar",
    ("google", "GoogleOnDriveTriggerComponent"): "google.drive",
    ("google", "GoogleOnGmailTriggerComponent"): "google.gmail",
}

_BUNDLE_NODE_TYPE = re.compile(
    r"^ext:(?P<bundle>[a-z0-9][a-z0-9_-]*):(?P<cls>[A-Za-z_][A-Za-z0-9_]*)@(official|extra)$"
)

#: Display names for provider kinds; core kinds derive theirs from the kind.
_KIND_DISPLAY_NAMES = {
    KIND_INBOUND_WEBHOOK: "Webhook",
    KIND_SLACK_MESSAGE: "Slack: On Message",
    KIND_SLACK_REACTION: "Slack: On Reaction",
}
_KIND_DISPLAY_NAMES.update(
    {
        "microsoft.mail": "Outlook: On Message",
        "microsoft.calendar": "Outlook: On Calendar Event",
        "microsoft.file": "OneDrive or SharePoint: On File",
        "google.calendar": "Google Calendar: On Event",
        "google.drive": "Google Drive: On File",
        "google.gmail": "Gmail: On Message",
    }
)

_SLACK_MESSAGE_FIELDS = (
    "connection",
    "channels",
    "conversation_types",
    "mentions_only",
    "include_thread_replies",
    "include_bot_messages",
    "include_edits",
)
_SLACK_REACTION_FIELDS = ("connection", "channels", "emoji", "reaction_events")

#: Trigger kind -> the node template fields that make up its stored config.
#: Field name on the node, key on the row, and the fallback when unset.
_CONFIG_FIELDS: dict[str, tuple[tuple[str, str, Any], ...]] = {
    "schedule": (
        ("cron_expression", "cron", ""),
        ("timezone", "timezone", "UTC"),
        ("catchup_policy", "catchup_policy", "coalesce"),
        ("share_session", "share_session", False),
    ),
    # The URL and the signing secret are NOT here: they are minted by the server
    # on the trigger row, so a flow export carries the webhook's shape without
    # carrying its credential.
    "inbound_webhook": (
        ("payload_schema", "payload_schema", ""),
        ("share_session", "share_session", False),
    ),
    # Defaults are ``None`` so the Slack normalizer, not this table, owns them.
    KIND_SLACK_MESSAGE: tuple((field, field, None) for field in _SLACK_MESSAGE_FIELDS),
    KIND_SLACK_REACTION: tuple((field, field, None) for field in _SLACK_REACTION_FIELDS),
    **{
        kind: tuple(
            (field, field, None)
            for field in (
                "connection",
                "calendar_id",
                "site_id",
                "pubsub_topic",
                "pubsub_service_account",
                "delivery_mode",
            )
        )
        for kind in MICROSOFT_SOURCE_KINDS | GOOGLE_SOURCE_KINDS
    },
}


class InvalidWebhookConfigError(ValueError):
    """The inbound webhook node cannot be reconciled as configured."""


def normalize_webhook_config(config: dict[str, Any]) -> dict[str, Any]:
    """Turn the node's fields into the stored config for an inbound webhook.

    The node carries the schema as text (it is edited in a textarea); the row
    carries it as a JSON object or not at all. Normalizing on save rather than
    on delivery means a malformed schema is a save-time message next to the node
    instead of a rejection the caller sees weeks later.
    """
    normalized: dict[str, Any] = {"share_session": bool(config.get("share_session"))}
    raw = config.get("payload_schema")
    if isinstance(raw, dict):
        normalized["payload_schema"] = raw
        return normalized
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return normalized
    if not isinstance(raw, str):
        msg = "The payload schema must be a JSON object, or empty to accept any body."
        raise InvalidWebhookConfigError(msg)
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        msg = "The payload schema must be valid JSON, or empty to accept any body."
        raise InvalidWebhookConfigError(msg) from exc
    if not isinstance(parsed, dict):
        msg = "The payload schema must be a JSON object."
        raise InvalidWebhookConfigError(msg)
    normalized["payload_schema"] = parsed
    return normalized


#: States whose ``last_error`` a schedule verdict owns. The provider states and
#: the terminal ``dead`` state carry reasons that a schedule edit cannot fix.
_VERDICT_STATES = frozenset(
    {
        TriggerState.PENDING.value,
        TriggerState.ACTIVE.value,
        TriggerState.PAUSED.value,
        TriggerState.ERROR.value,
    }
)


def trigger_node_on_canvas(row: Trigger, flow_data: dict[str, Any] | None) -> bool:
    """Whether ``row``'s node is on ``flow_data``'s canvas; a trigger made without a node always is."""
    if row.node_id is None:
        return True
    for node in (flow_data or {}).get("nodes", []) or []:
        if node.get("id") == row.node_id:
            # Switching signing off keeps the same canvas ID but removes the trigger.
            data = node.get("data") or {}
            return data.get("type") != "Webhook" or is_signed_webhook(data)
    return False


def apply_config_verdict(row: Trigger, error: str | None) -> bool:
    """Record whether ``row``'s configuration validates. Returns whether the row changed.

    An invalid configuration - a broken schedule, a Slack trigger whose
    connection can no longer be armed - takes an armed trigger out of service
    (``active`` to ``error``) and says why; a pending or paused trigger keeps
    its state and carries the reason. A configuration that validates undoes
    exactly that: the stale reason is cleared and an ``error`` row goes back to
    ``active``.

    Going back to ``active`` is not arming on the owner's behalf. A row only
    reaches ``error`` from ``active``, here or in the loop that serves it (which
    reads only active rows), so the owner armed it and the system took it out.
    Like ``enable``, re-arming starts from now: schedule ticks missed while it
    was broken are not replayed.
    """
    before = (row.state, row.last_error, row.next_fire_at)
    if error is not None:
        row.last_error = error
        if row.state == TriggerState.ACTIVE.value:
            row.state = TriggerState.ERROR.value
    else:
        if row.state == TriggerState.ERROR.value:
            row.state = TriggerState.ACTIVE.value
            row.next_fire_at = None
        if row.state in _VERDICT_STATES and row.last_error not in {
            NODE_REMOVED_ERROR,
            POLICY_BLOCKED_ERROR,
        }:
            row.last_error = None
    return (row.state, row.last_error, row.next_fire_at) != before


#: Config key carrying an unusable pick's message from the node scan to the verdict.
SCHEDULE_PICK_ERROR = "schedule_error"


def _template_value(node_data: dict[str, Any], field: str, default: Any) -> Any:
    template = node_data.get("node", {}).get("template", {})
    entry = template.get(field)
    if not isinstance(entry, dict):
        return default
    value = entry.get("value")
    return default if value is None else value


def find_trigger_nodes(flow_data: dict[str, Any] | None) -> list[tuple[str, str, dict[str, Any]]]:
    """Return ``(node_id, kind, config)`` for every trigger node on the canvas."""
    if not flow_data:
        return []
    found: list[tuple[str, str, dict[str, Any]]] = []
    for node in flow_data.get("nodes", []) or []:
        node_data = node.get("data") or {}
        kind = _node_kind(node_data)
        if kind is None:
            continue
        node_id = node.get("id")
        if not isinstance(node_id, str) or not node_id:
            continue
        extension = get_kind(kind)
        fields = (
            tuple((field, field, None) for field in extension.config_fields)
            if extension is not None
            else _CONFIG_FIELDS.get(kind, ())
        )
        config = {key: _template_value(node_data, field, default) for field, key, default in fields}
        if kind == "schedule":
            _apply_schedule_pick(node_data, config)
        found.append((node_id, kind, config))
    return found


def schedule_pick_error(row: Trigger, flow_data: dict[str, Any] | None) -> str | None:
    """The picker's message for ``row``'s node on ``flow_data``, or None when its pick is usable."""
    nodes = (flow_data or {}).get("nodes") or []
    node = next((n for n in nodes if isinstance(n, dict) and n.get("id") == row.node_id), None)
    node_data = node.get("data") if node is not None else None
    if (
        not isinstance(node_data, dict)
        or not isinstance(node_data.get("node"), dict)
        or not isinstance(node_data["node"].get("template", {}), dict)
        or _node_kind(node_data) != "schedule"
    ):
        return None
    config: dict[str, Any] = {"cron": _template_value(node_data, "cron_expression", "")}
    _apply_schedule_pick(node_data, config)
    return config.get(SCHEDULE_PICK_ERROR)


def _apply_schedule_pick(node_data: dict[str, Any], config: dict[str, Any]) -> None:
    """Compile the picked schedule into ``config``.

    An unusable pick blanks the cron so the old schedule stops, and keeps the
    picker's message: the cron field is hidden, so a cron error would not say what to fix.
    """
    # Imported here: ``lfx.base.triggers`` loads Component, and this module is
    # reached while ``lfx.inputs`` is still importing (lfx.helpers -> langflow).
    from lfx.base.triggers.schedule import PICKER_FIELDS, ScheduleTriggerError, schedule_timing

    values = {name: _template_value(node_data, name, None) for name in PICKER_FIELDS}
    stored_cron = config.pop("cron")
    try:
        config.update(schedule_timing(values, stored_cron))
    except ScheduleTriggerError as exc:
        config["cron"] = ""
        config[SCHEDULE_PICK_ERROR] = str(exc)


def _node_kind(node_data: dict[str, Any]) -> str | None:
    """Return the trigger kind for the saved node's type and mode."""
    if is_signed_webhook(node_data):
        return KIND_INBOUND_WEBHOOK
    node_type = node_data.get("type")
    if not isinstance(node_type, str):
        return None
    kind = TRIGGER_COMPONENT_KINDS.get(node_type)
    if kind is not None:
        return kind
    match = _BUNDLE_NODE_TYPE.match(node_type)
    if match is None:
        return None
    return BUNDLE_TRIGGER_COMPONENT_KINDS.get((match["bundle"], match["cls"])) or component_kind(
        match["bundle"], match["cls"]
    )


def validate_single_trigger_per_flow(flow_data: dict[str, Any] | None) -> None:
    """Reject extra canvas triggers before saving or enabling the flow."""
    nodes = (flow_data or {}).get("nodes")
    if not isinstance(nodes, list):
        return
    count = 0
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_data = node.get("data")
        if not isinstance(node_data, dict) or _node_kind(node_data) is None:
            continue
        count += 1
        if count > 1:
            raise CodedTriggerError(TriggerErrorCode.MULTIPLE_TRIGGERS, MULTIPLE_TRIGGERS_ERROR)


def _node_data_of(nodes: Any) -> list[dict[str, Any]]:
    """The ``data`` dicts of the well-formed entries in a saved node list."""
    if not isinstance(nodes, list):
        return []
    return [n["data"] for n in nodes if isinstance(n, dict) and isinstance(n.get("data"), dict)]


def _group_nodes(node_data: dict[str, Any]) -> Any:
    """The inner nodes of a group node's saved sub-flow, or None for any other node."""
    component = node_data.get("node")
    flow = component.get("flow") if isinstance(component, dict) else None
    data = flow.get("data") if isinstance(flow, dict) else None
    return data.get("nodes") if isinstance(data, dict) else None


def validate_no_grouped_trigger(flow_data: dict[str, Any] | None) -> None:
    """Reject a trigger inside a group, at any depth: reconciliation reads top-level nodes only."""
    # Iterative, so a deeply nested payload cannot exhaust the recursion limit.
    pending = [
        inner
        for node_data in _node_data_of((flow_data or {}).get("nodes"))
        for inner in _node_data_of(_group_nodes(node_data))
    ]
    while pending:
        node_data = pending.pop()
        if _node_kind(node_data) is not None:
            raise ValueError(GROUPED_TRIGGER_ERROR)
        pending.extend(_node_data_of(_group_nodes(node_data)))


def _display_name(config: dict[str, Any], kind: str) -> str:
    summary = schedule_summary(config) if kind == "schedule" else None
    if summary:
        return f"Schedule {summary}"
    extension = get_kind(kind)
    return extension.display_name if extension else _KIND_DISPLAY_NAMES.get(kind) or kind.replace("_", " ").title()


def _is_generated_name(name: str, kind: str, config: dict[str, Any]) -> bool:
    """Whether ``name`` is one the server made from the config, not one the owner chose."""
    if name in {_display_name(config, kind), _display_name({}, kind)}:
        return True
    # Saves before names followed the config left a schedule named for the cron
    # it was created with.
    prefix = "Schedule "
    return kind == "schedule" and name.startswith(prefix) and croniter.is_valid(name.removeprefix(prefix))


def sync_display_name(row: Trigger, config: dict[str, Any] | None) -> bool:
    """Keep a generated name in step with ``config``; ``None`` is a config that does not validate.

    Settings and the events drawer show the name, so a schedule must not keep
    the cron it no longer fires on. A name the owner chose stays theirs.
    Call before ``row.config`` changes. Returns whether the name changed.
    """
    if not _is_generated_name(row.name, row.kind, row.config or {}):
        return False
    name = _display_name(config or {}, row.kind)
    if name == row.name:
        return False
    row.name = name
    return True


async def _reconcile_slack(
    session: AsyncSession, *, kind: str, owner_id: UUID, raw: dict[str, Any]
) -> tuple[dict[str, Any], UUID | None, str | None]:
    """Normalize a Slack node and arm it: ``(config, connection_id, error)``.

    The mechanism is merged into the config here, before the caller compares
    it with the stored row, so an unchanged node never rewrites (or strips)
    it. A node that cannot be armed keeps whatever filters did validate and
    records why, with no connection and no mechanism.
    """
    from langflow.services.connection.oauth.config import deployment_context
    from langflow.services.triggers.providers.slack.arming import SlackTriggerArmingError, resolve_arming
    from langflow.services.triggers.providers.slack.config import (
        InvalidSlackTriggerConfigError,
        normalize_slack_config,
    )

    try:
        config = normalize_slack_config(kind, raw)
    except InvalidSlackTriggerConfigError as exc:
        # Kept as entered, so the row shows what the owner has to fix.
        return {key: value for key, value in raw.items() if value is not None}, None, str(exc)
    try:
        arming = await resolve_arming(session, owner_id=owner_id, config=config, context=deployment_context())
    except SlackTriggerArmingError as exc:
        return config, None, str(exc)
    return {**config, "mechanism_id": arming.mechanism_id}, arming.connection_id, None


async def _apply_slack_verdict(
    session: AsyncSession, row: Trigger, *, error: str | None, moved: bool, filters_changed: bool
) -> bool:
    """:func:`apply_config_verdict` for a Slack row. Returns whether the row changed.

    Two differences from a schedule.

    A save that would put the trigger into service against something new - an
    ``active`` row whose connection or filters changed, or an ``error`` row this
    save would heal - first checks what enabling checks, so it cannot go live on
    an installation missing the scopes its events need, or on a connection whose
    owner has not allowed background runs.

    And an ``active`` row on the same connection keeps its ``last_error``. On a
    serving row that is the listener's banner (``record_listener_error``), not
    a verdict a save can overturn: a configuration error never sits on an active
    row, because the verdict moves it to ``error``. A move to another connection
    does clear it, since the banner was about the old one.
    """
    from langflow.services.triggers.providers.slack.arming import (
        SlackArming,
        SlackTriggerArmingError,
        check_ready_to_arm,
    )

    active = row.state == TriggerState.ACTIVE.value
    goes_live = row.state == TriggerState.ERROR.value or (active and (moved or filters_changed))
    if error is None and goes_live and row.connection_id is not None:
        config = row.config or {}
        arming = SlackArming(connection_id=row.connection_id, mechanism_id=config.get("mechanism_id") or "")
        try:
            await check_ready_to_arm(session, kind=row.kind, config=config, arming=arming)
        except SlackTriggerArmingError as exc:
            error = str(exc)
    if error is None and active and not moved:
        return False
    return apply_config_verdict(row, error)


async def reconcile_flow_triggers(
    session: AsyncSession,
    *,
    flow_id: UUID,
    owner_id: UUID,
    flow_data: dict[str, Any] | None,
) -> int:
    """Sync trigger rows to the trigger nodes on ``flow_data``. Returns rows touched.

    Adding a node creates a ``pending`` trigger: appearing on a canvas is not
    consent to start running unattended, so arming stays an explicit act. That
    holds for a node whose schedule is invalid too: it waits in ``pending`` with
    the reason recorded, so fixing it later cannot arm it.
    Removing a node pauses its trigger rather than deleting it, so the ledger
    and its history survive an accidental delete-and-undo.
    """
    from sqlmodel import select

    nodes = {node_id: (kind, config) for node_id, kind, config in find_trigger_nodes(flow_data)}
    unclassified_bundle_nodes = {
        node.get("id")
        for node in (flow_data or {}).get("nodes", []) or []
        if isinstance(node.get("id"), str)
        and isinstance((node.get("data") or {}).get("type"), str)
        and _BUNDLE_NODE_TYPE.fullmatch((node.get("data") or {})["type"])
        and _node_kind(node["data"]) is None
    }
    known_sources = source_kinds() | SLACK_TRIGGER_KINDS
    statement = select(Trigger).where(Trigger.flow_id == flow_id, Trigger.node_id.is_not(None))  # type: ignore[union-attr]
    existing = {row.node_id: row for row in (await session.exec(statement)).all()}

    touched = 0
    for node_id, (kind, raw_config) in nodes.items():
        row = existing.get(node_id)
        config = raw_config
        error = None
        provider = None
        connection_id = None
        if kind in SLACK_TRIGGER_KINDS:
            provider = PROVIDER_SLACK
            config, connection_id, error = await _reconcile_slack(session, kind=kind, owner_id=owner_id, raw=raw_config)
        elif kind in source_kinds():
            from langflow.services.triggers.source_arming import normalize_source_config, resolve_arming

            provider = kind.split(".", 1)[0]
            try:
                config = normalize_source_config(kind, raw_config)
                arming = await resolve_arming(session, kind=kind, owner_id=owner_id, config=config)
                connection_id = arming.connection_id
                config["mechanism_id"] = arming.mechanism_id
            except ValueError as exc:
                error = str(exc)
        elif kind == "schedule":
            pick_error = config.pop(SCHEDULE_PICK_ERROR, None)
            try:
                config = validate_schedule_config(config)
            except InvalidScheduleError as exc:
                error = pick_error or str(exc)
        elif kind == KIND_INBOUND_WEBHOOK:
            try:
                config = normalize_webhook_config(config)
            except InvalidWebhookConfigError as exc:
                error = str(exc)
        session_policy = (
            TriggerSessionPolicy.SHARED.value
            if config.get("share_session") is True
            else TriggerSessionPolicy.PER_EVENT.value
        )
        if row is None:
            session.add(
                Trigger(
                    flow_id=flow_id,
                    user_id=owner_id,
                    name=_display_name(config if error is None else {}, kind),
                    kind=kind,
                    provider=provider,
                    node_id=node_id,
                    connection_id=connection_id,
                    public_id=secrets.token_urlsafe(24) if kind in source_kinds() else None,
                    config=config,
                    provider_state={},
                    state=TriggerState.PENDING.value,
                    last_error=error,
                    session_policy=session_policy,
                    concurrency_limit=1,
                    max_attempts=5,
                )
            )
            touched += 1
            continue
        if kind in source_kinds() and not row.public_id:
            row.public_id = secrets.token_urlsafe(24)
            session.add(row)
            touched += 1
        renamed = sync_display_name(row, config if error is None else None)
        config_changed = row.config != config
        subscription_changed = config_changed
        if kind in {"gitlab.issue", "gitlab.merge_request"}:
            receiver_filters = {"actions", "include_self_events", "include_bot_events"}
            subscription_changed = {
                key: value for key, value in (row.config or {}).items() if key not in receiver_filters
            } != {key: value for key, value in config.items() if key not in receiver_filters}
        changed = config_changed or row.session_policy != session_policy or renamed
        if changed:
            if schedule_timing_changed(row.config or {}, config):
                row.next_fire_at = None
            row.config = config
            row.session_policy = session_policy
        if row.last_error == NODE_REMOVED_ERROR:
            # The node is back, so the removal no longer explains the pause. The
            # trigger stays paused: arming it again is still the owner's act.
            row.last_error = None
            changed = True
        moved = False
        if provider is not None:
            if row.provider != provider:
                row.provider = provider
                changed = True
            if kind in SLACK_TRIGGER_KINDS:
                from langflow.services.triggers.providers.slack.arming import bind_connection

                moved = bind_connection(row, connection_id)
            else:
                moved = row.connection_id != connection_id
                if moved:
                    row.connection_id = connection_id
                    row.provider_state = {}
            changed = changed or moved
        if moved and row.state == TriggerState.NEEDS_RECONNECT.value:
            from langflow.services.triggers.subscriptions import revoke_for_trigger

            await revoke_for_trigger(session, trigger_id=row.id)
            row.state = TriggerState.PAUSED.value
            row.last_error = error or SOURCE_SETTINGS_CHANGED_ERROR
            row.provider_state = {}
            session.add(row)
            touched += 1
            continue
        # Evaluated on every save, not only when the config changed, so a row an
        # earlier save left in ``error`` with an already-valid config heals.
        if kind == "schedule":
            changed = apply_config_verdict(row, error) or changed
        elif kind in SLACK_TRIGGER_KINDS:
            verdict = await _apply_slack_verdict(session, row, error=error, moved=moved, filters_changed=config_changed)
            changed = verdict or changed
        elif kind in source_kinds():
            if row.state == TriggerState.ACTIVE.value and (error or subscription_changed or moved):
                from langflow.services.triggers.subscriptions import revoke_for_trigger

                await revoke_for_trigger(session, trigger_id=row.id)
                row.state = TriggerState.PAUSED.value
                row.last_error = error or SOURCE_SETTINGS_CHANGED_ERROR
                row.provider_state = {}
                changed = True
            elif (
                row.last_error != error
                and row.state != TriggerState.ACTIVE.value
                and (row.state != TriggerState.ERROR.value or error is not None or config_changed or moved)
            ):
                row.last_error = error
                changed = True
        if changed:
            session.add(row)
            touched += 1

    # Imported here, not at module scope: ``subscriptions`` reaches the service
    # registry, which imports this module back.
    from langflow.services.triggers.subscriptions import revoke_for_trigger

    for node_id, stale in existing.items():
        if node_id in nodes:
            continue
        if node_id in unclassified_bundle_nodes and "." in stale.kind and stale.kind not in known_sources:
            # Missing runtime metadata cannot prove that an existing bundle
            # node was deleted. Preserve its last known binding and remote
            # subscription until it can be classified again.
            continue
        # Decide from the locked, current row, under the lock ``enable`` takes:
        # an enable that committed after the read above must not be overwritten
        # with a stale paused state, leaving the row active with no node.
        row = await lock_trigger(session, stale.id)
        if row is None or row.state == TriggerState.DEAD.value:
            continue
        # A pause the owner chose stays theirs. An operator's pause does not:
        # removing the node is the owner's own off switch, and the operator's
        # bulk resume must not re-arm a trigger whose node is gone. Either way
        # the reason records the removal, so the owner cannot resume it either.
        if row.state == TriggerState.PAUSED.value and row.admin_paused_at is None:
            if row.last_error != NODE_REMOVED_ERROR:
                row.last_error = NODE_REMOVED_ERROR
                session.add(row)
                touched += 1
            continue
        row.state = TriggerState.PAUSED.value
        row.admin_paused_at = None
        row.last_error = NODE_REMOVED_ERROR
        session.add(row)
        # Retire the provider subscription with the node, for the same reason
        # ``TriggerService.disable`` does: a paused trigger whose subscription is
        # still live keeps consuming the provider's per-tenant quota and keeps
        # delivering notifications this instance will only reject. Removing the
        # node is as much an "off" as pressing pause.
        await revoke_for_trigger(session, trigger_id=row.id)
        touched += 1

    if touched:
        await session.flush()
    return touched


async def reconcile_flow_triggers_safely(
    session: AsyncSession,
    *,
    flow_id: UUID,
    owner_id: UUID | None,
    flow_data: dict[str, Any] | None,
    reraise_database_errors: bool = False,
) -> None:
    """Reconcile without ever failing the save that called it.

    The work runs inside a SAVEPOINT, and that is the load-bearing part rather
    than the ``except``. Swallowing the exception alone is not enough: an
    ``IntegrityError`` raised by this function's own ``flush`` leaves the
    caller's ``AsyncSession`` in a failed transaction, so the flow save that
    called us would still die — at ``commit``, with a ``PendingRollbackError``
    the caller cannot attribute to trigger bookkeeping. The savepoint rollback
    undoes only what reconciliation wrote and hands the save back a usable
    session.

    The failure is real, not theoretical: two concurrent saves of the same flow
    (an autosave PATCH racing a PUT) can both see no row for a newly added
    trigger node and both insert ``(flow_id, node_id)``; the loser violates
    ``uq_trigger_flow_node``.

    ``reraise_database_errors`` opts a caller that already retries its whole
    transaction on database errors (atomic project replacement) into
    propagating a ``DBAPIError`` — a lock timeout or deadlock — instead of
    swallowing it. Swallowing one here would let the save commit with stale
    trigger rows: the caller's whole-transaction retry never runs, so the
    deadlock is reported as success and a client retry of the same operation
    id is a no-op that returns the already-committed, now-stale receipt. Every
    other exception, and every other caller, stays best-effort and unchanged.
    """
    if owner_id is None:
        return
    try:
        # Legacy graphs remain editable, but a metadata save cannot restart
        # their stopped triggers before the extra canvas nodes are removed.
        validate_single_trigger_per_flow(flow_data)
        async with session.begin_nested():
            await reconcile_flow_triggers(session, flow_id=flow_id, owner_id=owner_id, flow_data=flow_data)
    except DBAPIError:
        if reraise_database_errors:
            raise
        await logger.awarning("Trigger reconciliation failed for flow %s", flow_id, exc_info=True)
    except Exception:  # noqa: BLE001 — a flow save must never fail on trigger bookkeeping
        await logger.awarning("Trigger reconciliation failed for flow %s", flow_id, exc_info=True)
