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


class _TurnActions:
    def __init__(self) -> None:
        self.queue: deque[dict[str, Any]] = deque()
        self.sent: dict[str, str] = {}
        self.held: dict[str, str] = {}


_turn_var: contextvars.ContextVar[_TurnActions | None] = contextvars.ContextVar("_action_turn_var", default=None)


def _turn() -> _TurnActions:
    turn = _turn_var.get()
    if turn is None:
        turn = _TurnActions()
        _turn_var.set(turn)
    return turn


def propose_action(kind: ActionKind, payload: dict[str, Any]) -> str:
    """Queue a proposal for the UI and return its id.

    After a retry, a kind the UI already shows returns that card's id instead of queuing a second card.
    """
    turn = _turn()
    if kind in turn.held:
        return turn.held[kind]
    proposal_id = uuid.uuid4().hex
    turn.queue.append({"id": proposal_id, "kind": kind, "payload": payload})
    return proposal_id


def drain_action_events() -> list[dict[str, Any]]:
    turn = _turn()
    events = list(turn.queue)
    turn.queue.clear()
    turn.sent.update({event["kind"]: event["id"] for event in events})
    return events


def hold_sent_kinds() -> None:
    """Start a retried attempt: the model starts over, but the cards it already showed stay the only ones."""
    turn = _turn()
    turn.held.update(turn.sent)


def reset_action_events() -> None:
    _turn_var.set(_TurnActions())
