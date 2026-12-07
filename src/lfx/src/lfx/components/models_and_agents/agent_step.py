"""AgentStep: one model call of an agent loop.

Takes the history, makes one call through the harness loop runtime and returns, on `history`, the history the call
rewrote, which ends in the model's message. `ai_message` is the answer, and its branch stops when the model asked for
tools.

WhileLoop -> AgentStep -[history]-> ExecuteTool -> WhileLoop
                       -[ai_message]-> the answer
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.base.agents.loop_rows import messages_to_rows, rows_to_messages
from lfx.base.agents.loop_runtime import HarnessLoopRuntime, pending_tool_calls
from lfx.base.models.unified_models import get_language_model_options, get_llm, update_model_options_in_build_config
from lfx.components.models_and_agents.agent_helpers.loop_blocks import block_call
from lfx.components.models_and_agents.agent_helpers.model_boundary import model_boundary_middleware
from lfx.custom.custom_component.component import Component
from lfx.io import HandleInput, ModelInput, MultilineInput, Output, SecretStrInput
from lfx.schema.dataframe import DataFrame
from lfx.schema.dotdict import dotdict  # noqa: TC001
from lfx.schema.message import Message

if TYPE_CHECKING:
    from langchain_core.messages import BaseMessage


class AgentStepComponent(Component):
    display_name = "Agent Step"
    description = (
        "One model call of an agent loop. History is the conversation ending in the model's message, which feeds "
        "Execute Tool. Response is the answer once the model asks for no tools."
    )
    icon = "brain"
    beta = True

    inputs = [
        ModelInput(
            name="model",
            display_name="Language Model",
            info="Select your model provider. Ignored when the loop runs inside a harness, which brings its own model.",
            real_time_refresh=True,
            required=False,
        ),
        SecretStrInput(
            name="api_key",
            display_name="API Key",
            info="Model Provider API key",
            required=False,
            show=True,
            real_time_refresh=True,
            advanced=True,
        ),
        HandleInput(
            name="messages",
            display_name="Messages",
            info="The conversation so far, one row per message.",
            input_types=["DataFrame"],
            required=True,
        ),
        MultilineInput(
            name="system_message",
            display_name="System Message",
            info="Optional system message to set the behavior of the assistant.",
            advanced=False,
        ),
        HandleInput(
            name="tools",
            display_name="Tools",
            info="Tools the model may call. Execute Tool must get the same tools.",
            input_types=["Tool"],
            is_list=True,
            required=False,
        ),
    ]

    outputs = [
        Output(display_name="Response", name="ai_message", method="get_ai_message", group_outputs=True),
        Output(display_name="History", name="history", method="get_history", group_outputs=True),
    ]

    def update_build_config(self, build_config: dotdict, field_value: Any, field_name: str | None = None) -> dict:
        return update_model_options_in_build_config(
            component=self,
            build_config=build_config,
            cache_key_prefix="agent_step_model_options",
            get_options_func=get_language_model_options,
            field_name=field_name,
            field_value=field_value,
        )

    def _pre_run_setup(self):
        super()._pre_run_setup()
        self._step_result = None

    def _own_runtime(self) -> HarnessLoopRuntime:
        """A runtime with the model-boundary fixes the Agent applies to the same model."""
        llm = get_llm(model=self.model, user_id=self.user_id, api_key=self.api_key, stream=True)
        tools = self.tools or []
        middleware = model_boundary_middleware(llm, has_tools=bool(tools))
        return HarnessLoopRuntime(
            model=llm, tools=tools, system_prompt=self.system_message or None, middleware=middleware
        )

    async def _call_model(self) -> tuple[list[BaseMessage], Message]:
        """The one model call of this build. `ai_message` and `history` both read it."""
        if self._step_result is None:
            history = rows_to_messages(self.messages)
            if pending_tool_calls(history):
                # The model asked for these tools already (an iteration resumed after a decision), so Execute Tool
                # runs them and the model is not asked again.
                self._step_result = (history, Message(text=""))  # ty: ignore[pydantic-discarded-extra-argument]  # Data's before-validator stores text in data
            else:
                self._step_result = await block_call(
                    self, self._own_runtime, history, lambda runtime, h: runtime.model_call(h)
                )
        return self._step_result

    async def get_ai_message(self) -> Message:
        """The final answer. Stops this branch when the model asked for tools."""
        history, message = await self._call_model()
        if pending_tool_calls(history):
            self.stop("ai_message")
            return Message(text="")  # ty: ignore[pydantic-discarded-extra-argument]  # Data's before-validator stores text in data
        return message

    async def get_history(self) -> DataFrame:
        """The history the model call rewrote, ending in the model's message. It feeds the loop back."""
        history, _ = await self._call_model()
        return DataFrame(messages_to_rows(history))
