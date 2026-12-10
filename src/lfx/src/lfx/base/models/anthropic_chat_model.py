"""ChatAnthropic subclass that keeps thinking blocks round-trippable.

langchain-anthropic (<= 1.4.8) drops the empty `thinking` text while merging
streamed chunks when the model omits thinking display (the default on
claude-sonnet-5 and newer), so assistant turns that carried a thinking block
are serialized back to the API without the required field and the follow-up
request fails with HTTP 400 `thinking.thinking: Field required`, aborting the
Agent turn with an empty final message.
"""

from typing import Any

from langchain_anthropic import ChatAnthropic


def _ensure_thinking_field(payload: dict) -> None:
    """Backfill `thinking` on thinking blocks serialized without it."""
    for message in payload.get("messages", []):
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "thinking" and block.get("thinking") is None:
                block["thinking"] = ""


def _drop_empty_system_blocks(payload: dict) -> None:
    """Drop empty text blocks from `system`, which the API refuses with HTTP 400.

    An Agent whose System Prompt was cleared still sends an empty system message. Merged with a
    system rule stored in its chat history, it becomes an empty text block next to the rule.
    """
    system = payload.get("system")
    if not isinstance(system, list):
        return
    kept = [
        block
        for block in system
        if not (isinstance(block, dict) and block.get("type") == "text" and not str(block.get("text") or "").strip())
    ]
    if kept:
        payload["system"] = kept
    else:
        payload.pop("system")


def _install_empty_system_compat() -> None:
    """Wrap ChatAnthropic's request hook once, apart from the thinking patch.

    The anthropic bundle installs its own copy of the thinking patch under the same marker, and
    whichever runs first wins, so this fix carries its own marker to apply in either order.
    """
    original_get_request_payload = getattr(ChatAnthropic, "_get_request_payload")  # noqa: B009
    if getattr(original_get_request_payload, "__lfx_empty_system_compat__", False):
        return

    def get_request_payload_without_empty_system(self: ChatAnthropic, *args: Any, **kwargs: Any) -> dict:
        payload = original_get_request_payload(self, *args, **kwargs)
        _drop_empty_system_blocks(payload)
        return payload

    setattr(get_request_payload_without_empty_system, "__lfx_empty_system_compat__", True)  # noqa: B010
    if getattr(original_get_request_payload, "__lfx_thinking_compat__", False):
        setattr(get_request_payload_without_empty_system, "__lfx_thinking_compat__", True)  # noqa: B010
    setattr(ChatAnthropic, "_get_request_payload", get_request_payload_without_empty_system)  # noqa: B010


def _install_thinking_compat() -> type[ChatAnthropic]:
    """Patch ChatAnthropic's request hook once without rebuilding its Pydantic model."""
    original_get_request_payload = getattr(ChatAnthropic, "_get_request_payload")  # noqa: B009
    if getattr(original_get_request_payload, "__lfx_thinking_compat__", False):
        return ChatAnthropic

    def get_request_payload_with_thinking_compat(self: ChatAnthropic, *args: Any, **kwargs: Any) -> dict:
        payload = original_get_request_payload(self, *args, **kwargs)
        _ensure_thinking_field(payload)
        return payload

    setattr(get_request_payload_with_thinking_compat, "__lfx_thinking_compat__", True)  # noqa: B010
    setattr(ChatAnthropic, "_get_request_payload", get_request_payload_with_thinking_compat)  # noqa: B010
    return ChatAnthropic


# Do not subclass ChatAnthropic here. Pydantic 2.14 can leave its inherited
# fields deferred during server startup; rebuilding a subclass then resolves
# those fields without their defaults. Patch the request hook once and keep the
# already-supported ChatAnthropic model and validator intact.
ChatAnthropicThinkingCompat = _install_thinking_compat()
_install_empty_system_compat()
