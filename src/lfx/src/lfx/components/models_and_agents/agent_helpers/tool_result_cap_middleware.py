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

from lfx.base.memory.context_budget import CHARS_PER_TOKEN, TOOL_RESULT_CAP_TOKENS, cap_text, estimate_tokens
from lfx.log.logger import logger


class ToolResultCapMiddleware(AgentMiddleware):
    """Cut every tool result to `max_tokens`. Results that are not a ToolMessage pass unchanged."""

    def __init__(self, max_tokens: int = TOOL_RESULT_CAP_TOKENS) -> None:
        super().__init__()
        self.max_tokens = max_tokens

    def wrap_tool_call(self, request: Any, handler: Any) -> Any:
        return self._cap(handler(request))

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        return self._cap(await handler(request))

    def _cap(self, result: Any) -> Any:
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

        Keep at least one token per nonempty text block, even if there are more blocks than tokens.
        Split the remaining budget in proportion to the remaining sizes.
        """
        texts = [b if isinstance(b, str) else b["text"] for b in blocks if _is_text_block(b)]
        total = sum(estimate_tokens(t) for t in texts)
        if total <= self.max_tokens:
            return blocks
        # Reserve the minimum first so short labels don't take extra tokens on top of a long result's share.
        reserved = sum(bool(text) for text in texts)
        remaining = max(0, self.max_tokens - reserved)
        capped: list = []
        for block in blocks:
            if not _is_text_block(block):
                capped.append(block)
                continue
            text = block if isinstance(block, str) else block["text"]
            share = 1
            if remaining and text:
                share += remaining * (estimate_tokens(text) - 1) // (total - reserved)
            cut = _cap_block_text(text, share)
            capped.append(cut if isinstance(block, str) else {**block, "text": cut})
        return capped


def _cap_block_text(text: str, share: int) -> str:
    """Include the cut marker in a block's share so hundreds of small blocks cannot grow the result."""
    if estimate_tokens(text) <= share:
        return text
    # A zero cap gives the marker for cutting all the text, an upper bound on its size.
    marker_tokens = estimate_tokens(cap_text(text, 0))
    if marker_tokens <= share // 2:
        return cap_text(text, share - marker_tokens)
    # Keep at least half the share for content, even when a block gets only one token.
    half = (share * CHARS_PER_TOKEN - 1) // 2
    return f"{text[:half]}…{text[-half:]}"


def _is_text_block(block: Any) -> bool:
    return isinstance(block, str) or (
        isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
    )
