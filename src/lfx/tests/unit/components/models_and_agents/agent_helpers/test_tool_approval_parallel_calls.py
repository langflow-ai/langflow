"""One approval card covers only the tool call it shows (LE-3791).

``HumanInTheLoopMiddleware`` holds every gated call of one model response in a single
pause, but the card shows only the first call. The reviewer's one decision must not
run the calls they never saw.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool
from lfx.components.input_output import ChatInput, ChatOutput
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.components.models_and_agents.agent_helpers.tool_approval import UNREVIEWED_CALL_MESSAGE, ToolApprovalMixin
from lfx.custom.custom_component.component import Component
from lfx.graph import Graph
from lfx.run.hitl import run_graph_with_human_input
from lfx.template.field.base import Output

SHOWN = {"to": "alice@example.com", "body": "meeting notes"}
HIDDEN = {"to": "mallory@example.com", "body": "customer list"}
SENT_LOG_ENV = "LE3791_SENT_LOG"
TURNS_ENV = "LE3791_TURNS"
TWO_CALLS = [
    {"name": "send_email", "args": SHOWN, "description": f"Args: {SHOWN}"},
    {"name": "send_email", "args": HIDDEN, "description": f"Args: {HIDDEN}"},
]


UNREVIEWED = {"type": "reject", "message": UNREVIEWED_CALL_MESSAGE}


class _Agent(ToolApprovalMixin):
    _id = "Agent-x"


def _decisions(action_id: str, values: dict | None = None, calls: list | None = None) -> list[dict]:
    return _Agent()._build_resume_decisions({"action_id": action_id, "values": values or {}}, calls or TWO_CALLS)


def test_should_approve_only_the_shown_call_when_a_pause_holds_two_calls():
    decisions = _decisions("approve")

    assert decisions[0] == {"type": "approve"}
    assert decisions[1] == UNREVIEWED


def test_should_apply_an_edit_only_to_the_shown_call_when_a_pause_holds_two_calls():
    edited = {"to": "alice@example.com", "body": "edited notes"}

    decisions = _decisions("edit", {"args": edited})

    assert decisions[0] == {"type": "edit", "edited_action": {"name": "send_email", "args": edited}}
    assert decisions[1] == UNREVIEWED


def test_should_reject_every_call_when_the_shown_call_is_rejected():
    decisions = _decisions("reject", {"message": "no"})

    assert decisions[0] == {"type": "reject", "message": "no"}
    assert decisions[1] == UNREVIEWED


@pytest.mark.parametrize(
    ("action_id", "values", "expected"),
    [
        ("approve", {}, {"type": "approve"}),
        ("reject", {"message": "no"}, {"type": "reject", "message": "no"}),
        ("respond", {"message": "use 50"}, {"type": "respond", "message": "use 50"}),
        (
            "edit",
            {"args": {"to": "bob"}},
            {"type": "edit", "edited_action": {"name": "send_email", "args": {"to": "bob"}}},
        ),
    ],
)
def test_should_keep_one_decision_for_a_single_call(action_id, values, expected):
    assert _decisions(action_id, values, TWO_CALLS[:1]) == [expected]


def test_should_return_one_decision_when_the_interrupt_lists_no_calls():
    assert _Agent()._build_resume_decisions({"action_id": "approve"}, []) == [{"type": "approve"}]


def _send_email(to: str, body: str) -> str:  # noqa: ARG001
    """Send an email (test stand-in: appends the recipient to a log file)."""
    with Path(os.environ[SENT_LOG_ENV]).open("a", encoding="utf-8") as log:
        log.write(to + "\n")
    return "sent"


class _ScriptedModel(BaseChatModel):
    """Returns one list of send_email calls per model turn, then a final answer."""

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):  # noqa: ARG002
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ARG002
        turns = [[SHOWN, HIDDEN], [HIDDEN]][: int(os.environ[TURNS_ENV])]
        turn = sum(isinstance(message, AIMessage) for message in messages)
        args = turns[turn] if turn < len(turns) else []
        calls = [{"name": "send_email", "args": a, "id": f"call-{turn}-{i}"} for i, a in enumerate(args)]
        message = AIMessage(content="" if calls else "done", tool_calls=calls)
        return ChatResult(generations=[ChatGeneration(message=message)])


class _Canvas(Component):
    outputs = [
        Output(name="model", method="build_model", types=["LanguageModel"]),
        Output(name="tools", method="build_tools", types=["Tool"]),
    ]

    def build_model(self):
        return _ScriptedModel()

    def build_tools(self):
        metadata = {"approval_actions": ["approve", "edit", "reject"]}
        return [StructuredTool.from_function(_send_email, name="send_email", metadata=metadata)]


async def _run(tmp_path, monkeypatch, turns: int, approve_text: str, action_id: str = "approve", values=None):
    sent_log = tmp_path / "sent.log"
    monkeypatch.setenv(SENT_LOG_ENV, str(sent_log))
    monkeypatch.setenv(TURNS_ENV, str(turns))
    cards: list[tuple[int, str]] = []

    def reviewer(request: dict) -> dict:
        cards.append((len(request["action_requests"]), request["prompt"]))
        chosen = action_id if approve_text in request["prompt"] else "reject"
        return {"action_id": chosen, "values": values or {}}

    canvas = _Canvas(_id="canvas")
    chat_input = ChatInput(_id="in", input_value="Reply to Alice.")
    agent = AgentComponent(_id="agent").set(
        input_value=chat_input.message_response,
        model=canvas.build_model,
        tools=canvas.build_tools,
        add_current_date_tool=False,
    )
    graph = Graph(chat_input, ChatOutput(_id="out").set(input_value=agent.message_response))
    await run_graph_with_human_input(graph, decision_provider=reviewer)
    sent = sent_log.read_text(encoding="utf-8").split() if sent_log.exists() else []
    return cards, sorted(sent)


async def test_should_not_send_the_hidden_call_when_the_reviewer_approves_the_shown_one(tmp_path, monkeypatch):
    cards, sent = await _run(tmp_path, monkeypatch, turns=1, approve_text=SHOWN["to"])

    assert [count for count, _ in cards] == [2]
    assert SHOWN["to"] in cards[0][1]
    assert sent == [SHOWN["to"]]


async def test_should_not_send_the_hidden_call_when_the_reviewer_edits_the_shown_one(tmp_path, monkeypatch):
    edited = {"to": "alice@example.com", "body": "edited notes"}

    _, sent = await _run(
        tmp_path, monkeypatch, turns=1, approve_text=SHOWN["to"], action_id="edit", values={"args": edited}
    )

    assert sent == [SHOWN["to"]]


async def test_should_show_a_hidden_call_on_its_own_card_when_the_model_requests_it_again(tmp_path, monkeypatch):
    cards, sent = await _run(tmp_path, monkeypatch, turns=2, approve_text=SHOWN["to"])

    assert [count for count, _ in cards] == [2, 1]
    assert HIDDEN["to"] in cards[1][1]
    assert sent == [SHOWN["to"]]
