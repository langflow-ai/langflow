"""A token Meta rejects expires the connection and moves its trigger to Needs reconnect."""

import hashlib
import hmac
import json
from copy import deepcopy

import anyio
import httpx
import lfx_whatsapp
import pytest
from langflow.services.database.models.connection.model import Connection
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.trigger.model import Trigger, TriggerEvent
from langflow.services.database.models.user.model import UserRead
from langflow.services.deps import get_background_execution_service, session_scope
from langflow.services.triggers import dispatcher
from langflow.services.triggers.reconciliation import reconcile_flow_triggers
from langflow.services.triggers.source_cleanup import run_cleanup_pass
from lfx.graph import Graph
from lfx.integrations.errors import AuthExpiredError
from lfx.interface import components
from lfx.utils.flow_validation import _compute_code_hash
from lfx_whatsapp import WhatsAppOnEventTriggerComponent, WhatsAppReplyComponent
from sqlmodel import select

from .support import operator
from .test_events import SECRET, payload
from .test_runtime import connection, installed, reconcile

__all__ = ["installed", "operator"]
pytestmark = pytest.mark.no_blockbuster

RECONNECT_MESSAGE = "The connection is no longer authorized. Reconnect it to resume this trigger."
_CLASSES = {"whatsapp-source": "WhatsAppOnEventTriggerComponent", "whatsapp-reply": "WhatsAppReplyComponent"}


@pytest.fixture
def rejected(installed, monkeypatch):  # noqa: ARG001
    """Graph operations on which Meta rejects the saved token with error code 190.

    Meta answers a token check with HTTP 200 and names the invalid token in the
    payload. Every other operation gets HTTP 401.
    """
    accept = lfx_whatsapp._client.httpx.AsyncHTTPTransport().handler
    operations: set[str] = set()

    def graph(request):
        operation = request.url.path.rsplit("/", 1)[-1]
        if operation not in operations:
            return accept(request)
        if operation == "debug_token":
            return httpx.Response(200, json={"data": {"is_valid": False, "error": {"code": 190}}})
        return httpx.Response(401, json={"error": {"code": 190}})

    monkeypatch.setattr("lfx_whatsapp._client.httpx.AsyncHTTPTransport", lambda **_kwargs: httpx.MockTransport(graph))
    return operations


async def _flow(owner_id):
    async with session_scope() as session:
        flow = Flow(name="whatsapp-token-rejection", user_id=owner_id, data={"nodes": [], "edges": []})
        session.add(flow)
        await session.flush()
        return flow.id


async def _reply_trigger(flow_id, owner_id, monkeypatch):
    """Save a trigger-to-reply canvas that the real background run can build."""
    source = WhatsAppOnEventTriggerComponent(_id="whatsapp-source", connection="whatsapp/business")
    reply = WhatsAppReplyComponent(_id="whatsapp-reply", connection="whatsapp/business", text="Reply").set(
        event=source.build_event
    )
    data = Graph(start=source, end=reply).dump()["data"]
    types = {}
    for node in data["nodes"]:
        node["data"]["type"] = f"ext:whatsapp:{_CLASSES[node['id']]}@official"
        template = deepcopy(node["data"]["node"])
        template["metadata"] = {
            **(template.get("metadata") or {}),
            "code_hash": _compute_code_hash(template["template"]["code"]["value"]),
        }
        types[node["data"]["type"]] = template
    cache = components.ComponentCache()
    cache.all_types_dict = {"whatsapp": types}
    cache.all_types_ready = True
    monkeypatch.setattr(components, "component_cache", cache)
    async with session_scope() as session:
        flow = await session.get(Flow, flow_id)
        flow.data = data
        session.add(flow)
        await reconcile_flow_triggers(session, flow_id=flow_id, owner_id=owner_id, flow_data=data)
        return (await session.exec(select(Trigger).where(Trigger.flow_id == flow_id))).one()


async def _connection_status(connection_id):
    async with session_scope() as session:
        return (await session.get(Connection, connection_id)).status


async def _read(client, headers, trigger_id):
    response = await client.get(f"/api/v1/triggers/{trigger_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _assert_reconnect_then_resume(client, headers, *, trigger_id, connection_id):
    """The row offers Reconnect, a new token makes it Ready to resume, and Resume re-arms it."""
    assert await _connection_status(connection_id) == "expired"
    row = await _read(client, headers, trigger_id)
    assert row["state"] == "needs_reconnect"
    assert row["reason"] == "needs_reconnect"
    assert "reconnect" in row["allowed_actions"]
    assert "resume" not in row["allowed_actions"]

    renewed = await client.post(
        f"/api/v1/connections/{connection_id}/token",
        headers=headers,
        json={"credentials": {"access_token": "synthetic-replacement-token"}, "allow_non_interactive": True},
    )
    assert renewed.status_code == 200, renewed.text
    assert await _connection_status(connection_id) == "ready"
    row = await _read(client, headers, trigger_id)
    assert row["reason"] == "ready_to_resume"
    assert "resume" in row["allowed_actions"]
    assert "reconnect" not in row["allowed_actions"]

    resumed = await client.post(f"/api/v1/triggers/{trigger_id}/enable", headers=headers)
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["state"] == "active"
    assert resumed.json()["last_error"] is None


async def test_reply_rejected_by_meta_expires_the_connection_and_asks_to_reconnect(
    rejected, client, active_user, logged_in_headers, monkeypatch
):
    """Meta rejects the token while the flow replies: the run fails and the trigger stops looking armed."""
    created = await connection(active_user.id)
    flow_id = await _flow(active_user.id)
    trigger = await _reply_trigger(flow_id, active_user.id, monkeypatch)
    enabled = await client.post(f"/api/v1/triggers/{trigger.id}/enable", headers=logged_in_headers)
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["state"] == "active"

    rejected.add("messages")
    body = json.dumps(payload()).encode()
    signed = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    delivered = await client.post(
        f"/api/v1/triggers/ingress/whatsapp/{trigger.public_id}", content=body, headers={"X-Hub-Signature-256": signed}
    )
    assert delivered.status_code == 200, delivered.text
    assert await dispatcher.run_once(owner="token-rejection") == 1
    async with session_scope() as session:
        event = (await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger.id))).one()
    with anyio.fail_after(60):
        async for _ in get_background_execution_service().events(
            event.job_id, last_event_id=None, user=UserRead.model_construct(id=active_user.id)
        ):
            pass
    async with session_scope() as session:
        assert await dispatcher.reconcile_dispatched(session) == 1

    events = await client.get(f"/api/v1/triggers/{trigger.id}/events", headers=logged_in_headers)
    assert events.status_code == 200, events.text
    [failed] = events.json()
    assert failed["state"] == "failed"
    assert failed["error"] == "job_failed"
    assert failed["error_detail"] == AuthExpiredError(provider="whatsapp").message

    rejected.clear()
    await _assert_reconnect_then_resume(client, logged_in_headers, trigger_id=trigger.id, connection_id=created.id)


async def test_resume_rejected_by_meta_asks_to_reconnect_instead_of_reporting_an_activation_error(
    rejected, client, active_user, logged_in_headers
):
    """Resume and the row agree: the token was rejected, so the owner is asked to reconnect."""
    created = await connection(active_user.id)
    trigger = await reconcile(await _flow(active_user.id), active_user.id)
    for action in ("enable", "disable"):
        response = await client.post(f"/api/v1/triggers/{trigger.id}/{action}", headers=logged_in_headers)
        assert response.status_code == 200, response.text
    assert await run_cleanup_pass() == 1

    rejected.add("debug_token")
    refused = await client.post(f"/api/v1/triggers/{trigger.id}/enable", headers=logged_in_headers)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["message"] == RECONNECT_MESSAGE
    assert (await _read(client, logged_in_headers, trigger.id))["last_error"] == RECONNECT_MESSAGE

    rejected.clear()
    await _assert_reconnect_then_resume(client, logged_in_headers, trigger_id=trigger.id, connection_id=created.id)


async def test_pause_that_lands_before_the_recovery_is_kept(rejected, client, active_user, logged_in_headers):  # noqa: ARG001
    """The recovery reads the trigger's current state, so it never replaces a Pause with Needs reconnect."""
    created = await connection(active_user.id)
    trigger = await reconcile(await _flow(active_user.id), active_user.id)
    enabled = await client.post(f"/api/v1/triggers/{trigger.id}/enable", headers=logged_in_headers)
    assert enabled.status_code == 200, enabled.text

    async with session_scope() as session:
        # Keep the row loaded, as the reconciler does, so the session holds the state it read before the Pause.
        loaded = await session.get(Trigger, trigger.id)
        assert loaded.state == "active"
        await session.commit()
        async with session_scope() as other:
            paused = await other.get(Trigger, trigger.id)
            paused.state = "paused"
            saved = await other.get(Connection, created.id)
            saved.status = "expired"
            other.add_all([paused, saved])
        await dispatcher._reconnect_after_rejected_whatsapp_token(session, trigger_id=trigger.id)

    assert (await _read(client, logged_in_headers, trigger.id))["state"] == "paused"
