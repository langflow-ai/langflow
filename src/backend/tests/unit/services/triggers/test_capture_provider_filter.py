"""A capture only takes an event the trigger would run.

The capture claim sits after the provider's own delivery filter, so an event
GitLab sends but the trigger drops (a bot actor, here) never becomes a sample.
"""

import pytest
from langflow.services.auth.utils import decrypt_api_key
from langflow.services.database.models.trigger.model import Trigger, TriggerCapture
from langflow.services.database.models.trigger.schemas import TriggerCaptureState
from langflow.services.deps import session_scope
from langflow.services.triggers import capture, dispatcher
from langflow.services.triggers.service import TriggerService

from tests.unit.services.triggers.test_gitlab_lifecycle import connection, gitlab, reconcile  # noqa: F401
from tests.unit.services.triggers.test_gitlab_provider import payload, signed

pytestmark = pytest.mark.no_blockbuster


async def test_an_event_the_provider_drops_is_not_captured(
    gitlab,  # noqa: F811
    trigger_owner,
    owned_flow,
    client,
    fake_background_service,
):
    await connection(trigger_owner)
    trigger = await reconcile(owned_flow, trigger_owner)
    async with session_scope() as session:
        row = await session.get(Trigger, trigger.id)
        row.config = {**row.config, "include_bot_events": False}
        await TriggerService().enable_and_activate(session, row=row)
        secret = decrypt_api_key(row.signing_secret_encrypted)
        public_id = row.public_id
    async with session_scope() as session:
        started, _ = await capture.start_capture(session, trigger_id=trigger.id, user_id=trigger_owner, timeout_s=600)

    gitlab.actor_bot = True
    dropped = signed(payload("gitlab.issue"), secret=secret, message_id="bot-message")
    response = await client.post(
        f"/api/v1/triggers/ingress/gitlab/{public_id}", content=dropped.body, headers=dropped.headers
    )
    assert response.status_code == 202
    assert await dispatcher.run_once(owner="capture-filter") == 0
    assert fake_background_service.submits == []
    async with session_scope() as session:
        assert (await session.get(TriggerCapture, started.id)).state == TriggerCaptureState.LISTENING.value

    gitlab.actor_bot = False
    human = payload("gitlab.issue")
    human["object_attributes"] = {**human["object_attributes"], "updated_at": "2026-10-22T00:05:00Z"}
    kept = signed(human, secret=secret, message_id="human-message")
    response = await client.post(
        f"/api/v1/triggers/ingress/gitlab/{public_id}", content=kept.body, headers=kept.headers
    )
    assert response.status_code == 202
    assert await dispatcher.run_once(owner="capture-filter") == 1
    assert len(fake_background_service.submits) == 1
    async with session_scope() as session:
        captured = await session.get(TriggerCapture, started.id)
        assert captured.state == TriggerCaptureState.CAPTURED.value
        assert captured.event_id is not None
