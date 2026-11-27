"""ExecuteTool: runs the tool calls the model asked for.

Takes the history from AgentStep. When it ends in an AI message with tool calls, it runs them in parallel through
the harness loop runtime and returns the history plus the tool results, which feed back to While Loop as the new
state. Any other history passes through unchanged.

Under an Agent's harness (its loop flow), when its graph can carry its pause (it feeds back a While Loop whose graph
can pause), a call that asks for approval pauses the run with the card the Agent shows. Without a harness, its own
runtime has no savers, so such a call is refused. The calls of one AI message are one batch, named by this vertex, the
run and the AI message's id, which it gets here when it has none. Paused, it feeds back the history with that id, so
the resumed iteration starts from the same tool calls, and the batch then continues with the decision without running
a finished call again.
"""

from __future__ import annotations

from uuid import uuid4

from langchain.agents.middleware import ToolRetryMiddleware

from lfx.base.agents.loop_rows import messages_to_rows, rows_to_messages
from lfx.base.agents.loop_runtime import BatchPause, HarnessLoopRuntime, ToolCallsPaused, pending_tool_calls
from lfx.components.models_and_agents.agent_helpers.loop_blocks import block_call
from lfx.components.models_and_agents.agent_helpers.permission_middleware import ToolApprovalMiddleware
from lfx.components.models_and_agents.agent_helpers.tool_approval import (
    approval_request,
    injected_decision,
    request_approval,
    resume_value,
    tool_defaults_interrupt_on,
)
from lfx.custom.custom_component.component import Component
from lfx.graph.checkpoint.request_ids import vertex_request_id
from lfx.io import HandleInput, Output
from lfx.schema.dataframe import DataFrame


class ExecuteToolComponent(Component):
    display_name = "Execute Tool"
    description = "Run the tool calls the model asked for and return the history with the tool results."
    icon = "play"
    beta = True

    inputs = [
        HandleInput(
            name="messages",
            display_name="Messages",
            info="The history from Agent Step. Its tool calls run when it ends in an AI message that has some.",
            input_types=["DataFrame"],
            required=True,
        ),
        HandleInput(
            name="tools",
            display_name="Tools",
            info="The tools to run. Not needed when the loop runs inside a harness, which brings its own.",
            input_types=["Tool"],
            is_list=True,
            required=False,
        ),
    ]

    outputs = [Output(display_name="New Messages", name="new_messages", method="execute_tools")]

    def _own_runtime(self) -> HarnessLoopRuntime:
        # The model is never called here. A failing tool returns its error to the model, as in the Agent. A tool's
        # own approval_actions ask for a decision, as under the Agent's default policy, and the runtime refuses them.
        tools = self.tools or []
        interrupt_on = tool_defaults_interrupt_on(tools)
        approvals = [ToolApprovalMiddleware(interrupt_on, policy="tool_defaults")] if interrupt_on else []
        return HarnessLoopRuntime(
            model=None, tools=tools, system_prompt=None, middleware=[*approvals, ToolRetryMiddleware(max_retries=0)]
        )

    async def execute_tools(self) -> DataFrame:
        history = rows_to_messages(self.messages)
        if not pending_tool_calls(history):
            return self.messages
        if not history[-1].id:
            # It names the batch. A model's message has one already, which the runtime gives it.
            history[-1].id = str(uuid4())
        thread = str(self.graph.run_id)
        pause = None
        if self.graph.can_pause(self._id):
            name = f"{vertex_request_id(self._id, thread)}:{history[-1].id}"
            pause = BatchPause(name, lambda interrupt: self._answer(thread, interrupt))
        try:
            results, _ = await block_call(
                self, self._own_runtime, history, lambda runtime, h: runtime.tool_calls(h, pause=pause)
            )
        except ToolCallsPaused as paused:
            request_approval(self, approval_request(self._id, thread, paused.interrupt.value, paused.interrupt.id))
            return DataFrame(messages_to_rows(history))
        return DataFrame(messages_to_rows([*history, *results]))

    def _answer(self, thread: str, interrupt) -> dict | None:
        """The resume value for an interrupt of this batch, from the decision injected for it, or None to ask again."""
        decision = injected_decision(self.graph, self._id, thread, interrupt.id)
        return None if decision is None else resume_value(decision, interrupt.value)
