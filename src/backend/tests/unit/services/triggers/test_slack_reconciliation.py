"""Saving a flow arms its Slack trigger nodes on the right transport, or says why not.

The node names a connection by its portable handle only. These tests pin how
that handle becomes a connection id and a Slack transport for the flow owner -
from connection metadata alone - and the owner-facing reason recorded whenever
it cannot, including the two deployment rules: no Socket Mode on hosted, no
Events API on Desktop.
"""

from __future__ import annotations

from typing import Any

import pytest
from langflow.api.v1.triggers_helpers import present_one
from langflow.services.database.models.connection.model import Connection
from langflow.services.database.models.trigger.model import Trigger
from langflow.services.database.models.trigger.schemas import TriggerState
from langflow.services.database.models.user.model import User
from langflow.services.deps import get_trigger_service, session_scope
from langflow.services.triggers.constants import SLACK_PROVIDER_STATE_APP_ID
from langflow.services.triggers.error_codes import refusal_detail
from langflow.services.triggers.reconciliation import find_trigger_nodes, reconcile_flow_triggers
from sqlmodel import select

from tests.unit.services.triggers import slack_fixtures as fx

pytestmark = pytest.mark.no_blockbuster

MESSAGE_TYPE = "ext:slack:SlackOnMessageTriggerComponent@official"
REACTION_TYPE = "ext:slack:SlackOnReactionTriggerComponent@official"


def _node(node_type: str = MESSAGE_TYPE, node_id: str = "SlackOnMessage-1", **values: Any) -> dict:
    template = {field: {"value": value} for field, value in values.items()}
    return {"id": node_id, "data": {"type": node_type, "node": {"template": template}}}


async def _save(flow_id, owner_id, *nodes) -> Trigger | None:
    async with session_scope() as session:
        await reconcile_flow_triggers(
            session, flow_id=flow_id, owner_id=owner_id, flow_data={"nodes": list(nodes), "edges": []}
        )
    async with session_scope() as session:
        rows = list((await session.exec(select(Trigger).where(Trigger.flow_id == flow_id))).all())
    return rows[0] if len(rows) == 1 else None


async def _connection_name(connection_id) -> str:
    async with session_scope() as session:
        return (await session.get(Connection, connection_id)).name


async def _update_trigger(trigger_id, **fields) -> None:
    async with session_scope() as session:
        row = await session.get(Trigger, trigger_id)
        for field, value in fields.items():
            setattr(row, field, value)
        session.add(row)


async def _grant(connection_id, *scopes: str) -> None:
    async with session_scope() as session:
        row = await session.get(Connection, connection_id)
        row.granted_scopes = list(scopes)
        session.add(row)


@pytest.fixture(autouse=True)
def _slack_app(monkeypatch):
    fx.use_registrations(monkeypatch)


# --------------------------------------------------------------------------- #
# Recognising the nodes
# --------------------------------------------------------------------------- #


def test_bundle_trigger_nodes_are_recognised_by_their_namespaced_type() -> None:
    found = find_trigger_nodes(
        {
            "nodes": [
                _node(MESSAGE_TYPE, "m", connection="slack/support"),
                _node(REACTION_TYPE, "r"),
                _node("ext:slack:SlackOnMessageTriggerComponent@extra", "dev"),
                # Same class name in another bundle: not ours.
                _node("ext:evil:SlackOnMessageTriggerComponent@official", "impostor"),
                _node("ext:slack:SlackPostAsAppComponent@official", "action"),
            ]
        }
    )
    assert [(node_id, kind) for node_id, kind, _ in found] == [
        ("m", "slack.message"),
        ("r", "slack.reaction"),
        ("dev", "slack.message"),
    ]
    assert found[0][2]["connection"] == "slack/support"


# --------------------------------------------------------------------------- #
# Deriving the transport
# --------------------------------------------------------------------------- #


async def test_an_app_installation_arms_on_the_events_api(trigger_owner, owned_flow) -> None:
    connection_id = await fx.make_oauth_connection(trigger_owner)
    handle = f"slack/{await _connection_name(connection_id)}"

    row = await _save(owned_flow, trigger_owner, _node(connection=handle, channels=["C0SUPPORT1"]))

    assert row.state == TriggerState.PENDING.value, "appearing on the canvas never arms"
    assert row.last_error is None
    assert row.provider == "slack"
    assert row.connection_id == connection_id
    assert row.config["mechanism_id"] == "slack.events_api"
    assert row.config["channels"] == ["C0SUPPORT1"]
    assert row.name == "Slack: On Message"


async def test_an_app_level_token_arms_on_socket_mode(trigger_owner, owned_flow) -> None:
    connection_id = await fx.make_app_token_connection(trigger_owner)
    handle = f"slack/{await _connection_name(connection_id)}"

    row = await _save(owned_flow, trigger_owner, _node(REACTION_TYPE, "SlackOnReaction-1", connection=handle))

    assert row.connection_id == connection_id
    assert row.config["mechanism_id"] == "slack.socket_mode"
    assert row.kind == "slack.reaction"


async def test_the_same_flow_json_moves_between_transports(trigger_owner, owned_flow) -> None:
    """Replace the connection behind the handle and the next save moves the trigger."""
    installation = await fx.make_oauth_connection(trigger_owner, name="workspace")
    node = _node(connection="slack/workspace")
    assert (await _save(owned_flow, trigger_owner, node)).config["mechanism_id"] == "slack.events_api"

    async with session_scope() as session:
        await session.delete(await session.get(Connection, installation))
    app_token = await fx.make_app_token_connection(trigger_owner, name="workspace")

    row = await _save(owned_flow, trigger_owner, node)
    assert row.connection_id == app_token
    assert row.config["mechanism_id"] == "slack.socket_mode"


async def test_saving_an_unchanged_node_does_not_rewrite_the_row(trigger_owner, owned_flow) -> None:
    connection_id = await fx.make_oauth_connection(trigger_owner)
    node = _node(connection=f"slack/{await _connection_name(connection_id)}")
    first = await _save(owned_flow, trigger_owner, node)

    async with session_scope() as session:
        touched = await reconcile_flow_triggers(
            session, flow_id=owned_flow, owner_id=trigger_owner, flow_data={"nodes": [node], "edges": []}
        )

    assert touched == 0
    assert (await _save(owned_flow, trigger_owner, node)).updated_at == first.updated_at


# --------------------------------------------------------------------------- #
# Why a trigger cannot be armed
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("setup", "fragment"),
    [
        ("no_connection", "Choose a Slack connection"),
        ("someone_elses", "no Slack connection named"),
        ("instance", "no Slack connection named"),
        ("unconfigured_registration", "is not configured on this instance"),
        ("no_signing_secret", "has no signing secret"),
        ("user_registration", "user connection cannot receive events"),
        ("manual_bot_token", "cannot receive events"),
        ("bad_channel", "conversation IDs"),
        ("bad_mention_types", "Conversation types cannot be narrowed"),
        ("org_wide_install", "has no workspace"),
    ],
)
async def test_a_node_that_cannot_be_armed_records_why(
    trigger_owner, owned_flow, monkeypatch, setup: str, fragment: str
) -> None:
    values: dict[str, Any] = {}
    if setup == "someone_elses":
        connection_id = await fx.make_oauth_connection(await fx.make_user())
        values["connection"] = f"slack/{await _connection_name(connection_id)}"
    elif setup == "instance":
        connection_id = await fx.make_oauth_connection(trigger_owner, ownership_mode="instance")
        values["connection"] = f"slack/{await _connection_name(connection_id)}"
    elif setup in {
        "unconfigured_registration",
        "no_signing_secret",
        "user_registration",
        "bad_channel",
        "bad_mention_types",
    }:
        registrations = {
            "no_signing_secret": {fx.REGISTRATION_ID: fx.registration(signing_secret=None)},
            "user_registration": {fx.REGISTRATION_ID: fx.registration(profile="user", signing_secret=None)},
            "unconfigured_registration": {},
        }
        if setup in registrations:
            fx.use_registrations(monkeypatch, registrations[setup])
        connection_id = await fx.make_oauth_connection(trigger_owner)
        values["connection"] = f"slack/{await _connection_name(connection_id)}"
        if setup == "bad_channel":
            values["channels"] = ["#support"]
        elif setup == "bad_mention_types":
            values.update(mentions_only=True, conversation_types=["im"])
    elif setup == "org_wide_install":
        # ``oauth.v2.access`` returns no ``team`` for an Enterprise Grid org-wide install.
        connection_id = await fx.make_oauth_connection(trigger_owner, team_id=None)
        values["connection"] = f"slack/{await _connection_name(connection_id)}"
    elif setup == "manual_bot_token":
        connection_id = await fx.make_app_token_connection(trigger_owner, token="xoxb-bot")  # noqa: S106
        async with session_scope() as session:
            row = await session.get(Connection, connection_id)
            row.granted_scopes = ["chat:write"]  # a bot token carries no app-level marker
            session.add(row)
        values["connection"] = f"slack/{row.name}"

    row = await _save(owned_flow, trigger_owner, _node(**values))

    assert row.state == TriggerState.PENDING.value
    assert fragment in (row.last_error or "")
    assert row.config.get("mechanism_id") is None
    assert row.connection_id is None


async def test_hosted_offers_no_socket_mode(trigger_owner, owned_flow, monkeypatch) -> None:
    connection_id = await fx.make_app_token_connection(trigger_owner)
    monkeypatch.setenv("LANGFLOW_CONNECTION_OAUTH_CONTEXT", "hosted")

    row = await _save(owned_flow, trigger_owner, _node(connection=f"slack/{await _connection_name(connection_id)}"))

    assert "Socket Mode is not available" in row.last_error
    assert row.connection_id is None


async def test_desktop_explains_why_the_events_api_is_unavailable(trigger_owner, owned_flow, monkeypatch) -> None:
    connection_id = await fx.make_oauth_connection(trigger_owner)
    monkeypatch.setenv("LANGFLOW_CONNECTION_OAUTH_CONTEXT", "desktop")

    row = await _save(owned_flow, trigger_owner, _node(connection=f"slack/{await _connection_name(connection_id)}"))

    assert "Langflow Desktop receives Slack events over Socket Mode" in row.last_error
    assert "app-level token" in row.last_error


async def test_an_armed_trigger_whose_connection_disappears_is_taken_out_and_comes_back(
    trigger_owner, owned_flow
) -> None:
    connection_id = await fx.make_oauth_connection(trigger_owner, name="workspace")
    node = _node(connection="slack/workspace")
    row = await _save(owned_flow, trigger_owner, node)
    async with session_scope() as session:
        armed = await session.get(Trigger, row.id)
        armed.state = TriggerState.ACTIVE.value
        session.add(armed)
        await session.delete(await session.get(Connection, connection_id))

    broken = await _save(owned_flow, trigger_owner, node)
    assert broken.state == TriggerState.ERROR.value
    assert "no Slack connection named" in broken.last_error

    await fx.make_oauth_connection(trigger_owner, name="workspace")
    healed = await _save(owned_flow, trigger_owner, node)
    assert healed.state == TriggerState.ACTIVE.value
    assert healed.last_error is None


async def test_a_save_leaves_the_listeners_banner_on_a_serving_trigger(trigger_owner, owned_flow) -> None:
    """On an active row, ``last_error`` is the listener's, not a verdict a save can overturn.

    A configuration error never sits on an active row - the verdict moves it
    to ``error`` - so clearing it on a clean save only ever wiped the banner the
    listener writes while it retries, until its next failed attempt.
    """
    from langflow.services.triggers.listeners.supervisor import record_listener_error

    await fx.make_app_token_connection(trigger_owner, name="workspace")
    row = await _save(owned_flow, trigger_owner, _node(connection="slack/workspace"))
    await _update_trigger(row.id, state=TriggerState.ACTIVE.value)
    banner = "The listener could not hold this connection after 5 attempts (SlackSocketModeDisabledError). Retrying."
    async with session_scope() as session:
        await record_listener_error(session, trigger_ids=[row.id], message=banner)

    unchanged = await _save(owned_flow, trigger_owner, _node(connection="slack/workspace"))
    edited = await _save(owned_flow, trigger_owner, _node(connection="slack/workspace", channels=["C0SUPPORT1"]))
    assert (unchanged.state, unchanged.last_error) == (TriggerState.ACTIVE.value, banner)
    assert (edited.state, edited.last_error) == (TriggerState.ACTIVE.value, banner)

    await fx.make_app_token_connection(trigger_owner, name="replacement")
    moved = await _save(owned_flow, trigger_owner, _node(connection="slack/replacement", channels=["C0SUPPORT1"]))
    assert moved.state == TriggerState.ACTIVE.value
    assert moved.last_error is None, "the banner was about the connection the trigger just left"


async def test_moving_a_trigger_forgets_the_app_its_old_connection_proved(trigger_owner, owned_flow) -> None:
    """The app a socket's ``hello`` proved belongs to that connection, not to the trigger.

    Kept across a move, colleagues' sockets for the old app would go on writing
    its events into this trigger until the new connection says hello - and for
    good if it never does, say because Slack refuses the new token.
    """
    old = await fx.make_app_token_connection(trigger_owner, name="old")
    row = await _save(owned_flow, trigger_owner, _node(connection="slack/old"))
    await _update_trigger(
        row.id, state=TriggerState.ACTIVE.value, provider_state={SLACK_PROVIDER_STATE_APP_ID: fx.APP_ID, "kept": 1}
    )
    await fx.make_app_token_connection(trigger_owner, name="new")

    moved = await _save(owned_flow, trigger_owner, _node(connection="slack/new"))

    assert moved.connection_id != old
    assert moved.provider_state == {"kept": 1}


async def test_moving_a_serving_trigger_checks_the_new_connection_can_run_it(trigger_owner, owned_flow) -> None:
    """Enabling checks consent and scopes; a save that moves an active trigger has to as well.

    Otherwise an installation missing the scopes the trigger's events need
    leaves it active and silently receiving nothing.
    """
    await fx.make_oauth_connection(trigger_owner, name="workspace")
    narrow = await fx.make_oauth_connection(trigger_owner, name="narrow")
    await _grant(narrow, "chat:write")
    row = await _save(owned_flow, trigger_owner, _node(connection="slack/workspace"))
    await _update_trigger(row.id, state=TriggerState.ACTIVE.value)

    moved = await _save(owned_flow, trigger_owner, _node(connection="slack/narrow"))
    assert moved.state == TriggerState.ERROR.value
    assert "missing channels:history" in moved.last_error
    still = await _save(owned_flow, trigger_owner, _node(connection="slack/narrow"))
    assert still.state == TriggerState.ERROR.value, "a save must not heal a trigger that still cannot run"

    await _grant(narrow, *fx.INSTALLATION_SCOPES)
    healed = await _save(owned_flow, trigger_owner, _node(connection="slack/narrow"))
    assert (healed.state, healed.last_error) == (TriggerState.ACTIVE.value, None)


async def test_widening_a_serving_triggers_filters_checks_the_scopes_they_need(trigger_owner, owned_flow) -> None:
    connection_id = await fx.make_oauth_connection(trigger_owner, name="workspace")
    await _grant(connection_id, "channels:history")
    row = await _save(owned_flow, trigger_owner, _node(connection="slack/workspace", conversation_types=["channel"]))
    await _update_trigger(row.id, state=TriggerState.ACTIVE.value)

    widened = await _save(
        owned_flow, trigger_owner, _node(connection="slack/workspace", conversation_types=["channel", "im"])
    )

    assert widened.state == TriggerState.ERROR.value
    assert "missing im:history" in widened.last_error


@pytest.mark.parametrize(
    ("status", "consent", "message", "code"),
    [
        (
            "ready",
            False,
            "Turn on 'Allow background runs' for the Slack connection this trigger uses: a trigger runs its flow "
            "with no one signed in, and the connection's owner has not allowed that yet.",
            "background_runs_not_allowed",
        ),
        (
            "revoked",
            True,
            "The Slack connection this trigger uses is revoked or expired. Reconnect it, then enable the trigger.",
            "connection_unusable",
        ),
        (
            "expired",
            True,
            "The Slack connection this trigger uses is revoked or expired. Reconnect it, then enable the trigger.",
            "connection_unusable",
        ),
    ],
)
async def test_saved_slack_readiness_errors_keep_their_translation_codes(
    trigger_owner, owned_flow, *, status: str, consent: bool, message: str, code: str
) -> None:
    connection_id = await fx.make_oauth_connection(trigger_owner, name="workspace")
    row = await _save(owned_flow, trigger_owner, _node(connection="slack/workspace"))
    await _update_trigger(row.id, state=TriggerState.ACTIVE.value)
    async with session_scope() as session:
        connection = await session.get(Connection, connection_id)
        connection.status = status
        connection.allow_non_interactive = consent
        session.add(connection)

    saved = await _save(owned_flow, trigger_owner, _node(connection="slack/workspace", channels=["C0SUPPORT1"]))

    assert saved.state == TriggerState.ERROR.value
    assert saved.last_error == message
    async with session_scope() as session:
        owner = await session.get(User, trigger_owner)
        stored = await session.get(Trigger, saved.id)
        shown = await present_one(session, owner, stored)

    assert shown.state == TriggerState.ERROR.value
    assert shown.last_error == message
    assert shown.last_error_code == code


# --------------------------------------------------------------------------- #
# Enabling
# --------------------------------------------------------------------------- #


async def _enable(trigger_id) -> Trigger:
    async with session_scope() as session:
        row = await session.get(Trigger, trigger_id)
        return await get_trigger_service().enable(session, row=row)


async def test_enabling_arms_a_ready_slack_trigger(trigger_owner, owned_flow) -> None:
    connection_id = await fx.make_oauth_connection(trigger_owner)
    row = await _save(owned_flow, trigger_owner, _node(connection=f"slack/{await _connection_name(connection_id)}"))

    enabled = await _enable(row.id)

    assert enabled.state == TriggerState.ACTIVE.value


async def test_listening_for_a_sample_arms_a_saved_slack_trigger_until_it_is_disarmed(
    trigger_owner, owned_flow
) -> None:
    """The enable path arms it for the window, and disarming puts it back where the save left it."""
    from langflow.services.triggers import capture

    connection_id = await fx.make_oauth_connection(trigger_owner)
    row = await _save(owned_flow, trigger_owner, _node(connection=f"slack/{await _connection_name(connection_id)}"))
    assert row.state == TriggerState.PENDING.value

    async with session_scope() as session:
        started, _ = await capture.start_capture(session, trigger_id=row.id, user_id=trigger_owner, timeout_s=600)
    assert started.mode == "sample_only"
    async with session_scope() as session:
        assert (await session.get(Trigger, row.id)).state == TriggerState.ACTIVE.value
        assert await capture.cancel_capture(session, trigger_id=row.id) is not None
        assert await capture.disarm_trigger(session, trigger_id=row.id) is True

    async with session_scope() as session:
        assert (await session.get(Trigger, row.id)).state == TriggerState.PENDING.value


async def test_a_save_that_breaks_and_fixes_a_slack_trigger_listening_for_a_sample_never_turns_it_on(
    trigger_owner, owned_flow
) -> None:
    """A save heals ``error`` back to ``active`` because only an owner arms a trigger. A sample window did not.

    The broken save takes the armed trigger out of service and ends the window.
    The disarm returns it to ``pending`` with the reason, so the fixing save
    clears the reason and leaves it off, as it does for any pending trigger.
    """
    from langflow.services.triggers import capture

    await fx.make_oauth_connection(trigger_owner, name="workspace")
    node = _node(connection="slack/workspace")
    row = await _save(owned_flow, trigger_owner, node)
    async with session_scope() as session:
        started, _ = await capture.start_capture(session, trigger_id=row.id, user_id=trigger_owner, timeout_s=600)
    assert started.restore_state == TriggerState.PENDING.value
    async with session_scope() as session:
        assert (await session.get(Trigger, row.id)).state == TriggerState.ACTIVE.value
        connection = (await session.exec(select(Connection).where(Connection.name == "workspace"))).one()
        await session.delete(connection)

    broken = await _save(owned_flow, trigger_owner, node)
    assert broken.state == TriggerState.ERROR.value
    assert await capture.end_stale_captures() == 1
    assert await capture.disarm_ended_captures() == 1

    async with session_scope() as session:
        disarmed = await session.get(Trigger, row.id)
        shown = await present_one(session, await session.get(User, trigger_owner), disarmed)
    assert shown.state == TriggerState.PENDING.value
    assert "no Slack connection named" in shown.last_error
    assert shown.reason == "config_invalid"

    await fx.make_oauth_connection(trigger_owner, name="workspace")
    fixed = await _save(owned_flow, trigger_owner, node)
    assert fixed.state == TriggerState.PENDING.value
    assert fixed.last_error is None


async def test_a_slack_trigger_that_could_not_run_cannot_listen_for_a_sample(trigger_owner, owned_flow) -> None:
    """Arming for a sample refuses exactly what enabling refuses, and leaves the trigger as saved."""
    from langflow.services.triggers import capture
    from langflow.services.triggers.error_codes import TriggerErrorCode

    connection_id = await fx.make_oauth_connection(trigger_owner)
    row = await _save(owned_flow, trigger_owner, _node(connection=f"slack/{await _connection_name(connection_id)}"))
    async with session_scope() as session:
        connection = await session.get(Connection, connection_id)
        connection.allow_non_interactive = False
        session.add(connection)

    with pytest.raises(ValueError, match="Allow background runs") as refused:
        async with session_scope() as session:
            await capture.start_capture(session, trigger_id=row.id, user_id=trigger_owner, timeout_s=600)

    assert refusal_detail(refused.value)["code"] == TriggerErrorCode.BACKGROUND_RUNS_NOT_ALLOWED.value
    async with session_scope() as session:
        assert (await session.get(Trigger, row.id)).state == TriggerState.PENDING.value


@pytest.mark.parametrize(
    ("setup", "fragment", "code"),
    [
        ("no_consent", "Allow background runs", "background_runs_not_allowed"),
        ("revoked", "revoked or expired", "connection_unusable"),
        ("missing_scope", "missing channels:history", None),
        ("unarmable", "Choose a Slack connection", None),
    ],
)
async def test_enabling_refuses_a_trigger_that_could_not_run(
    trigger_owner, owned_flow, setup: str, fragment: str, code: str | None
) -> None:
    connection_id = await fx.make_oauth_connection(trigger_owner)
    node = _node(connection=f"slack/{await _connection_name(connection_id)}")
    if setup == "unarmable":
        node = _node()
    row = await _save(owned_flow, trigger_owner, node)
    async with session_scope() as session:
        connection = await session.get(Connection, connection_id)
        if setup == "no_consent":
            connection.allow_non_interactive = False
        elif setup == "revoked":
            connection.status = "revoked"
        elif setup == "missing_scope":
            connection.granted_scopes = ["chat:write"]
        session.add(connection)

    with pytest.raises(ValueError, match=fragment) as refused:
        await _enable(row.id)
    # The UI shows a coded refusal in the reader's language.
    assert refusal_detail(refused.value)["code"] == code
    async with session_scope() as session:
        assert (await session.get(Trigger, row.id)).state == TriggerState.PENDING.value


async def test_enabling_refuses_filters_the_last_save_rejected(trigger_owner, owned_flow) -> None:
    """A rejected save stores the filters as entered; arming them would make a trigger that never fires."""
    connection_id = await fx.make_oauth_connection(trigger_owner)
    node = _node(connection=f"slack/{await _connection_name(connection_id)}", channels=["general"])
    row = await _save(owned_flow, trigger_owner, node)
    assert row.state == TriggerState.PENDING.value
    assert "conversation IDs" in row.last_error

    with pytest.raises(ValueError, match="conversation IDs"):
        await _enable(row.id)

    async with session_scope() as session:
        stored = await session.get(Trigger, row.id)
    assert stored.state == TriggerState.PENDING.value
    assert "conversation IDs" in stored.last_error


async def test_enabling_on_a_replaced_connection_forgets_the_old_app(trigger_owner, owned_flow) -> None:
    original = await fx.make_app_token_connection(trigger_owner, name="workspace")
    row = await _save(owned_flow, trigger_owner, _node(connection="slack/workspace"))
    await _update_trigger(row.id, provider_state={SLACK_PROVIDER_STATE_APP_ID: fx.APP_ID})
    async with session_scope() as session:
        await session.delete(await session.get(Connection, original))
    replacement = await fx.make_app_token_connection(trigger_owner, name="workspace")

    enabled = await _enable(row.id)

    assert enabled.connection_id == replacement
    assert SLACK_PROVIDER_STATE_APP_ID not in enabled.provider_state


async def test_a_mentions_only_trigger_needs_only_the_mention_scope(trigger_owner, owned_flow) -> None:
    connection_id = await fx.make_oauth_connection(trigger_owner)
    async with session_scope() as session:
        connection = await session.get(Connection, connection_id)
        connection.granted_scopes = ["app_mentions:read", "chat:write"]
        session.add(connection)
    row = await _save(
        owned_flow,
        trigger_owner,
        _node(connection=f"slack/{await _connection_name(connection_id)}", mentions_only=True),
    )

    assert (await _enable(row.id)).state == TriggerState.ACTIVE.value
