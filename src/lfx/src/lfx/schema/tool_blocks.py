"""The ``_lf_blocks`` channel: how a tool hands content blocks to the agent message.

A tool's return value is flattened to text before the model sees it, so a
``Message`` result's ``content_blocks`` used to be thrown away. Blocks now travel
beside the text on the LangChain *artifact* of the tool result -- the model reads
the content, never the artifact -- and ``handle_on_tool_end`` lifts them into the
agent message.

Only ``artifact`` blocks are lifted. A tool is free to put anything else under
``_lf_blocks``; this build ignores it rather than letting an arbitrary producer
write into chat history.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from lfx.log.logger import logger
from lfx.schema.content_types import ArtifactContent, TextContent

if TYPE_CHECKING:
    from lfx.schema.message import Message

TOOL_BLOCKS_KEY = "_lf_blocks"


def build_tool_block_payload(message: Message) -> str | dict[str, Any]:
    """Render a ``Message`` tool result as text, carrying its non-text blocks along.

    Returns the plain text when there is nothing to carry, so every existing
    tool-mode component keeps the exact result shape it has today.
    """
    text = message.get_text()
    if not isinstance(text, str):
        text = ""
    blocks = [block for block in message.content_blocks if not isinstance(block, TextContent)]
    if not blocks:
        return text
    return {"text": text, TOOL_BLOCKS_KEY: [block.model_dump() for block in blocks]}


def strip_tool_blocks(output: Any) -> Any:
    """Return one tool result with the internal channel taken off its artifact.

    ``ToolContent.output`` is what the agent step row renders and what the message
    stores in history, so the channel must not reach it: its blocks are already
    lifted onto the message, and anything the tool itself put on the artifact stays.
    An artifact left empty becomes ``None``, the shape every other tool has.
    """
    artifact = getattr(output, "artifact", None)
    if isinstance(artifact, dict) and TOOL_BLOCKS_KEY in artifact and hasattr(output, "model_copy"):
        return output.model_copy(update={"artifact": _without_blocks(artifact)})
    if isinstance(output, dict) and TOOL_BLOCKS_KEY in output:
        return _without_blocks(output)
    return output


def _without_blocks(payload: dict[str, Any]) -> dict[str, Any] | None:
    remaining = {key: value for key, value in payload.items() if key != TOOL_BLOCKS_KEY}
    return remaining or None


def extract_artifact_blocks(output: Any) -> list[ArtifactContent]:
    """Pull the valid artifact blocks out of one tool result.

    ``output`` is whatever ``on_tool_end`` carried: a ``ToolMessage`` (the agent
    path, where the payload rides on ``.artifact``) or the bare payload. Anything
    else, and any item that is not a well-formed artifact block, yields nothing --
    a tool that returns its own ``files`` or ``blocks`` key must leave the agent
    message's content blocks untouched.
    """
    payload = getattr(output, "artifact", None)
    if payload is None and isinstance(output, dict):
        payload = output
    if not isinstance(payload, dict):
        return []
    items = payload.get(TOOL_BLOCKS_KEY)
    if not isinstance(items, list):
        return []

    blocks: list[ArtifactContent] = []
    for item in items:
        if not isinstance(item, dict) or item.get("type") != "artifact":
            continue
        try:
            blocks.append(ArtifactContent.model_validate(item))
        except ValidationError as exc:
            # Fields only, never values: a block carries a user-authored title.
            logger.warning(
                "Dropping malformed artifact block from tool result (invalid fields: %s)",
                sorted({str(error["loc"][0]) for error in exc.errors() if error["loc"]}),
            )
    return blocks
