"""An armed trigger that only a listener can feed says when none is running.

``LANGFLOW_LISTENERS_MODE`` defaults to ``off``, and the API arms a Slack Socket
Mode or Telegram polling trigger either way. It then read as Active and healthy
while nothing was listening, so no event ever arrived and nothing said why.

The setting alone proves nothing: ``off`` is also the supported shape where an
operator runs ``langflow listeners`` as its own service. These tests pin the
rule on the real tables: the reason appears only for a trigger the listener
would pick up, only while ``off`` and no listener replica is announcing itself,
and the database is asked at most once for a whole page.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from langflow.api.v1.triggers_helpers import present, present_one
from langflow.services.database.models.connection.model import Connection
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.trigger.model import Trigger, TriggerLease
from langflow.services.database.models.trigger.schemas import TriggerAction, TriggerReason
from langflow.services.database.models.user.model import User
from langflow.services.deps import get_settings_service, session_scope
from langflow.services.triggers.constants import (
    LISTENER_FAKE_KIND,
    MECHANISM_GRAPH_DELTA,
    MECHANISM_GRAPH_NOTIFICATIONS,
    MECHANISM_SLACK_EVENTS_API,
    MECHANISM_SLACK_SOCKET_MODE,
)
from langflow.services.triggers.listeners import availability, replicas
from langflow.services.triggers.listeners.availability import needs_listener
from langflow.services.triggers.providers import registry
from langflow.services.triggers.providers.discord.provider import PROVIDER as DISCORD
from langflow.services.triggers.providers.telegram.provider import PROVIDER as TELEGRAM

pytestmark = pytest.mark.no_blockbuster

HOLDER = "listener:4242:le3607"

SLACK_SOCKET = {"kind": "slack.message", "provider": "slack", "config": {"mechanism_id": MECHANISM_SLACK_SOCKET_MODE}}
SLACK_EVENTS = {"kind": "slack.message", "provider": "slack", "config": {"mechanism_id": MECHANISM_SLACK_EVENTS_API}}
TELEGRAM_POLL = {"kind": "telegram.message", "provider": "telegram", "config": {"mechanism_id": "telegram.get_updates"}}
TELEGRAM_PUSH = {"kind": "telegram.message", "provider": "telegram", "config": {"mechanism_id": "telegram.webhook"}}
DISCORD_GATEWAY = {"kind": "discord.message", "provider": "discord", "config": {"mechanism_id": "discord.gateway"}}
GRAPH_POLL = {"kind": "microsoft.mail", "provider": "microsoft", "config": {"mechanism_id": MECHANISM_GRAPH_DELTA}}
GRAPH_PUSH = {
    "kind": "microsoft.mail",
    "provider": "microsoft",
    "config": {"mechanism_id": MECHANISM_GRAPH_NOTIFICATIONS},
}
GOOGLE_POLL = {
    "kind": "google.calendar",
    "provider": "google",
    "config": {"mechanism_id": "google.calendar_sync_poll"},
}
GOOGLE_PUSH = {"kind": "google.calendar", "provider": "google", "config": {"mechanism_id": "google.calendar_push"}}
SCHEDULE = {"kind": "schedule", "config": {"cron": "*/5 * * * *", "timezone": "UTC"}}
WEBHOOK = {"kind": "inbound_webhook", "config": {}}


@pytest.fixture
def bundle_providers(monkeypatch):
    """Answer for the Telegram and Discord bundles with their real descriptors.

    The listener resolves a bundle's kinds through the provider registry, which
    reads installed bundles. The descriptors are the shipped ones; only the
    lookup is pinned, so the test does not depend on which bundles are loaded.
    """
    known = {"telegram": TELEGRAM, "discord": DISCORD}
    monkeypatch.setattr(registry, "get_provider", known.get)


@pytest.fixture
def listeners_mode(monkeypatch):
    def _set(mode: str) -> None:
        monkeypatch.setattr(get_settings_service().settings, "listeners_mode", mode)

    _set("off")
    return _set


@pytest.fixture
def replica_probes(monkeypatch):
    """Count the presence queries, running each one for real."""
    calls: list[int] = []
    real = replicas.live_replicas

    async def counted(session, **kwargs):
        calls.append(1)
        return await real(session, **kwargs)

    monkeypatch.setattr(availability.replicas, "live_replicas", counted)
    return calls


@pytest.fixture
def make_connected_trigger(trigger_owner, make_trigger):
    """A trigger on a connection its owner owns, the only kind a listener dials."""

    async def _make(**fields):
        async with session_scope() as session:
            connection = Connection(
                provider_key=fields.get("provider") or "selftest",
                name=f"conn_{uuid4().hex[:8]}",
                display_name="Listener availability",
                ownership_mode="user",
                owner_id=trigger_owner,
                status="ready",
                allow_non_interactive=True,
            )
            session.add(connection)
            await session.flush()
            connection_id = connection.id
        return await make_trigger(connection_id=connection_id, **fields)

    return _make


async def _shown(trigger_id, owner_id):
    async with session_scope() as session:
        owner = await session.get(User, owner_id)
        row = await session.get(Trigger, trigger_id)
        return await present_one(session, owner, row)


async def _announce(*, ttl_s: float = 30.0) -> None:
    async with session_scope() as session:
        await replicas.announce(session, holder=HOLDER, ttl_s=ttl_s)


# --------------------------------------------------------------------------- #
# Which triggers depend on the listener process
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("bundle_providers")
@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        pytest.param(SLACK_SOCKET, True, id="slack-socket-mode"),
        pytest.param(TELEGRAM_POLL, True, id="telegram-get-updates"),
        pytest.param(DISCORD_GATEWAY, True, id="discord-gateway"),
        pytest.param(GRAPH_POLL, True, id="graph-delta-poll"),
        pytest.param(GOOGLE_POLL, True, id="google-sync-poll"),
        pytest.param({"kind": LISTENER_FAKE_KIND, "config": {}}, True, id="listener-selftest"),
        pytest.param(SLACK_EVENTS, False, id="slack-events-api"),
        pytest.param(TELEGRAM_PUSH, False, id="telegram-webhook"),
        pytest.param(GRAPH_PUSH, False, id="graph-notifications"),
        pytest.param(GOOGLE_PUSH, False, id="google-push"),
        pytest.param(SCHEDULE, False, id="schedule"),
        pytest.param(WEBHOOK, False, id="inbound-webhook"),
        pytest.param({"kind": "slack.message", "provider": "slack", "config": {}}, False, id="slack-not-yet-armed"),
    ],
)
def test_only_dial_out_mechanisms_need_the_listener_process(fields, expected) -> None:
    row = Trigger(flow_id=uuid4(), user_id=uuid4(), name="trigger", provider_state={}, state="active", **fields)

    assert needs_listener(row) is expected


@pytest.mark.usefixtures("bundle_providers")
@pytest.mark.parametrize("fields", [SLACK_SOCKET, TELEGRAM_POLL, DISCORD_GATEWAY], ids=["slack", "telegram", "discord"])
async def test_the_api_and_the_listener_agree_on_which_triggers_are_listened_to(make_connected_trigger, fields) -> None:
    """The reason is only honest if it names exactly what a listener would pick up."""
    from langflow.services.triggers.listeners.adapters import register_builtin_adapters
    from langflow.services.triggers.listeners.supervisor import load_desired_state

    # A listener registers the built-in adapters at boot, before its first
    # reconcile. Do the same, so the answer does not depend on whether an
    # earlier test on this worker already registered them.
    register_builtin_adapters()
    trigger_id = await make_connected_trigger(**fields)

    async with session_scope() as session:
        desired = await load_desired_state(session)
        row = await session.get(Trigger, trigger_id)
        assert needs_listener(row)

    assert trigger_id in {trigger.id for triggers in desired.values() for trigger in triggers}


# --------------------------------------------------------------------------- #
# The reason on a TriggerRead
# --------------------------------------------------------------------------- #


@pytest.mark.usefixtures("bundle_providers", "listeners_mode")
@pytest.mark.parametrize("fields", [SLACK_SOCKET, TELEGRAM_POLL], ids=["slack-socket-mode", "telegram-poll"])
async def test_an_armed_listener_trigger_says_when_no_listener_is_running(
    trigger_owner, make_connected_trigger, fields
) -> None:
    """Listeners are off by default, and the trigger read as Active and healthy."""
    shown = await _shown(await make_connected_trigger(**fields), trigger_owner)

    assert shown.state == "active"
    assert shown.reason is TriggerReason.LISTENER_UNAVAILABLE
    # Nothing is refused: the trigger is armed and starts receiving once a listener is up.
    assert [action.value for action in shown.allowed_actions] == ["pause", "test", "replay", "delete"]


@pytest.mark.usefixtures("listeners_mode")
async def test_a_separately_run_listener_service_clears_the_reason(trigger_owner, make_connected_trigger) -> None:
    """``off`` with ``langflow listeners`` run as its own service is a supported shape."""
    trigger_id = await make_connected_trigger(**SLACK_SOCKET)
    assert (await _shown(trigger_id, trigger_owner)).reason is TriggerReason.LISTENER_UNAVAILABLE

    await _announce()

    assert (await _shown(trigger_id, trigger_owner)).reason is None


@pytest.mark.usefixtures("listeners_mode")
async def test_a_real_supervisor_is_what_clears_the_reason_and_stopping_it_brings_it_back(
    trigger_owner, make_connected_trigger
) -> None:
    """The presence row is the listener's own doing, so the signal is exercised end to end."""
    from langflow.services.triggers.listeners.adapters import register_adapter, unregister_adapter
    from langflow.services.triggers.listeners.supervisor import ListenerSupervisor

    class IdleAdapter:
        transport = "socket"

        async def start(self, ctx) -> None:
            await ctx.stopping.wait()

        async def stop(self) -> None:
            return None

        def healthy(self) -> bool:
            return True

    kind = "test_listener_availability_source"
    register_adapter(kind=kind, mechanism=None, factory=lambda _trigger: IdleAdapter())
    supervisor = ListenerSupervisor(holder=HOLDER)
    try:
        trigger_id = await make_connected_trigger(kind=kind, config={})
        assert (await _shown(trigger_id, trigger_owner)).reason is TriggerReason.LISTENER_UNAVAILABLE

        await supervisor.reconcile()
        assert (await _shown(trigger_id, trigger_owner)).reason is None

        await supervisor.stop()
        assert (await _shown(trigger_id, trigger_owner)).reason is TriggerReason.LISTENER_UNAVAILABLE
    finally:
        await supervisor.stop()
        unregister_adapter(kind=kind, mechanism=None)


@pytest.mark.usefixtures("listeners_mode")
async def test_a_listener_that_stopped_announcing_no_longer_counts(trigger_owner, make_connected_trigger) -> None:
    """A hard-killed listener leaves its presence row behind; an expired one is not a listener."""
    trigger_id = await make_connected_trigger(**SLACK_SOCKET)
    await _announce()
    async with session_scope() as session:
        row = await session.get(TriggerLease, replicas.presence_name(HOLDER))
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        session.add(row)

    assert (await _shown(trigger_id, trigger_owner)).reason is TriggerReason.LISTENER_UNAVAILABLE


async def test_subprocess_mode_is_taken_at_its_word(
    trigger_owner, make_connected_trigger, listeners_mode, replica_probes
) -> None:
    """The API owns that child and restarts it, and a booting child has not announced yet."""
    listeners_mode("subprocess")

    shown = await _shown(await make_connected_trigger(**SLACK_SOCKET), trigger_owner)

    assert shown.reason is None
    assert replica_probes == []


@pytest.mark.usefixtures("bundle_providers", "listeners_mode")
@pytest.mark.parametrize(
    "fields",
    [SCHEDULE, WEBHOOK, SLACK_EVENTS, TELEGRAM_PUSH, GRAPH_PUSH],
    ids=["schedule", "inbound-webhook", "slack-events-api", "telegram-webhook", "graph-notifications"],
)
async def test_a_trigger_the_api_serves_never_carries_the_reason(
    trigger_owner, make_connected_trigger, replica_probes, fields
) -> None:
    shown = await _shown(await make_connected_trigger(**fields), trigger_owner)

    assert shown.reason is None
    assert replica_probes == [], "a page with nothing to listen to must not query for listeners"


@pytest.mark.usefixtures("listeners_mode")
@pytest.mark.parametrize(
    ("state", "expected"),
    [("pending", TriggerReason.PENDING), ("paused", TriggerReason.PAUSED)],
)
async def test_a_trigger_that_is_not_armed_keeps_its_own_reason(
    trigger_owner, make_connected_trigger, replica_probes, state, expected
) -> None:
    """Listening would arm it for a sample, which no listener could fill, so the page asks once."""
    shown = await _shown(await make_connected_trigger(state=state, **SLACK_SOCKET), trigger_owner)

    assert shown.reason is expected
    assert shown.blocked_actions[TriggerAction.LISTEN] is TriggerReason.LISTENER_UNAVAILABLE
    assert replica_probes == [1]


@pytest.mark.usefixtures("listeners_mode")
async def test_an_earlier_listening_error_stays_visible_under_the_reason(trigger_owner, make_connected_trigger) -> None:
    trigger_id = await make_connected_trigger(last_error="Slack closed the socket.", **SLACK_SOCKET)

    shown = await _shown(trigger_id, trigger_owner)

    assert shown.reason is TriggerReason.LISTENER_UNAVAILABLE
    assert shown.last_error == "Slack closed the socket."


@pytest.mark.usefixtures("listeners_mode")
async def test_a_page_of_triggers_asks_for_listeners_once(
    trigger_owner, owned_flow, make_connected_trigger, replica_probes
) -> None:
    """``present`` shapes whole pages, so the probe is per call and never per row."""
    socket_ids = [await make_connected_trigger(name=f"socket-{index}", **SLACK_SOCKET) for index in range(3)]
    schedule_id = await make_connected_trigger(name="schedule", **SCHEDULE)

    async with session_scope() as session:
        owner = await session.get(User, trigger_owner)
        flow = await session.get(Flow, owned_flow)
        rows = [(await session.get(Trigger, trigger_id), flow, None) for trigger_id in [*socket_ids, schedule_id]]
        page = await present(session, rows, owner)

    reasons = {shown.id: shown.reason for shown in page}
    assert [reasons[trigger_id] for trigger_id in socket_ids] == [TriggerReason.LISTENER_UNAVAILABLE] * 3
    assert reasons[schedule_id] is None
    assert replica_probes == [1]
