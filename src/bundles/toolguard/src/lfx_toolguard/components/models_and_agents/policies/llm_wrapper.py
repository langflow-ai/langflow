"""Language-model adapter used by the ToolGuard Policies extension."""

from ipaddress import ip_address, ip_network
from typing import TYPE_CHECKING, Any

from langchain_core.callbacks.base import Callbacks
from langchain_core.exceptions import ContextOverflowError
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, messages_from_dict
from lfx.log.logger import logger
from lfx.services.tracing.base import callback_invocation_scope

# Extension discovery imports this module even where toolguard is not installed, such as on Python 3.15.
# PoliciesComponent reports the missing package before it uses this class.
if TYPE_CHECKING:
    from langchain_core.messages import BaseMessage
    from toolguard.buildtime.llm import LanguageModelBase
else:
    try:
        from toolguard.buildtime.llm import LanguageModelBase
    except ModuleNotFoundError as exc:
        if exc.name != "toolguard":
            raise
        LanguageModelBase = object


_CONTINUE = (
    "Continue the previous answer starting exactly from the last incomplete sentence. "
    "Do not repeat anything. Do not add any prefix."
)
_PRIVATE_NETWORKS = tuple(ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))


def _prefill_options(model: BaseChatModel) -> dict[str, Any]:
    """Public providers can silently ignore prefill flags and start a new answer."""
    try:
        from langchain_openai import ChatOpenAI
    except ImportError:
        return {}

    if type(model) is not ChatOpenAI:
        return {}
    # LangChain can select the Responses API even when use_responses_api is unset.
    uses_responses = getattr(model, "_use_responses_api", None)
    if uses_responses is None or uses_responses(model.model_kwargs):
        return {}
    # Check the actual async client, including base URLs set via the environment.
    client = model.root_async_client
    if client is None or model.async_client is not client.chat.completions:
        return {}
    host = client.base_url.host.rstrip(".")
    if host != "localhost" and not host.endswith((".localhost", ".local", ".internal")):
        try:
            address = ip_address(host)
        except ValueError:
            return {}
        if not address.is_loopback and not any(address in network for network in _PRIVATE_NETWORKS):
            return {}
    return {"extra_body": {**(model.extra_body or {}), "continue_final_message": True, "add_generation_prompt": False}}


def _prefill_rejected(exc: Exception) -> bool:
    if getattr(exc, "status_code", None) not in (400, 422) or isinstance(exc, ContextOverflowError):
        return False
    # Local servers also report overflow as a plain bad request.
    error = str(exc).lower().replace("_", " ").replace("-", " ")
    overflow = ("context length", "context window", "context size", "context overflow", "prompt is too long")
    return not any(term in error for term in overflow)


class LangchainModelWrapper(LanguageModelBase):
    """Wrapper for Langchain chat models to work with ToolGuard.

    This wrapper handles:
    - Message format conversion between ToolGuard and Langchain
    - Automatic continuation when max tokens are reached
    - Safe error handling and validation
    """

    MAX_CONTINUATIONS = 5  # Prevent infinite recursion
    DEFAULT_MAX_OUT_TOKENS = 16000

    def __init__(self, langchain_model: BaseChatModel, callbacks: Callbacks = None):
        """Initialize the wrapper with a Langchain chat model.

        Args:
            langchain_model: A Langchain BaseChatModel instance
            callbacks: Workflow callbacks to receive model tracing events
        """
        self.langchain_model = langchain_model
        self.callbacks = callbacks
        self._prefill_disabled = False
        if hasattr(self.langchain_model, "max_tokens") and getattr(self.langchain_model, "max_tokens", None) is None:
            self.langchain_model.max_tokens = self.DEFAULT_MAX_OUT_TOKENS

    def _convert_role(self, role: str) -> str:
        """Convert ToolGuard role to Langchain message type.

        Args:
            role: The role from ToolGuard format ("user", "assistant", "system")

        Returns:
            Langchain message type ("human", "ai", "system")
        """
        role_mapping = {
            "user": "human",
            "assistant": "ai",
            "system": "system",
        }
        return role_mapping.get(role, "system")

    def _validate_messages(self, messages: list[dict]) -> None:
        """Validate message format.

        Args:
            messages: List of message dictionaries

        Raises:
            ValueError: If messages are invalid
        """
        if not isinstance(messages, list):
            msg = f"Messages must be a list, got {type(messages)}"
            raise TypeError(msg)

        for i, msg in enumerate(messages):
            if not isinstance(msg, dict):
                error_msg = f"Message at index {i} must be a dict, got {type(msg)}"
                raise TypeError(error_msg)

            if "role" not in msg:
                error_msg = f"Message at index {i} missing 'role' field"
                raise ValueError(error_msg)

            if "content" not in msg:
                error_msg = f"Message at index {i} missing 'content' field"
                raise ValueError(error_msg)

    def _extract_content(self, content: Any) -> str:
        """Safely extract string content from various types.

        Args:
            content: Content that could be str, list, tuple, or None

        Returns:
            String representation of the content
        """
        if content is None:
            return ""

        if isinstance(content, str):
            return content

        if isinstance(content, (list, tuple)):
            # Join list/tuple elements with space
            return " ".join(str(item) for item in content)

        return str(content)

    async def generate(self, messages: list[dict], _recursion_depth: int = 0) -> str:
        """Generate a response from the language model.

        Args:
            messages: List of message dicts with 'role' and 'content' keys
            _recursion_depth: Internal counter to prevent infinite recursion

        Returns:
            Generated text response

        Raises:
            ValueError: If messages are invalid or response is malformed
            RuntimeError: If max continuations exceeded or API call fails
        """
        # Validate inputs
        self._validate_messages(messages)

        # Convert messages to Langchain format
        converted_messages = [
            {
                "type": self._convert_role(msg.get("role", "system")),
                "data": {"content": self._extract_content(msg.get("content"))},
            }
            for msg in messages
        ]

        try:
            lc_messages = messages_from_dict(converted_messages)
        except Exception as exc:
            msg = f"Failed to convert messages to Langchain format: {exc}"
            raise ValueError(msg) from exc

        return await self._generate(lc_messages, _recursion_depth)

    async def _generate(self, history: list["BaseMessage"], depth: int, partial: str = "") -> str:
        if depth >= self.MAX_CONTINUATIONS:
            msg = f"Maximum continuation depth ({self.MAX_CONTINUATIONS}) exceeded"
            raise RuntimeError(msg)

        lc_messages = history
        kwargs = _prefill_options(self.langchain_model) if partial and not self._prefill_disabled else {}
        if partial:
            lc_messages = [*history, AIMessage(content=partial)]
            if not kwargs:
                lc_messages.append(HumanMessage(content=_CONTINUE))
                history = lc_messages
                partial = ""

        # Call the language model
        try:
            with callback_invocation_scope(self.callbacks or []):
                response = await self.langchain_model.agenerate(
                    messages=[lc_messages],
                    callbacks=self.callbacks,
                    **kwargs,
                )
        except Exception as exc:
            if kwargs and _prefill_rejected(exc):
                logger.debug("ToolGuard prefill rejected, switching to user continuations")
                self._prefill_disabled = True
                return await self._generate(history, depth, partial)
            msg = f"Language model API call failed: {exc}"
            raise RuntimeError(msg) from exc

        # Safely extract response
        if not response.generations or not response.generations[0]:
            msg = "Empty response from language model"
            raise ValueError(msg)

        choice0 = response.generations[0][0]

        if not hasattr(choice0, "message") or not hasattr(choice0.message, "content"):
            msg = "Malformed response from language model"
            raise ValueError(msg)

        chunk = self._extract_content(choice0.text)

        info = getattr(choice0, "generation_info", None)
        if not isinstance(info, dict) or info.get("finish_reason") != "length":
            return chunk

        # Keep the open assistant turn separate from history so repeated cuts replace it.
        if isinstance(choice0.message.content, str) and isinstance(choice0.text, str) and chunk.strip():
            return chunk + await self._generate(history, depth + 1, partial + chunk)

        nudged = [*history, AIMessage(content=partial + chunk), HumanMessage(content=_CONTINUE)]
        return chunk + await self._generate(nudged, depth + 1)


# Made with Bob
