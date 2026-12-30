import contextlib
import os
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from langchain_classic.agents import (
    create_json_chat_agent,
    create_openai_tools_agent,
    create_tool_calling_agent,
    create_xml_agent,
)
from langchain_classic.agents.xml.base import render_text_description
from langchain_core.language_models import BaseLanguageModel
from langchain_core.messages import BaseMessage, SystemMessage
from langchain_core.prompts import BasePromptTemplate, ChatPromptTemplate
from langchain_core.tools import BaseTool
from pydantic import BaseModel

from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.message import Message
from lfx.services.cache.base import CacheService
from lfx.services.cache.utils import CacheMiss

from .default_prompts import XML_AGENT_PROMPT


class AgentSpec(BaseModel):
    func: Callable[
        [
            BaseLanguageModel,
            Sequence[BaseTool],
            BasePromptTemplate | ChatPromptTemplate,
            Callable[[list[BaseTool]], str] | None,
            bool | list[str] | None,
        ],
        Any,
    ]
    prompt: Any | None = None
    fields: list[str]
    hub_repo: str | None = None


# Message.from_lc_message stores a LangChain SystemMessage with this sender.
SYSTEM_SENDER = "System"


def history_item_to_lc_message(item: Data | Message) -> BaseMessage:
    """Convert one chat-history item for an agent, keeping a LangChain system rule a system message.

    ``to_lc_message`` sends every sender but User as an assistant turn. It also converts component
    inputs and LangChain memories, where a system message could leave a request with no user turn,
    so only an agent's history restores the role, and only for a message built in memory, such as
    ``Message.from_lc_message`` on a LangChain memory's SystemMessage. A stored row's sender can be
    edited by a shared-playground visitor, so stored rows (they carry an id) and plain Data keep the
    assistant mapping rather than gain system authority.
    """
    if isinstance(item, Message) and item.sender == SYSTEM_SENDER and getattr(item, "id", None) is None:
        return SystemMessage(content=item.text if isinstance(item.text, str) else "")
    return item.to_lc_message()


def _install_anthropic_empty_system_fix() -> None:
    """Install the Anthropic request fix for an agent prompt left blank.

    A blank agent prompt is still sent as an empty system message, and merged with a system rule it
    becomes an empty text block that Anthropic refuses. The fix patches ChatAnthropic itself, which
    the anthropic bundle's model also is, but only once its module is imported.
    """
    with contextlib.suppress(ImportError):
        import lfx.base.models.anthropic_chat_model  # noqa: F401


def system_messages_first(messages: list[BaseMessage]) -> list[BaseMessage]:
    """Merge an agent history's system rules into one system message ahead of the other turns.

    Anthropic refuses a system message that follows another turn, and some chat templates allow
    only one more after the agent's own prompt. Each rule text is kept once, in stored order.
    """
    rules: list[str] = []
    turns: list[BaseMessage] = []
    for message in messages:
        if not isinstance(message, SystemMessage):
            turns.append(message)
        elif message.text.strip() and message.text not in rules:
            rules.append(message.text)
    if not rules:
        return turns
    _install_anthropic_empty_system_fix()
    return [SystemMessage(content="\n\n".join(rules)), *turns]


def data_to_messages(data: list[Data | Message]) -> list[BaseMessage]:
    """Convert a list of data to a list of messages.

    Args:
        data (List[Data | Message]): The data to convert.

    Returns:
        List[BaseMessage]: The data as messages, filtering out any with empty content.
    """
    messages = []
    for value in data:
        try:
            lc_message = value.to_lc_message()
            # Only add messages with non-empty content (prevents Anthropic API errors)
            content = lc_message.content
            if content and ((isinstance(content, str) and content.strip()) or (isinstance(content, list) and content)):
                messages.append(lc_message)
            else:
                logger.warning("Skipping message with empty content in chat history")
        except (ValueError, AttributeError) as e:
            logger.warning("Failed to convert message to BaseMessage", exc_info=e)
            continue
    return messages


def validate_and_create_xml_agent(
    llm: BaseLanguageModel,
    tools: Sequence[BaseTool],
    prompt: BasePromptTemplate,
    tools_renderer: Callable[[list[BaseTool]], str] = render_text_description,
    *,
    stop_sequence: bool | list[str] = True,
):
    return create_xml_agent(
        llm=llm,
        tools=tools,
        prompt=prompt,
        tools_renderer=tools_renderer,
        stop_sequence=stop_sequence,
    )


def validate_and_create_openai_tools_agent(
    llm: BaseLanguageModel,
    tools: Sequence[BaseTool],
    prompt: ChatPromptTemplate,
    _tools_renderer: Callable[[list[BaseTool]], str] = render_text_description,
    *,
    _stop_sequence: bool | list[str] = True,
):
    return create_openai_tools_agent(
        llm=llm,
        tools=tools,
        prompt=prompt,
    )


def validate_and_create_tool_calling_agent(
    llm: BaseLanguageModel,
    tools: Sequence[BaseTool],
    prompt: ChatPromptTemplate,
    _tools_renderer: Callable[[list[BaseTool]], str] = render_text_description,
    *,
    _stop_sequence: bool | list[str] = True,
):
    return create_tool_calling_agent(
        llm=llm,
        tools=tools,
        prompt=prompt,
    )


def validate_and_create_json_chat_agent(
    llm: BaseLanguageModel,
    tools: Sequence[BaseTool],
    prompt: ChatPromptTemplate,
    tools_renderer: Callable[[list[BaseTool]], str] = render_text_description,
    *,
    stop_sequence: bool | list[str] = True,
):
    return create_json_chat_agent(
        llm=llm,
        tools=tools,
        prompt=prompt,
        tools_renderer=tools_renderer,
        stop_sequence=stop_sequence,
    )


AGENTS: dict[str, AgentSpec] = {
    "Tool Calling Agent": AgentSpec(
        func=validate_and_create_tool_calling_agent,
        prompt=None,
        fields=["llm", "tools", "prompt"],
        hub_repo=None,
    ),
    "XML Agent": AgentSpec(
        func=validate_and_create_xml_agent,
        prompt=XML_AGENT_PROMPT,  # Ensure XML_AGENT_PROMPT is properly defined and typed.
        fields=["llm", "tools", "prompt", "tools_renderer", "stop_sequence"],
        hub_repo="hwchase17/xml-agent-convo",
    ),
    "OpenAI Tools Agent": AgentSpec(
        func=validate_and_create_openai_tools_agent,
        prompt=None,
        fields=["llm", "tools", "prompt"],
        hub_repo=None,
    ),
    "JSON Chat Agent": AgentSpec(
        func=validate_and_create_json_chat_agent,
        prompt=None,
        fields=["llm", "tools", "prompt", "tools_renderer", "stop_sequence"],
        hub_repo="hwchase17/react-chat-json",
    ),
}


def get_agents_list():
    return list(AGENTS.keys())


def safe_cache_get(cache: CacheService, key, default=None):
    """Safely get a value from cache, handling CacheMiss objects."""
    try:
        value = cache.get(key)
        if isinstance(value, CacheMiss):
            return default
    except (AttributeError, KeyError, TypeError):
        return default
    else:
        return value


def safe_cache_set(cache: CacheService, key, value):
    """Safely set a value in cache, handling potential errors."""
    try:
        cache.set(key, value)
    except (AttributeError, TypeError) as e:
        logger.warning(f"Failed to set cache key '{key}'", exc_info=e)


_PATH_SEPARATOR = re.compile(r"\.|\[\d+\]")
_ARRAY_ITEM = re.compile(r"^(.+)\[(\d+)\]$")


def _argument_path(key: str, parents: list[tuple[str, type]]) -> list[tuple[str, int | None]]:
    """Split a flattened argument, keeping a declared parent as a single path segment."""
    path: list[tuple[str, int | None]] = []
    for name, kind in parents:
        if not key.startswith(name):
            continue
        suffix, dot, rest = key[len(name) :].partition(".")
        if kind is dict and not suffix and dot:
            path.append((name, None))
        elif kind is list and (index := re.fullmatch(r"\[(\d+)\]", suffix)):
            path.append((name, int(index[1])))
            if not dot:
                return path
        else:
            continue
        key = rest
        break

    for part in key.split("."):
        match = _ARRAY_ITEM.match(part)
        path.append((match[1], int(match[2])) if match else (part, None))
    return path


def maybe_unflatten_dict(
    flat: dict[str, Any], *, field_types: Mapping[str, type | None] | None = None
) -> dict[str, Any]:
    """Expand dotted and indexed paths while respecting declared top-level fields."""
    if not any(_PATH_SEPARATOR.search(key) for key in flat):
        return flat

    field_types = field_types or {}
    # Prefer "customer.options" over "customer" when expanding "customer.options.limit".
    parents = [(name, kind) for name, kind in field_types.items() if kind in (dict, list)]
    parents.sort(key=lambda item: len(item[0]), reverse=True)
    nested: dict[str, Any] = {}
    for key, val in flat.items():
        if key in field_types:
            nested[key] = val
            continue
        parts = _argument_path(key, parents)
        cur = nested
        for i, (part, idx) in enumerate(parts):
            if idx is not None:
                lst = cur.setdefault(part, [])
                while len(lst) <= idx:
                    lst.append({})
                if i == len(parts) - 1:
                    lst[idx] = val
                else:
                    cur = lst[idx]
            elif i == len(parts) - 1:
                cur[part] = val
            else:
                cur = cur.setdefault(part, {})

    return nested


def get_chat_output_sender_name(self) -> str | None:
    """Get sender_name from ChatOutput component."""
    if not hasattr(self, "graph") or not self.graph:
        return None

    # Check if graph has vertices attribute (PlaceholderGraph doesn't)
    if not hasattr(self.graph, "vertices"):
        return None

    for vertex in self.graph.vertices:
        # Safely check if vertex has data attribute, correct type, and raw_params
        if (
            hasattr(vertex, "data")
            and vertex.data.get("type") == "ChatOutput"
            and hasattr(vertex, "raw_params")
            and vertex.raw_params
        ):
            return vertex.raw_params.get("sender_name")

    return None


def resolve_agent_verbose() -> bool:
    """Resolve whether LangChain's ``AgentExecutor`` should emit stdout chain markers.

    When ``verbose`` is truthy, ``AgentExecutor`` attaches a ``StdOutCallbackHandler``
    that writes ``> Entering new ... chain`` / ``> Finished chain.`` lines straight to
    **stdout** via ``print()`` -- bypassing Langflow's logging system entirely (no log
    level, no formatting). That output is pure noise in container/Kubernetes/OpenShift
    deployments where stdout is harvested as logs, and the same agent steps are already
    surfaced through Langflow's own event stream (the "Agent Steps" content blocks).

    The markers are therefore **off by default** and gated behind LangChain's own
    ``LANGCHAIN_VERBOSE`` environment variable -- the conventional switch for this
    behavior. Setting ``LANGCHAIN_VERBOSE`` to a truthy value (``true``/``1``/``yes``/
    ``on``) re-enables them; any other value, or leaving it unset, keeps them
    suppressed -- including for saved flows that baked in ``verbose=True`` before this
    change. The component's legacy ``verbose`` input no longer attaches the stdout
    handler on its own.

    The environment variable is read directly (rather than via
    ``langchain_core.globals.get_verbose()``) so the behavior is deterministic and
    test-mockable with ``patch.dict(os.environ, ...)``.

    Returns:
        bool: True only when ``LANGCHAIN_VERBOSE`` is explicitly set to a truthy value.
    """
    env_value = os.getenv("LANGCHAIN_VERBOSE")
    if env_value is not None:
        return env_value.strip().lower() in ("true", "1", "yes", "on")
    return False
