"""Per-request queue of actions the assistant proposes and the person must approve.

The assistant never performs these actions: a tool validates the request and
queues a proposal, ``assistant_service`` forwards it to the UI as an
``action_proposal`` event, and the person's click runs the action through the
REST API. A created API key therefore reaches only the person, never the model.
"""

from __future__ import annotations

import contextvars
import uuid
from collections import deque
from typing import Any, Literal

ActionKind = Literal["create_flow", "restore_flow_version", "create_api_key"]

_action_events_var: contextvars.ContextVar[deque[dict[str, Any]] | None] = contextvars.ContextVar(
    "_action_events_var", default=None
)


def _queue() -> deque[dict[str, Any]]:
    queue = _action_events_var.get()
    if queue is None:
        queue = deque()
        _action_events_var.set(queue)
    return queue


def propose_action(kind: ActionKind, payload: dict[str, Any]) -> str:
    """Queue a proposal for the UI and return its id."""
    proposal_id = uuid.uuid4().hex
    _queue().append({"id": proposal_id, "kind": kind, "payload": payload})
    return proposal_id


def drain_action_events() -> list[dict[str, Any]]:
    queue = _queue()
    events = list(queue)
    queue.clear()
    return events


def reset_action_events() -> None:
    _action_events_var.set(deque())
