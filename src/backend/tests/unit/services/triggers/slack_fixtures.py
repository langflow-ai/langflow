"""Load the recorded Slack Events API bodies and wrap them for Socket Mode.

Kept as a plain module (not a conftest) so the API tests, the adapter tests and
the cross-track contract test all read the same files the same way.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from uuid import UUID

FIXTURES = Path(__file__).parent / "fixtures" / "slack"

TEAM_ID = "T0TEAM0001"
OTHER_TEAM_ID = "T0TEAM0002"
APP_ID = "A0APP00001"
BOT_USER_ID = "U0BOT00001"


def load(name: str) -> dict[str, Any]:
    """A fresh copy of one recorded body, so a test may mutate it freely."""
    return json.loads((FIXTURES / f"{name}.json").read_text())


def names() -> list[str]:
    return sorted(path.stem for path in FIXTURES.glob("*.json"))


def raw(name: str) -> bytes:
    """The body exactly as it would be POSTed: the bytes a signature covers."""
    return json.dumps(load(name), separators=(",", ":")).encode()


def socket_envelope(body: dict[str, Any], *, envelope_id: str, retry_attempt: int = 0) -> dict[str, Any]:
    """The Socket Mode frame that carries ``body`` (https://docs.slack.dev/apis/socket-mode/)."""
    return {
        "envelope_id": envelope_id,
        "type": "events_api",
        "accepts_response_payload": False,
        "retry_attempt": retry_attempt,
        "retry_reason": "timeout" if retry_attempt else "",
        "payload": copy.deepcopy(body),
    }


def slack_connect_thread() -> list[dict[str, Any]]:
    """A thread in a channel shared with a partner workspace, as our installation receives it.

    Our member starts it, the partner replies, and we reply back. Slack names
    our installation in ``authorizations`` every time, but the outer
    ``team_id`` follows whoever posted.
    """
    parent = load("message_slack_connect")
    parent["event_id"] = "Ev0SHC00000"
    parent["team_id"] = parent["event"]["team"] = TEAM_ID
    parent["event"]["user"] = "U0ALICE001"
    parent["event"]["text"] = "Can your team look at the failing export?"
    parent["event"]["ts"] = parent["event"]["event_ts"] = "1700000940.001690"

    partner_reply = load("message_slack_connect")
    partner_reply["event"]["thread_ts"] = parent["event"]["ts"]

    our_reply = load("message_slack_connect")
    our_reply["event_id"] = "Ev0SHC00003"
    our_reply["team_id"] = our_reply["event"]["team"] = TEAM_ID
    our_reply["event"]["user"] = "U0ALICE001"
    our_reply["event"]["text"] = "Thanks, that fixed it"
    our_reply["event"]["thread_ts"] = parent["event"]["ts"]
    our_reply["event"]["ts"] = our_reply["event"]["event_ts"] = "1700000960.001800"
    return [parent, partner_reply, our_reply]


def thread_replies(count: int) -> list[dict[str, Any]]:
    """``count`` distinct replies in one thread (distinct ``event_id`` and ``ts``)."""
    replies = []
    for index in range(count):
        body = load("message_thread_reply")
        body["event_id"] = f"Ev0THR{index:05d}"
        body["event"]["ts"] = body["event"]["event_ts"] = f"17000010{index:02d}.000{index:03d}"
        body["event"]["text"] = f"reply {index + 1}"
        replies.append(body)
    return replies


# --------------------------------------------------------------------------- #
# Database helpers: Slack connections and armed Slack triggers
# --------------------------------------------------------------------------- #

#: The bot scopes a full installation of the Langflow Slack app grants.
INSTALLATION_SCOPES = (
    "chat:write",
    "reactions:write",
    "channels:history",
    "groups:history",
    "im:history",
    "mpim:history",
    "reactions:read",
    "app_mentions:read",
)
SIGNING_SECRET = "slack-signing-secret"  # noqa: S105 - test fixture  # pragma: allowlist secret
REGISTRATION_ID = "slack-app"


def registration(**overrides: Any) -> dict[str, Any]:
    """A customer-owned Slack bot registration that can receive events."""
    value = {
        "provider": "slack",
        "profile": "bot",
        "owner": "customer",
        "context": "self_managed",
        "client_type": "confidential",
        "client_id": "1234.5678",
        "client_secret": "client-secret-for-tests",  # pragma: allowlist secret
        "redirect_uri": "http://localhost:7860/api/v1/connections/oauth/slack/callback",
        "scopes": ["chat:write", "channels:history", "reactions:read", "app_mentions:read"],
        "signing_secret": SIGNING_SECRET,
    }
    value.update(overrides)
    return {key: item for key, item in value.items() if item is not None}


def use_registrations(monkeypatch, registrations: dict[str, dict[str, Any]] | None = None) -> None:
    """Configure ``LANGFLOW_CONNECTION_OAUTH_REGISTRATIONS`` for this test."""
    monkeypatch.setenv(
        "LANGFLOW_CONNECTION_OAUTH_REGISTRATIONS",
        json.dumps(registrations if registrations is not None else {REGISTRATION_ID: registration()}),
    )


def sign(body: bytes, *, secret: str = SIGNING_SECRET, timestamp: int | None = None) -> dict[str, str]:
    """Slack's v0 request signature for ``body``."""
    import hashlib
    import hmac
    import time

    stamp = str(int(time.time()) if timestamp is None else timestamp)
    digest = hmac.new(secret.encode(), f"v0:{stamp}:".encode() + body, hashlib.sha256).hexdigest()
    return {"X-Slack-Signature": f"v0={digest}", "X-Slack-Request-Timestamp": stamp, "Content-Type": "application/json"}


async def make_user(prefix: str = "slack-user"):
    from uuid import uuid4

    from langflow.services.database.models.user.model import User
    from langflow.services.deps import session_scope

    async with session_scope() as session:
        user = User(username=f"{prefix}-{uuid4().hex[:8]}", password="not-a-login", is_active=True)  # noqa: S106  # pragma: allowlist secret
        session.add(user)
        await session.flush()
        return user.id


async def make_flow(owner_id):
    from uuid import uuid4

    from langflow.services.database.models.flow.model import Flow
    from langflow.services.deps import session_scope

    async with session_scope() as session:
        flow = Flow(name=f"slack-flow-{uuid4().hex[:6]}", user_id=owner_id, data={"nodes": [], "edges": []})
        session.add(flow)
        await session.flush()
        return flow.id


async def make_oauth_connection(
    owner_id,
    *,
    team_id: str = TEAM_ID,
    registration_id: str = REGISTRATION_ID,
    status: str = "ready",
    ownership_mode: str = "user",
    name: str | None = None,
):
    """An OAuth bot installation of ``registration_id`` in workspace ``team_id``."""
    from datetime import datetime, timezone
    from uuid import uuid4

    from langflow.services.database.models.connection.model import Connection
    from langflow.services.database.models.connection.oauth import ConnectionOAuth
    from langflow.services.deps import session_scope

    async with session_scope() as session:
        row = Connection(
            provider_key="slack",
            name=name or f"slack_{uuid4().hex[:8]}",
            display_name="Slack",
            ownership_mode=ownership_mode,
            owner_id=None if ownership_mode == "instance" else owner_id,
            status=status,
            allow_non_interactive=True,
            granted_scopes=list(INSTALLATION_SCOPES),
            executing_identity={"identity": "bot", "account": {"id": BOT_USER_ID, "tenant_id": team_id}},
        )
        session.add(row)
        await session.flush()
        session.add(
            ConnectionOAuth(
                connection_id=row.id,
                user_id=owner_id,
                registration_id=registration_id,
                completed_registration_id=registration_id,
                config_digest="0" * 64,
                scopes=["chat:write"],
                expires_at=datetime.now(timezone.utc),
            )
        )
        await session.flush()
        return row.id


async def arm(
    flow_id,
    owner_id,
    connection_id,
    *,
    kind: str = "slack.message",
    mechanism: str = "slack.events_api",
    state: str = "active",
    config: dict[str, Any] | None = None,
    provider_state: dict[str, Any] | None = None,
):
    """An armed Slack trigger, as reconciliation would write it."""
    from uuid import uuid4

    from langflow.services.database.models.trigger.model import Trigger
    from langflow.services.deps import session_scope
    from langflow.services.triggers.providers.slack.config import normalize_slack_config

    stored = normalize_slack_config(kind, dict(config or {}))
    stored["mechanism_id"] = mechanism
    async with session_scope() as session:
        row = Trigger(
            flow_id=flow_id,
            user_id=owner_id,
            name=kind,
            kind=kind,
            provider="slack",
            node_id=f"{kind}-{uuid4().hex[:6]}",
            connection_id=connection_id,
            config=stored,
            provider_state=dict(provider_state or {}),
            state=state,
            concurrency_limit=1,
            max_attempts=3,
        )
        session.add(row)
        await session.flush()
        return row.id


async def wait_for_socket_app_ids(*trigger_ids: UUID, timeout: float = 30.0) -> None:
    """Allow each SQLite writer time to commit while the previous socket stays live."""
    from langflow.services.database.models.trigger.model import Trigger
    from langflow.services.triggers.providers.slack.socket_mode import PROVIDER_STATE_APP_ID
    from lfx.services.deps import session_scope_readonly
    from sqlmodel import col, select

    expected = set(trigger_ids)
    most_recorded = 0
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        async with session_scope_readonly() as session:
            recorded = (
                await session.exec(
                    select(Trigger.id).where(
                        col(Trigger.id).in_(expected),
                        col(Trigger.provider_state)[PROVIDER_STATE_APP_ID].as_string() == APP_ID,
                    )
                )
            ).all()
        if len(recorded) == len(expected):
            return
        if len(recorded) > most_recorded:
            most_recorded = len(recorded)
            deadline = loop.time() + timeout
        elif loop.time() >= deadline:
            msg = f"Slack app identity was not recorded for triggers {expected.difference(recorded)}"
            raise AssertionError(msg)
        await asyncio.sleep(0.02)


async def events_for(trigger_id):
    from langflow.services.database.models.trigger.model import TriggerEvent
    from langflow.services.deps import session_scope
    from sqlmodel import select

    async with session_scope() as session:
        return list((await session.exec(select(TriggerEvent).where(TriggerEvent.trigger_id == trigger_id))).all())


APP_TOKEN = "xapp-1-A0APP00001-1111-testtoken"  # noqa: S105 - test fixture  # pragma: allowlist secret


async def make_app_token_connection(
    owner_id,
    *,
    token: str = APP_TOKEN,
    status: str = "ready",
    allow_non_interactive: bool = True,
    name: str | None = None,
):
    """A manually entered app-level token connection, as Socket Mode needs."""
    import json as _json
    from uuid import uuid4

    from langflow.services.auth.utils import encrypt_api_key
    from langflow.services.database.models.connection.model import Connection, ConnectionSecret
    from langflow.services.deps import session_scope

    payload = _json.dumps({"version": 1, "access_token": token, "token_type": "Bearer"})
    async with session_scope() as session:
        row = Connection(
            provider_key="slack",
            name=name or f"slack_app_{uuid4().hex[:8]}",
            display_name="Slack app-level token",
            ownership_mode="user",
            owner_id=owner_id,
            status=status,
            allow_non_interactive=allow_non_interactive,
            granted_scopes=["connections:write"],
            executing_identity={"identity": "bot"},
        )
        session.add(row)
        await session.flush()
        session.add(ConnectionSecret(connection_id=row.id, encrypted_payload=encrypt_api_key(payload)))
        await session.flush()
        return row.id
