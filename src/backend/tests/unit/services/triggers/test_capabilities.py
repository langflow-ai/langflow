"""What the server tells a client it may do with a trigger, and why not.

The triggers settings page and the node badge render ``allowed_actions``,
``blocked_actions`` and ``reason`` as given; they never re-derive permission
from ``state``. These tests pin that vocabulary so a change to it is a
deliberate contract change, not a side effect.

Pure function, no database: the inputs are a trigger row and what the caller
may do on the trigger's flow.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from langflow.services.database.models.trigger.model import Trigger
from langflow.services.database.models.trigger.schemas import TriggerAction, TriggerReason
from langflow.services.triggers.capabilities import TriggerCaller, trigger_capabilities, trigger_reason
from langflow.services.triggers.error_codes import INVALID_CRON_ERROR
from langflow.services.triggers.reconciliation import NODE_REMOVED_ERROR, SOURCE_SETTINGS_CHANGED_ERROR

FULL = TriggerCaller(can_write=True, can_execute=True, owns_connection=True)
READER = TriggerCaller(can_write=False, can_execute=False, owns_connection=False)

A = TriggerAction
R = TriggerReason


VALID_SCHEDULE = {"cron": "*/5 * * * *", "timezone": "UTC"}
PASSED_ONCE = {"run_at": "2020-01-01T08:00", "timezone": "UTC"}


def _row(state: str = "active", *, kind: str = "schedule", config: dict | None = None, **fields) -> Trigger:
    if config is None:
        config = dict(VALID_SCHEDULE) if kind == "schedule" else {}
    return Trigger(
        flow_id=uuid4(),
        user_id=uuid4(),
        name="trigger",
        kind=kind,
        config=config,
        provider_state={},
        state=state,
        concurrency_limit=1,
        max_attempts=5,
        **fields,
    )


def _slack(state: str, **fields) -> Trigger:
    return _row(state, kind="slack.message", provider="slack", connection_id=uuid4(), **fields)


def test_a_healthy_schedule_offers_pause_test_replay_and_delete() -> None:
    caps = trigger_capabilities(_row("active"), caller=FULL)

    assert caps.reason is None
    assert caps.allowed_actions == (A.PAUSE, A.TEST, A.REPLAY, A.DELETE)
    # Resume is not applicable to a running trigger, and a schedule has no
    # connection to reconnect and no secret to rotate, so none of them appear.
    assert caps.blocked_actions == {}


def test_a_paused_trigger_offers_resume_and_explains_why_test_is_off() -> None:
    """A test or replay on a paused trigger would be retired, never run."""
    caps = trigger_capabilities(_row("paused"), caller=FULL)

    assert caps.reason is R.PAUSED
    assert caps.allowed_actions == (A.RESUME, A.DELETE)
    assert caps.blocked_actions == {A.TEST: R.PAUSED, A.REPLAY: R.PAUSED}


def test_an_admin_pause_is_a_distinct_reason_the_owner_can_still_resume() -> None:
    caps = trigger_capabilities(_row("paused", admin_paused_at=datetime.now(timezone.utc)), caller=FULL)

    assert caps.reason is R.PAUSED_BY_ADMIN
    assert A.RESUME in caps.allowed_actions
    assert caps.blocked_actions == {A.TEST: R.PAUSED_BY_ADMIN, A.REPLAY: R.PAUSED_BY_ADMIN}


def test_a_trigger_whose_node_was_removed_cannot_be_resumed() -> None:
    """Nothing on the canvas would run, so resuming would only arm failures."""
    caps = trigger_capabilities(_row("paused", last_error=NODE_REMOVED_ERROR), caller=FULL)

    assert caps.reason is R.NODE_REMOVED
    assert caps.allowed_actions == (A.DELETE,)
    assert caps.blocked_actions == {A.RESUME: R.NODE_REMOVED, A.TEST: R.NODE_REMOVED, A.REPLAY: R.NODE_REMOVED}


def test_a_reader_is_told_the_node_is_gone_not_that_they_lack_permission() -> None:
    """A state reason outranks a caller reason."""
    caps = trigger_capabilities(_row("paused", last_error=NODE_REMOVED_ERROR), caller=READER)

    assert caps.blocked_actions[A.RESUME] is R.NODE_REMOVED


def test_a_stale_admin_marker_on_a_running_trigger_is_ignored() -> None:
    """The marker only explains a pause; it never outlives the pause it explains."""
    row = _row("active", admin_paused_at=datetime.now(timezone.utc))
    assert trigger_reason(row) is None


@pytest.mark.parametrize("state", ["active", "pending", "needs_reconnect", "error", "expired", "dead"])
def test_any_write_of_another_state_releases_the_admin_marker(state) -> None:
    """Enforced on the model: the dispatcher and listeners write ``state`` directly, not through the service."""
    row = _row("paused", admin_paused_at=datetime.now(timezone.utc))

    row.state = state

    assert row.admin_paused_at is None


def test_re_pausing_keeps_the_admin_marker() -> None:
    row = _row("paused", admin_paused_at=datetime.now(timezone.utc))
    row.state = "paused"
    assert row.admin_paused_at is not None


@pytest.mark.parametrize(
    ("state", "last_error", "expected"),
    [
        pytest.param("pending", None, R.PENDING, id="pending"),
        pytest.param("pending", "Cron expression is invalid", R.CONFIG_INVALID, id="pending-with-error"),
        pytest.param("active", None, None, id="active"),
        pytest.param("active", "listener could not connect", R.DEGRADED, id="active-with-error"),
        pytest.param("paused", None, R.PAUSED, id="paused"),
        pytest.param("paused", "Cron expression is invalid", R.PAUSED, id="paused-with-config-error"),
        pytest.param("paused", NODE_REMOVED_ERROR, R.NODE_REMOVED, id="node-removed"),
        pytest.param("paused", SOURCE_SETTINGS_CHANGED_ERROR, R.SOURCE_SETTINGS_CHANGED, id="source-changed"),
        pytest.param("error", "boom", R.ERROR, id="error"),
        pytest.param("needs_reconnect", "token revoked", R.NEEDS_RECONNECT, id="needs-reconnect"),
        pytest.param("needs_reconnect", "connection_not_authorized", R.CONSENT_REQUIRED, id="consent"),
        pytest.param("expired", None, R.EXPIRED, id="expired"),
        pytest.param("dead", "terminal failure", R.DEAD, id="dead"),
    ],
)
def test_every_state_maps_to_one_stable_reason(state, last_error, expected) -> None:
    assert trigger_reason(_row(state, last_error=last_error)) is expected


@pytest.mark.parametrize("kind", ["whatsapp.event", "whatsapp.message.failed"])
def test_whatsapp_waiting_for_manual_resume_is_not_a_pending_subscription(kind) -> None:
    """Every WhatsApp trigger shares the receiver, so the rule follows the provider, not one kind."""
    row = _row("pending", kind=kind, provider="whatsapp", public_id="saved-before-resume")
    caps = trigger_capabilities(row, caller=FULL)
    assert caps.reason is R.READY_TO_RESUME
    assert A.RESUME in caps.allowed_actions
    assert (
        trigger_reason(_row("pending", kind=kind, provider="whatsapp", last_error="invalid sender")) is R.CONFIG_INVALID
    )
    row.signing_secret_encrypted = "encrypted-activation-proof"  # noqa: S105  # pragma: allowlist secret
    assert trigger_reason(row) is R.PENDING


def test_missing_consent_routes_to_reconnect_not_an_oauth_loop() -> None:
    """``consent_required`` tells the UI to open the background-runs switch (B9)."""
    caps = trigger_capabilities(_slack("needs_reconnect", last_error="connection_not_authorized"), caller=FULL)

    assert caps.reason is R.CONSENT_REQUIRED
    assert A.RECONNECT in caps.allowed_actions
    assert caps.blocked_actions[A.RESUME] is R.CONSENT_REQUIRED


def test_a_restored_connection_offers_resume_instead_of_reconnect() -> None:
    caps = trigger_capabilities(
        _slack("needs_reconnect", last_error="token revoked"), caller=FULL, recovery_reason=R.READY_TO_RESUME
    )

    assert caps.reason is R.READY_TO_RESUME
    assert A.RESUME in caps.allowed_actions
    assert caps.blocked_actions[A.RECONNECT] is R.RECONNECT_NOT_NEEDED


def test_a_restored_connection_does_not_grant_flow_write_permission() -> None:
    caps = trigger_capabilities(
        _slack("needs_reconnect", last_error="token revoked"), caller=READER, recovery_reason=R.READY_TO_RESUME
    )

    assert caps.blocked_actions[A.RESUME] is R.INSUFFICIENT_PERMISSION
    assert A.RECONNECT not in caps.allowed_actions


def test_resume_waits_for_a_usable_connection() -> None:
    caps = trigger_capabilities(_slack("needs_reconnect", last_error="token revoked"), caller=FULL)

    assert caps.blocked_actions[A.RESUME] is R.NEEDS_RECONNECT
    assert A.RECONNECT in caps.allowed_actions


def test_only_the_connection_owner_may_reconnect() -> None:
    editor = TriggerCaller(can_write=True, can_execute=True, owns_connection=False)
    caps = trigger_capabilities(_slack("needs_reconnect", last_error="token revoked"), caller=editor)

    assert A.RECONNECT not in caps.allowed_actions
    assert caps.blocked_actions[A.RECONNECT] is R.NOT_CONNECTION_OWNER


def test_reconnect_on_a_healthy_provider_trigger_explains_itself() -> None:
    caps = trigger_capabilities(_slack("active"), caller=FULL)

    assert caps.blocked_actions[A.RECONNECT] is R.RECONNECT_NOT_NEEDED


def test_a_dead_trigger_can_only_be_deleted() -> None:
    caps = trigger_capabilities(_row("dead", last_error="terminal failure"), caller=FULL)

    assert caps.reason is R.DEAD
    assert caps.allowed_actions == (A.DELETE,)
    assert caps.blocked_actions == {A.RESUME: R.DEAD, A.TEST: R.DEAD, A.REPLAY: R.DEAD}


def test_only_inbound_webhooks_offer_secret_rotation() -> None:
    assert A.ROTATE_SECRET in trigger_capabilities(_row(kind="inbound_webhook"), caller=FULL).allowed_actions
    assert A.ROTATE_SECRET not in trigger_capabilities(_slack("active"), caller=FULL).allowed_actions


def test_a_reader_sees_every_control_blocked_by_permission() -> None:
    caps = trigger_capabilities(_row("active", kind="inbound_webhook"), caller=READER)

    assert caps.allowed_actions == ()
    assert caps.blocked_actions == {
        A.PAUSE: R.INSUFFICIENT_PERMISSION,
        A.TEST: R.INSUFFICIENT_PERMISSION,
        A.LISTEN: R.INSUFFICIENT_PERMISSION,
        A.REPLAY: R.INSUFFICIENT_PERMISSION,
        A.DELETE: R.INSUFFICIENT_PERMISSION,
        A.ROTATE_SECRET: R.INSUFFICIENT_PERMISSION,
    }


def test_execute_without_write_runs_but_does_not_manage() -> None:
    runner = TriggerCaller(can_write=False, can_execute=True, owns_connection=False)
    caps = trigger_capabilities(_row("active"), caller=runner)

    assert caps.allowed_actions == (A.TEST, A.REPLAY)
    assert caps.blocked_actions == {A.PAUSE: R.INSUFFICIENT_PERMISSION, A.DELETE: R.INSUFFICIENT_PERMISSION}


def test_a_state_reason_wins_over_a_permission_reason() -> None:
    """A reader looking at a dead trigger learns it is dead, not that they lack access."""
    caps = trigger_capabilities(_row("dead"), caller=READER)

    assert caps.blocked_actions[A.TEST] is R.DEAD
    assert caps.blocked_actions[A.DELETE] is R.INSUFFICIENT_PERMISSION


def test_a_schedule_with_an_invalid_cron_cannot_be_resumed() -> None:
    """The enable route refuses the cron, so resume is blocked rather than offered."""
    row = _row("pending", config={"cron": "not a cron", "timezone": "UTC"}, last_error=INVALID_CRON_ERROR)

    caps = trigger_capabilities(row, caller=FULL)

    assert caps.reason is R.CONFIG_INVALID
    assert caps.allowed_actions == (A.PAUSE, A.TEST, A.REPLAY, A.DELETE)
    assert caps.blocked_actions == {A.RESUME: R.CONFIG_INVALID}


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({"cron": "not a cron", "timezone": "UTC"}, id="invalid-cron"),
        pytest.param({"cron": "0 0 31 2 *", "timezone": "UTC"}, id="cron-never-matches"),
        pytest.param({"cron": "*/5 * * * *", "timezone": "Mars/Olympus"}, id="unknown-timezone"),
        pytest.param({"cron": "", "timezone": "UTC"}, id="unusable-pick"),
        pytest.param({"run_at": "9999-12-31T23:59", "timezone": "America/New_York"}, id="run-at-out-of-range"),
    ],
)
def test_resume_is_blocked_whenever_enable_would_refuse_the_schedule(config) -> None:
    """Pausing clears the stored reason, so the schedule itself is what decides, not ``last_error``."""
    caps = trigger_capabilities(_row("paused", config=config), caller=FULL)

    assert caps.blocked_actions[A.RESUME] is R.CONFIG_INVALID
    assert A.RESUME not in caps.allowed_actions


@pytest.mark.parametrize("state", ["paused", "pending"])
def test_a_run_once_schedule_in_the_past_says_so_instead_of_inviting_a_resume(state) -> None:
    caps = trigger_capabilities(_row(state, config=PASSED_ONCE), caller=FULL)

    assert caps.reason is R.RUN_AT_PASSED
    assert caps.blocked_actions[A.RESUME] is R.RUN_AT_PASSED


def test_an_admin_pause_stays_visible_when_the_run_once_time_passes() -> None:
    """The owner must still learn who stopped the trigger; the blocked resume carries the other half."""
    row = _row("paused", config=PASSED_ONCE, admin_paused_at=datetime.now(timezone.utc))

    caps = trigger_capabilities(row, caller=FULL)

    assert caps.reason is R.PAUSED_BY_ADMIN
    assert caps.blocked_actions[A.RESUME] is R.RUN_AT_PASSED


def test_a_paused_schedule_that_cannot_be_resumed_does_not_invite_a_resume() -> None:
    caps = trigger_capabilities(_row("paused", config={"cron": "not a cron", "timezone": "UTC"}), caller=FULL)

    assert caps.reason is R.CONFIG_INVALID


def test_a_run_once_schedule_that_already_ran_stays_healthy_while_active() -> None:
    assert trigger_capabilities(_row("active", config=PASSED_ONCE), caller=FULL).reason is None


def test_a_future_run_once_schedule_can_be_resumed() -> None:
    caps = trigger_capabilities(_row("paused", config={"run_at": "2999-01-01T08:00", "timezone": "UTC"}), caller=FULL)

    assert A.RESUME in caps.allowed_actions


def test_a_reader_is_told_the_schedule_is_invalid_not_that_they_lack_permission() -> None:
    caps = trigger_capabilities(_row("paused", config={"cron": "not a cron", "timezone": "UTC"}), caller=READER)

    assert caps.blocked_actions[A.RESUME] is R.CONFIG_INVALID


def test_a_removed_node_still_explains_a_blocked_resume_before_the_schedule() -> None:
    """The route checks the node first, so its reason is the one shown."""
    row = _row("paused", config={"cron": "not a cron", "timezone": "UTC"}, last_error=NODE_REMOVED_ERROR)

    assert trigger_capabilities(row, caller=FULL).blocked_actions[A.RESUME] is R.NODE_REMOVED


def test_an_active_trigger_with_no_listener_says_so_and_keeps_its_actions() -> None:
    """The trigger is armed, so nothing that manages it is refused; it just cannot be reached yet.

    Listening is the one exception: a window opened with no listener running
    could only time out, so the start route refuses it and so does this answer.
    """
    healthy = trigger_capabilities(_slack("active"), caller=FULL)
    unheard = trigger_capabilities(_slack("active"), caller=FULL, listener_unavailable=True)

    assert healthy.reason is None
    assert unheard.reason is R.LISTENER_UNAVAILABLE
    assert A.LISTEN in healthy.allowed_actions
    assert unheard.allowed_actions == tuple(action for action in healthy.allowed_actions if action is not A.LISTEN)
    assert unheard.blocked_actions == {**healthy.blocked_actions, A.LISTEN: R.LISTENER_UNAVAILABLE}


def test_no_listener_outranks_an_earlier_listening_problem() -> None:
    row = _slack("active", last_error="listener could not connect")

    assert trigger_reason(row) is R.DEGRADED
    assert trigger_reason(row, listener_unavailable=True) is R.LISTENER_UNAVAILABLE


@pytest.mark.parametrize(
    ("state", "expected"),
    [("pending", R.PENDING), ("paused", R.PAUSED), ("needs_reconnect", R.NEEDS_RECONNECT), ("dead", R.DEAD)],
)
def test_a_stopped_trigger_keeps_its_own_reason_whatever_the_listener_does(state, expected) -> None:
    """A listener only reads ``active`` triggers, so its absence explains nothing else."""
    assert trigger_reason(_slack(state), listener_unavailable=True) is expected


# --------------------------------------------------------------------------- #
# Listening for a real event
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("kind", ["schedule", "listener_selftest"])
def test_kinds_without_provider_events_never_offer_listening(kind) -> None:
    """Absent, like ``rotate_secret`` on a non-webhook: there is nothing for the UI to render."""
    for capture_open in (False, True):
        caps = trigger_capabilities(_row("active", kind=kind), caller=FULL, capture_open=capture_open)
        assert A.LISTEN not in caps.allowed_actions
        assert A.LISTEN not in caps.blocked_actions
        assert A.STOP_LISTENING not in caps.allowed_actions
        assert A.STOP_LISTENING not in caps.blocked_actions


def test_an_active_webhook_offers_listen_after_test() -> None:
    caps = trigger_capabilities(_row("active", kind="inbound_webhook"), caller=FULL)

    assert caps.allowed_actions == (A.PAUSE, A.TEST, A.LISTEN, A.REPLAY, A.DELETE, A.ROTATE_SECRET)
    assert A.STOP_LISTENING not in caps.blocked_actions


def test_an_open_capture_swaps_listen_for_stop_listening() -> None:
    caps = trigger_capabilities(_row("active", kind="inbound_webhook"), caller=FULL, capture_open=True)

    assert A.STOP_LISTENING in caps.allowed_actions
    assert A.LISTEN not in caps.allowed_actions
    assert A.LISTEN not in caps.blocked_actions


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        pytest.param(_slack("pending", last_error="bad channel"), R.CONFIG_INVALID, id="config-invalid"),
        pytest.param(_slack("paused", admin_paused_at=datetime.now(timezone.utc)), R.PAUSED_BY_ADMIN, id="admin"),
        pytest.param(_slack("paused", last_error=NODE_REMOVED_ERROR), R.NODE_REMOVED, id="node-removed"),
        pytest.param(_slack("needs_reconnect", last_error="token revoked"), R.NEEDS_RECONNECT, id="reconnect"),
        pytest.param(_slack("error", last_error="boom"), R.ERROR, id="error"),
        pytest.param(_slack("expired"), R.EXPIRED, id="expired"),
        pytest.param(_slack("dead"), R.DEAD, id="dead"),
    ],
)
def test_a_trigger_that_needs_a_fix_first_blocks_listen_with_its_state_reason(row, reason) -> None:
    """Only a state the owner chose can be armed for a sample; any other needs its own fix first."""
    caps = trigger_capabilities(row, caller=FULL)

    assert caps.blocked_actions[A.LISTEN] is reason


def test_a_state_reason_outranks_a_reader_on_listen() -> None:
    caps = trigger_capabilities(_slack("paused", admin_paused_at=datetime.now(timezone.utc)), caller=READER)

    assert caps.blocked_actions[A.LISTEN] is R.PAUSED_BY_ADMIN


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        pytest.param(_slack("pending"), R.PENDING, id="pending"),
        pytest.param(_slack("paused"), R.PAUSED, id="paused"),
        pytest.param(
            _slack("paused", last_error=SOURCE_SETTINGS_CHANGED_ERROR), R.SOURCE_SETTINGS_CHANGED, id="settings-changed"
        ),
        pytest.param(_row("pending", kind="whatsapp.event", provider="whatsapp"), R.READY_TO_RESUME, id="ready"),
    ],
)
def test_a_trigger_its_owner_left_off_offers_a_sample_only_listen(row, reason) -> None:
    """Listening arms it for the window only, so the state keeps its own reason until then."""
    caps = trigger_capabilities(row, caller=FULL)

    assert caps.reason is reason
    assert A.LISTEN in caps.allowed_actions
    assert A.RESUME in caps.allowed_actions


def test_a_sample_only_listen_needs_flow_write() -> None:
    caps = trigger_capabilities(_slack("paused"), caller=READER)

    assert caps.blocked_actions[A.LISTEN] is R.INSUFFICIENT_PERMISSION


def test_a_sample_only_listen_is_blocked_by_whatever_blocks_a_resume() -> None:
    """Arming for a sample takes the enable path, so a canvas that cannot resume cannot listen either."""
    caps = trigger_capabilities(_slack("paused"), caller=FULL, resume_block=R.MULTIPLE_TRIGGERS)

    assert caps.blocked_actions[A.LISTEN] is R.MULTIPLE_TRIGGERS
    assert caps.blocked_actions[A.RESUME] is R.MULTIPLE_TRIGGERS


def test_a_sample_only_listen_needs_a_running_listener_when_only_one_feeds_the_trigger() -> None:
    caps = trigger_capabilities(_slack("paused"), caller=FULL, listener_unavailable=True)

    assert caps.reason is R.PAUSED
    assert caps.blocked_actions[A.LISTEN] is R.LISTENER_UNAVAILABLE


def test_a_trigger_on_only_for_a_sample_says_so_and_offers_turning_it_on() -> None:
    """It is not on for the owner: resume turns it on for real, and pause is not offered."""
    caps = trigger_capabilities(_slack("active"), caller=FULL, sample_armed=True, capture_open=True)

    assert caps.reason is R.LISTENING_FOR_SAMPLE
    assert caps.allowed_actions == (A.RESUME, A.TEST, A.STOP_LISTENING, A.REPLAY, A.DELETE)
    assert A.PAUSE not in caps.blocked_actions


def test_a_trigger_on_only_for_a_sample_after_its_window_ended_offers_listening_again() -> None:
    caps = trigger_capabilities(_slack("active"), caller=FULL, sample_armed=True)

    assert caps.reason is R.LISTENING_FOR_SAMPLE
    assert A.LISTEN in caps.allowed_actions
    assert A.RESUME in caps.allowed_actions


def test_listening_again_on_a_trigger_held_for_a_sample_needs_a_running_listener() -> None:
    """The reason reads ``listening_for_sample``, but the start route still refuses with no listener."""
    caps = trigger_capabilities(_slack("active"), caller=FULL, sample_armed=True, listener_unavailable=True)

    assert caps.reason is R.LISTENING_FOR_SAMPLE
    assert caps.blocked_actions[A.LISTEN] is R.LISTENER_UNAVAILABLE


def test_listening_for_a_sample_outranks_every_other_reason_on_an_active_row() -> None:
    row = _slack("active", last_error="earlier failure")

    assert trigger_reason(row, listener_unavailable=True, sample_armed=True) is R.LISTENING_FOR_SAMPLE
    assert trigger_reason(_slack("paused"), sample_armed=True) is R.PAUSED


def test_listening_needs_flow_write_not_execute() -> None:
    runner = TriggerCaller(can_write=False, can_execute=True, owns_connection=False)
    editor = TriggerCaller(can_write=True, can_execute=False, owns_connection=False)

    assert trigger_capabilities(_slack("active"), caller=runner).blocked_actions[A.LISTEN] is R.INSUFFICIENT_PERMISSION
    assert A.LISTEN in trigger_capabilities(_slack("active"), caller=editor).allowed_actions
    stop = trigger_capabilities(_slack("active"), caller=runner, capture_open=True)
    assert stop.blocked_actions[A.STOP_LISTENING] is R.INSUFFICIENT_PERMISSION


def test_stop_listening_stays_available_after_the_trigger_stops() -> None:
    """Canceling only ends the window, so a paused trigger can still close one it left open."""
    caps = trigger_capabilities(_slack("paused"), caller=FULL, capture_open=True)

    assert A.STOP_LISTENING in caps.allowed_actions
