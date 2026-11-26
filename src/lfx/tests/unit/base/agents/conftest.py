"""The `flows` fixture: every reviewed flow replaced by a scripted decision (loop_runtime_helpers.Flows)."""

from copy import deepcopy

import pytest
from lfx.base.agents.compaction import CompactionResult
from lfx.base.agents.hooks import HookDecision
from lfx.base.agents.permissions import Permission
from lfx.projects import invocation
from lfx.projects.compaction import COMPACTION_INPUT
from lfx.projects.context import AGENT_CONTEXT
from lfx.projects.hooks import HOOK_EVENT_CONTEXT
from lfx.projects.permissions import PERMISSION_INPUT
from lfx.schema.dataframe import DataFrame
from lfx.schema.message import Message

from tests.unit.base.agents.loop_runtime_helpers import Flows


@pytest.fixture
def flows(monkeypatch):
    """Replace every reviewed flow with a scripted decision and record what it was asked."""
    state = Flows()

    async def fake(self, binding, context):  # noqa: ARG001
        if self.label == "Hook":
            ctx = context[HOOK_EVENT_CONTEXT]
            payload = ctx["payload"]
            state.calls.append(("hook", ctx["event"], payload.get("tool_name")))
            if ctx["event"] == "before_tool_call" and payload["tool_name"] == "search" and "query" in payload["args"]:
                return HookDecision(
                    action="modify", modified_payload={"args": {"query": payload["args"]["query"].upper()}}
                )
            return HookDecision()
        if self.label == "permission":
            request = context[PERMISSION_INPUT]
            state.calls.append(("permission", request["tool_name"]))
            if request["tool_name"] == "delete_file":
                return Permission(action="reject", reason="Permission flow: deletes are not allowed.")
            return Permission(action=state.permission_action)
        if self.label == "context":
            rows = context[AGENT_CONTEXT]["messages"]
            last_human = max(i for i, r in enumerate(rows) if r["type"] == "human")
            state.calls.append(("context", len(rows), len(rows) - last_human))
            return DataFrame(deepcopy(rows[last_human:]))
        if self.label == "compaction":
            request = context[COMPACTION_INPUT]
            rows = request["messages"]
            cut = max(i for i, r in enumerate(rows) if r["type"] == "ai")
            state.calls.append(("compaction", len(rows), cut, request["estimated_tokens"]))
            return CompactionResult(
                kept_messages=DataFrame(deepcopy(rows[cut:]), columns=["type", "data"]),
                summary_message=Message(text=f"Summary of {cut} earlier messages."),
                dropped_count=cut,
            )
        raise AssertionError(self.label)

    monkeypatch.setattr(invocation.ReviewedFlowRunner, "__call__", fake)
    return state
