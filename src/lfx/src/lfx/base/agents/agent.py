import re
import uuid
from abc import abstractmethod
from typing import TYPE_CHECKING, cast

from langchain_classic.agents import AgentExecutor, BaseMultiActionAgent, BaseSingleActionAgent
from langchain_classic.agents.agent import RunnableAgent
from langchain_core.callbacks.base import BaseCallbackHandler
from langchain_core.messages import BaseMessage, HumanMessage
from langchain_core.runnables import Runnable

from lfx.base.agents.callback import AgentAsyncHandler
from lfx.base.agents.events import ExceptionWithMessageError, process_agent_events
from lfx.base.agents.token_callback import TokenUsageCallbackHandler
from lfx.base.agents.utils import (
    get_chat_output_sender_name,
    history_item_to_lc_message,
    resolve_agent_verbose,
    system_messages_first,
)
from lfx.custom.custom_component.component import Component, _get_component_toolkit
from lfx.field_typing import Tool
from lfx.inputs.inputs import InputTypes
from lfx.io import BoolInput, HandleInput, IntInput, MessageInput
from lfx.log.logger import logger
from lfx.memory import delete_message
from lfx.schema.data import Data
from lfx.schema.log import OnTokenFunctionType
from lfx.schema.message import Message
from lfx.services.tracing.base import callback_invocation_scope
from lfx.template.field.base import Output
from lfx.utils.constants import MESSAGE_SENDER_AI

if TYPE_CHECKING:
    from lfx.schema.log import OnTokenFunctionType, SendMessageFunctionType


# Kept for backward compatibility: flows serialized with the pre-deprecation
# component code still call get_tool_description(), which falls back to this.
DEFAULT_TOOLS_DESCRIPTION = "A helpful assistant with access to the following tools:"
DEFAULT_AGENT_NAME = "Agent ({tools_names})"


class LCAgentComponent(Component):
    trace_type = "agent"
    _base_inputs: list[InputTypes] = [
        MessageInput(
            name="input_value",
            display_name="Input",
            info="The input provided by the user for the agent to process.",
            tool_mode=True,
        ),
        BoolInput(
            name="handle_parsing_errors",
            display_name="Handle Parse Errors",
            value=True,
            advanced=True,
            info="Should the Agent fix errors when reading user input for better processing?",
        ),
        # The stdout chain markers this used to enable now follow the LANGCHAIN_VERBOSE
        # env var (off by default) via resolve_agent_verbose(); see run_agent /
        # get_agent_kwargs. The input value alone no longer attaches LangChain's
        # StdOutCallbackHandler. The info string surfaces this in the UI so the toggle
        # and its (now env-gated) behavior agree.
        BoolInput(
            name="verbose",
            display_name="Verbose",
            value=True,
            advanced=True,
            info=(
                "Legacy toggle. The '> Entering new ... chain' / '> Finished chain.' "
                "markers it used to print to stdout are now gated on the "
                "LANGCHAIN_VERBOSE environment variable (off by default); set "
                "LANGCHAIN_VERBOSE=true to emit them. Toggling this input on its own no "
                "longer attaches LangChain's stdout handler. Agent steps remain visible "
                "in the UI regardless of this setting."
            ),
        ),
        IntInput(
            name="max_iterations",
            display_name="Max Iterations",
            value=15,
            advanced=True,
            info="The maximum number of attempts the agent can make to complete its task before it stops.",
        ),
    ]

    outputs = [
        Output(display_name="Response", name="response", method="message_response"),
        Output(display_name="Agent", name="agent", method="build_agent", tool_mode=False),
    ]

    # Get shared callbacks for tracing and save them to self.shared_callbacks
    def _get_shared_callbacks(self) -> list[BaseCallbackHandler]:
        if not hasattr(self, "shared_callbacks"):
            self.shared_callbacks = self.get_langchain_callbacks()
        return self.shared_callbacks

    @abstractmethod
    def build_agent(self) -> AgentExecutor:
        """Create the agent."""

    async def message_response(self) -> Message:
        """Run the agent and return the response."""
        agent = self.build_agent()
        message = await self.run_agent(agent=agent)

        self.status = message
        return message

    def _validate_outputs(self) -> None:
        required_output_methods = ["build_agent"]
        output_names = [output.name for output in self.outputs]
        for method_name in required_output_methods:
            if method_name not in output_names:
                msg = f"Output with name '{method_name}' must be defined."
                raise ValueError(msg)
            if not hasattr(self, method_name):
                msg = f"Method '{method_name}' must be defined."
                raise ValueError(msg)

    def get_agent_kwargs(self, *, flatten: bool = False) -> dict:
        base = {
            "handle_parsing_errors": self.handle_parsing_errors,
            # Gate LangChain's stdout chain markers on LANGCHAIN_VERBOSE (off by
            # default) instead of the always-True component input, so they don't
            # leak to container/k8s stdout logs. See resolve_agent_verbose().
            "verbose": resolve_agent_verbose(),
            "allow_dangerous_code": True,
        }
        agent_kwargs = {
            "handle_parsing_errors": self.handle_parsing_errors,
            "max_iterations": self.max_iterations,
        }
        if flatten:
            return {
                **base,
                **agent_kwargs,
            }
        return {**base, "agent_executor_kwargs": agent_kwargs}

    def get_chat_history_data(self) -> list[Data] | None:
        # might be overridden in subclasses
        return None

    def _data_to_messages_skip_empty(self, data: list[Data]) -> list[BaseMessage]:
        """Convert data to messages, filtering only empty text while preserving non-text content.

        Note: added to fix issue with certain providers failing when given empty text as input.
        """
        # The XML and OpenAI Tools agents render an empty system message for a blank prompt, and
        # Anthropic refuses it once a stored rule is merged into it, so they keep the old mapping.
        system_prompt = getattr(self, "_effective_system_prompt", None) or getattr(self, "system_prompt", None)
        restore_rules = isinstance(system_prompt, str) and bool(system_prompt.strip())
        messages = []
        for value in data:
            # Only skip if the message has a text attribute that is empty/whitespace
            text = getattr(value, "text", None)
            if isinstance(text, str) and not text.strip():
                # Skip only messages with empty/whitespace-only text strings
                continue

            lc_message = history_item_to_lc_message(value) if restore_rules else value.to_lc_message()
            messages.append(lc_message)

        return system_messages_first(messages)

    async def run_agent(
        self,
        agent: Runnable | BaseSingleActionAgent | BaseMultiActionAgent | AgentExecutor,
    ) -> Message:
        if isinstance(agent, AgentExecutor):
            runnable = agent
        else:
            # note the tools are not required to run the agent, hence the validation removed.
            handle_parsing_errors = hasattr(self, "handle_parsing_errors") and self.handle_parsing_errors
            # Gate LangChain's stdout chain markers on LANGCHAIN_VERBOSE (off by default)
            # rather than the always-True component input. See resolve_agent_verbose().
            verbose = resolve_agent_verbose()
            max_iterations = hasattr(self, "max_iterations") and self.max_iterations
            runnable = AgentExecutor.from_agent_and_tools(
                agent=agent,
                tools=self.tools or [],
                handle_parsing_errors=handle_parsing_errors,
                verbose=verbose,
                max_iterations=max_iterations,
            )
        # Convert input_value to proper format for agent
        lc_message = None
        if isinstance(self.input_value, Message):
            lc_message = self.input_value.to_lc_message()
            # Extract text content from the LangChain message for agent input
            # Agents expect a string input, not a Message object
            if hasattr(lc_message, "content"):
                if isinstance(lc_message.content, str):
                    input_dict: dict[str, str | list[BaseMessage] | BaseMessage] = {"input": lc_message.content}
                elif isinstance(lc_message.content, list):
                    # For multimodal content, extract text parts
                    text_parts = [item.get("text", "") for item in lc_message.content if item.get("type") == "text"]
                    input_dict = {"input": " ".join(text_parts) if text_parts else ""}
                else:
                    input_dict = {"input": str(lc_message.content)}
            else:
                input_dict = {"input": str(lc_message)}
        else:
            input_dict = {"input": self.input_value}

        # Ensure input_dict is initialized
        if "input" not in input_dict:
            input_dict = {"input": self.input_value}

        # Use enhanced prompt if available (set by IBM Granite handler), otherwise use original
        system_prompt_to_use = getattr(self, "_effective_system_prompt", None) or getattr(self, "system_prompt", None)
        if system_prompt_to_use and system_prompt_to_use.strip():
            input_dict["system_prompt"] = system_prompt_to_use

        if hasattr(self, "chat_history") and self.chat_history:
            if isinstance(self.chat_history, Data):
                input_dict["chat_history"] = self._data_to_messages_skip_empty([self.chat_history])
            elif all(hasattr(m, "to_data") and callable(m.to_data) and "text" in m.data for m in self.chat_history):
                input_dict["chat_history"] = self._data_to_messages_skip_empty(self.chat_history)
            elif all(isinstance(m, Message) for m in self.chat_history):
                input_dict["chat_history"] = self._data_to_messages_skip_empty([m.to_data() for m in self.chat_history])

        # Handle multimodal input (images + text)
        # Note: Agent input must be a string, so we extract text and move images to chat_history
        if lc_message is not None and hasattr(lc_message, "content") and isinstance(lc_message.content, list):
            # Extract images and text from the text content items
            # Support both "image" (legacy) and "image_url" (standard) types
            image_dicts = [item for item in lc_message.content if item.get("type") in ("image", "image_url")]
            text_content = [item for item in lc_message.content if item.get("type") not in ("image", "image_url")]

            text_strings = [
                item.get("text", "")
                for item in text_content
                if item.get("type") == "text" and item.get("text", "").strip()
            ]

            # Set input to concatenated text or empty string
            input_dict["input"] = " ".join(text_strings) if text_strings else ""

            # If input is still a list or empty, provide a default
            if isinstance(input_dict["input"], list) or not input_dict["input"]:
                input_dict["input"] = "Process the provided images."

            if "chat_history" not in input_dict:
                input_dict["chat_history"] = []

            if isinstance(input_dict["chat_history"], list):
                input_dict["chat_history"].extend(HumanMessage(content=[image_dict]) for image_dict in image_dicts)
            else:
                input_dict["chat_history"] = [HumanMessage(content=[image_dict]) for image_dict in image_dicts]

        # Final safety check: ensure input is never empty (prevents Anthropic API errors)
        current_input = input_dict.get("input", "")
        if isinstance(current_input, list):
            current_input = " ".join(map(str, current_input))
        elif not isinstance(current_input, str):
            current_input = str(current_input)

        if not current_input.strip():
            input_dict["input"] = "Continue the conversation."
        else:
            input_dict["input"] = current_input

        if hasattr(self, "graph"):
            session_id = self.graph.session_id
        elif hasattr(self, "_session_id"):
            session_id = self._session_id
        else:
            session_id = None

        sender_name = get_chat_output_sender_name(self) or self.display_name or "AI"
        agent_message = Message(
            sender=MESSAGE_SENDER_AI,
            sender_name=sender_name,
            properties={"icon": "Bot", "state": "partial"},
            # `text=""` sentinel so MessageTable's no_content check accepts
            # an in-flight agent message whose content_blocks haven't been
            # populated yet. Mirrors ChatInput's convention.
            text="",
            # Flat chronological event log; see lfx.base.agents.events.
            content_blocks=[],
            session_id=session_id or uuid.uuid4(),
        )

        # Create token callback if event_manager is available
        # This wraps the event_manager's on_token method to match OnTokenFunctionType Protocol
        on_token_callback: OnTokenFunctionType | None = None
        if self._event_manager:
            on_token_callback = cast("OnTokenFunctionType", self._event_manager.on_token)

        token_usage_handler = TokenUsageCallbackHandler()
        # A failed tool's own error reaches only callers allowed to see it, in the agent's
        # messages and in its logs alike.
        expose_error_details = getattr(getattr(self, "graph", None), "expose_error_details", None)
        callbacks = [
            AgentAsyncHandler(self.log, expose_error_details=expose_error_details),
            token_usage_handler,
            *self._get_shared_callbacks(),
        ]

        try:
            # Keep the lexical tracing scope open while process_agent_events
            # consumes the full astream_events iterator.
            with callback_invocation_scope(callbacks):
                result = await process_agent_events(
                    runnable.astream_events(
                        input_dict,
                        # here we use the shared callbacks because the AgentExecutor uses the tools
                        config={"callbacks": callbacks},
                        version="v2",
                    ),
                    agent_message,
                    cast("SendMessageFunctionType", self.send_message),
                    on_token_callback,
                    expose_error_details=expose_error_details,
                )
        except ExceptionWithMessageError as e:
            # Only delete message from database if it has an ID (was stored)
            if hasattr(e, "agent_message"):
                msg_id = e.agent_message.get_id()
                if msg_id:
                    await delete_message(id_=msg_id)
            await self._send_message_event(e.agent_message, category="remove_message")
            # exception(), not error(f"...{e}"): this class's str() interpolates the model's
            # partial completion, and passing the exception rather than formatting it is what
            # gives the exported record an error.type to triage on.
            logger.exception("Agent run failed after a partial message was emitted")
            raise
        except Exception:
            logger.exception("Agent run failed")
            raise

        # Extract accumulated token usage from callback handler
        usage_data = token_usage_handler.get_usage()
        if usage_data:
            self._token_usage = usage_data
            result.properties.usage = usage_data
            # Only update DB and send event if the message was stored (has an ID)
            if result.get_id():
                stored_result = await self._update_stored_message(result)
                await self._send_message_event(stored_result)
                result = stored_result

        self.status = result
        return result

    @abstractmethod
    def create_agent_runnable(self) -> Runnable:
        """Create the agent."""

    def resolve_duplicate_tool_names(self) -> None:
        """Make the connected tools individually addressable by the LLM.

        Two nodes of the same component type each derive the same tool name, so
        without this the model cannot tell them apart and every call lands on
        one of them. This agent is the first place the whole tool set is
        visible, and names that do not collide are left untouched.
        """
        from lfx.base.tools.component_tool import disambiguate_tool_names

        if getattr(self, "tools", None):
            self.tools = disambiguate_tool_names(self.tools)

    def validate_tool_names(self) -> None:
        """Validate tool names to ensure they match the required pattern."""
        pattern = re.compile(r"^[a-zA-Z0-9_-]+$")
        if hasattr(self, "tools") and self.tools:
            for tool in self.tools:
                if not pattern.match(tool.name):
                    msg = (
                        f"Invalid tool name '{tool.name}': must only contain letters, numbers, underscores, dashes,"
                        " and cannot contain spaces."
                    )
                    raise ValueError(msg)


class LCToolsAgentComponent(LCAgentComponent):
    _base_inputs = [
        HandleInput(
            name="tools",
            display_name="Tools",
            input_types=["Tool"],
            is_list=True,
            required=False,
            info="These are the tools that the agent can use to help with tasks.",
        ),
        *LCAgentComponent.get_base_inputs(),
    ]

    def build_agent(self) -> AgentExecutor:
        self.resolve_duplicate_tool_names()
        self.validate_tool_names()
        agent = self.create_agent_runnable()
        return AgentExecutor.from_agent_and_tools(
            agent=RunnableAgent(runnable=agent, input_keys_arg=["input"], return_keys_arg=["output"]),
            tools=self.tools,
            **self.get_agent_kwargs(flatten=True),
        )

    @abstractmethod
    def create_agent_runnable(self) -> Runnable:
        """Create the agent."""

    def get_tool_name(self) -> str:
        return self.display_name or "Agent"

    def get_tool_description(self) -> str:
        """Backward-compat shim for the deprecated ``agent_description`` input.

        The current agent-as-tool path derives the tool description from the
        component's ``display_description`` (see ``_get_tools``) and no longer
        calls this method. It is kept only so older flows serialized with the
        pre-deprecation component code -- which still call
        ``self.get_tool_description()`` and define their own ``agent_description``
        input -- stay loadable.
        """
        return getattr(self, "agent_description", None) or DEFAULT_TOOLS_DESCRIPTION

    def _build_tools_names(self):
        tools_names = ""
        if self.tools:
            tools_names = ", ".join([tool.name for tool in self.tools])
        return tools_names

    # Set shared callbacks for tracing
    def set_tools_callbacks(self, tools_list: list[Tool], callbacks_list: list[BaseCallbackHandler]):
        """Set shared callbacks for tracing to the tools.

        If we do not pass down the same callbacks to each tool
        used by the agent, then each tool will instantiate a new callback.
        For some tracing services, this will cause
        the callback handler to lose the id of its parent run (Agent)
        and thus throw an error in the tracing service client.

        Args:
            tools_list: list of tools to set the callbacks for
            callbacks_list: list of callbacks to set for the tools
        Returns:
            None
        """
        for tool in tools_list or []:
            if hasattr(tool, "callbacks"):
                tool.callbacks = callbacks_list

    async def _get_tools(self) -> list[Tool]:
        component_toolkit = _get_component_toolkit()

        tools = component_toolkit(component=self).get_tools(
            tool_name=self.get_tool_name(),
            # here we do not use the shared callbacks as we are exposing the agent as a tool
            callbacks=self.get_langchain_callbacks(),
        )
        if hasattr(self, "tools_metadata"):
            tools = component_toolkit(component=self, metadata=self.tools_metadata).update_tools_metadata(tools=tools)

        return tools
