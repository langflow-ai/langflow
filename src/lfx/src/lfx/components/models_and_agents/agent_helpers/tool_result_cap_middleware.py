"""Cap each tool result before it enters the agent run state.

A tool that returns a large log or page can push one run past the model context window. This
middleware cuts the text of each tool result to its head and tail, with a marker in the middle.
The cut happens after the tool has run, so the `on_tool_end` event, the UI and the stored message
keep the full result. Only the model input sees the capped text.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from lfx.base.memory.context_budget import TOOL_RESULT_CAP_TOKENS, cap_text, estimate_tokens
from lfx.log.logger import logger


class ToolResultCapMiddleware(AgentMiddleware):
    """Cut every tool result to `max_tokens`. Handle direct messages and command updates."""

    def __init__(self, max_tokens: int = TOOL_RESULT_CAP_TOKENS) -> None:
        super().__init__()
        self.max_tokens = max_tokens

    def wrap_tool_call(self, request: Any, handler: Any) -> Any:
        return self._cap(handler(request))

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        return self._cap(await handler(request))

    def _cap(self, result: Any) -> Any:
        # One LangGraph tool call can return several state updates and a
        # terminating ToolMessage, either directly or inside a Command.
        if isinstance(result, list) and result and all(isinstance(item, (Command, ToolMessage)) for item in result):
            return [self._cap(item) for item in result]
        if isinstance(result, Command) and isinstance(result.update, dict):
            # A tool can return a Command whose update carries its ToolMessage.
            messages = result.update.get("messages")
            if isinstance(messages, list):
                return replace(result, update={**result.update, "messages": [self._cap(m) for m in messages]})
            return result
        if not isinstance(result, ToolMessage):
            return result
        content = result.content
        if isinstance(content, str):
            capped: Any = cap_text(content, self.max_tokens)
            changed = capped is not content
        elif isinstance(content, list):
            capped = self._cap_blocks(content)
            changed = capped is not content
        else:
            return result
        if not changed:
            return result
        logger.debug(
            f"tool_result_capped tool={result.name} tokens_before={estimate_tokens(str(content))} "
            f"tokens_after={estimate_tokens(str(capped))}"
        )
        return result.model_copy(update={"content": capped})

    def _cap_blocks(self, blocks: list) -> list:
        """Cap the text blocks together, each in its place. Other blocks, such as images, pass unchanged.

        Each text block gets a share of the cap in proportion to its size, so the order of text and
        images stays the same.
        """
        texts = [b if isinstance(b, str) else b["text"] for b in blocks if _is_text_block(b)]
        total = sum(estimate_tokens(t) for t in texts)
        if total <= self.max_tokens:
            return blocks
        capped: list = []
        for block in blocks:
            if not _is_text_block(block):
                capped.append(block)
                continue
            text = block if isinstance(block, str) else block["text"]
            share = max(1, self.max_tokens * estimate_tokens(text) // total)
            cut = cap_text(text, share)
            capped.append(cut if isinstance(block, str) else {**block, "text": cut})
        return capped


def _is_text_block(block: Any) -> bool:
    return isinstance(block, str) or (
        isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
    )
