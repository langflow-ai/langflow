"""Lifting a tool's content blocks into the agent message, and everything that must not be lifted."""

import json

import pytest
from fastapi.encoders import jsonable_encoder
from langchain_core.messages import ToolMessage
from lfx.base.agents.events import handle_on_tool_end
from lfx.base.tools.component_tool import ComponentStructuredTool
from lfx.schema.content_types import ArtifactContent, TextContent, ToolContent
from lfx.schema.message import Message
from lfx.schema.tool_blocks import (
    TOOL_BLOCKS_KEY,
    build_tool_block_payload,
    extract_artifact_blocks,
    strip_tool_blocks,
)

ARTIFACT_ITEM = {
    "type": "artifact",
    "artifact_id": "9f1c4e0e-0000-4000-8000-000000000001",
    "artifact_key": "sales-report",
    "version": 1,
    "kind": "html",
    "title": "Sales report",
    "size_bytes": 12,
}


def _tool_message(artifact) -> ToolMessage:
    return ToolMessage(content="Saved 'sales-report' v1", artifact=artifact, tool_call_id="call-1", name="x")


async def _run_tool_end(artifact):
    """Drive the real handler for one completed tool call, capturing what it published."""
    agent_message = Message(text="", content_blocks=[])
    tool_content = ToolContent(name="create_artifact", tool_input={})
    agent_message.content_blocks.append(tool_content)
    published: list[Message] = []

    async def send_message_callback(*, message, skip_db_update=False):  # noqa: ARG001
        # Snapshot the blocks at publication time: the card has to be in the
        # payload this one call emits, not added afterwards.
        published.append([block.model_copy(deep=True) for block in message.content_blocks])
        return message

    event = {"run_id": "run-1", "name": "create_artifact", "data": {"output": _tool_message(artifact)}}
    await handle_on_tool_end(
        event,
        agent_message,
        {"create_artifact_run-1": tool_content},
        send_message_callback,
        start_time=0.0,
    )
    return agent_message, published


async def test_should_lift_an_artifact_block_before_the_single_publication():
    agent_message, published = await _run_tool_end({TOOL_BLOCKS_KEY: [ARTIFACT_ITEM]})

    assert len(published) == 1
    assert [block.type for block in published[0]] == ["tool_use", "artifact"]
    assert published[0][1].artifact_key == "sales-report"
    assert [block.type for block in agent_message.content_blocks] == ["tool_use", "artifact"]


@pytest.mark.parametrize(
    "artifact",
    [
        None,
        {"files": [{"path": "report.html"}]},
        {"blocks": [ARTIFACT_ITEM]},
        {TOOL_BLOCKS_KEY: "not-a-list"},
        {TOOL_BLOCKS_KEY: []},
        {TOOL_BLOCKS_KEY: [{"type": "text", "text": "hi"}]},
        {TOOL_BLOCKS_KEY: [{**ARTIFACT_ITEM, "kind": "react"}]},
        {TOOL_BLOCKS_KEY: [{**ARTIFACT_ITEM, "artifact_id": None}]},
        {TOOL_BLOCKS_KEY: ["artifact"]},
        "a plain string result",
    ],
)
async def test_should_lift_nothing_else_a_tool_returns(artifact):
    """A tool with its own ``files`` / ``blocks`` key must not change chat history."""
    agent_message, published = await _run_tool_end(artifact)

    assert [block.type for block in agent_message.content_blocks] == ["tool_use"]
    assert [block.type for block in published[0]] == ["tool_use"]


async def test_should_not_publish_the_internal_channel_in_the_tool_output():
    """The step row and the stored history show the tool's own result, not the transport."""
    agent_message, published = await _run_tool_end({TOOL_BLOCKS_KEY: [ARTIFACT_ITEM]})

    for blocks in (published[0], agent_message.content_blocks):
        output = blocks[0].output
        assert output.content == "Saved 'sales-report' v1"
        assert output.artifact is None
        assert TOOL_BLOCKS_KEY not in json.dumps(jsonable_encoder(output))


async def test_should_keep_what_the_tool_itself_put_on_the_artifact():
    """Only the channel key is removed; a tool's own artifact data is its result."""
    agent_message, _ = await _run_tool_end({TOOL_BLOCKS_KEY: [ARTIFACT_ITEM], "rows": 2})

    assert agent_message.content_blocks[0].output.artifact == {"rows": 2}


@pytest.mark.parametrize("artifact", [None, {"files": [{"path": "report.html"}]}, {"blocks": [ARTIFACT_ITEM]}])
async def test_should_leave_an_ordinary_tool_output_untouched(artifact):
    agent_message, _ = await _run_tool_end(artifact)

    assert agent_message.content_blocks[0].output.artifact == artifact


def test_should_strip_the_channel_off_a_bare_payload_too():
    assert strip_tool_blocks({"text": "hi", TOOL_BLOCKS_KEY: [ARTIFACT_ITEM]}) == {"text": "hi"}
    assert strip_tool_blocks({TOOL_BLOCKS_KEY: [ARTIFACT_ITEM]}) is None
    assert strip_tool_blocks("plain") == "plain"


async def test_should_keep_the_tool_row_and_its_timing_when_a_block_is_lifted():
    agent_message, _ = await _run_tool_end({TOOL_BLOCKS_KEY: [ARTIFACT_ITEM]})

    tool_block = agent_message.content_blocks[0]
    assert tool_block.header["title"] == "Executed **create_artifact**"
    assert tool_block.duration is not None


def test_should_read_blocks_off_a_bare_payload_without_a_tool_message():
    """Not every path wraps the result: a tool called without a tool_call_id returns the payload."""
    blocks = extract_artifact_blocks({TOOL_BLOCKS_KEY: [ARTIFACT_ITEM]})

    assert [block.artifact_key for block in blocks] == ["sales-report"]


def test_should_drop_only_the_malformed_item_of_a_mixed_list():
    blocks = extract_artifact_blocks({TOOL_BLOCKS_KEY: [{**ARTIFACT_ITEM, "version": 0}, ARTIFACT_ITEM]})

    assert [block.version for block in blocks] == [1]


def test_should_return_plain_text_when_a_message_result_carries_no_blocks():
    """Every existing tool-mode component must keep the result shape it has today."""
    payload = build_tool_block_payload(Message(text="just text"))

    assert payload == "just text"


def test_should_carry_blocks_beside_the_text_when_a_message_result_has_them():
    message = Message(
        text="Saved 'sales-report' v1",
        content_blocks=[ArtifactContent.model_validate(ARTIFACT_ITEM), TextContent(text="Saved 'sales-report' v1")],
    )

    payload = build_tool_block_payload(message)

    assert payload["text"] == "Saved 'sales-report' v1"
    assert [item["type"] for item in payload[TOOL_BLOCKS_KEY]] == ["artifact"]


def test_should_show_the_model_only_the_text_of_a_block_payload():
    content, artifact = ComponentStructuredTool._content_and_artifact(
        {"text": "Saved 'sales-report' v1", TOOL_BLOCKS_KEY: [ARTIFACT_ITEM]}
    )

    assert content == "Saved 'sales-report' v1"
    assert artifact[TOOL_BLOCKS_KEY][0]["artifact_key"] == "sales-report"


def test_should_leave_an_ordinary_tool_result_untouched_by_the_payload_split():
    assert ComponentStructuredTool._content_and_artifact("plain") == ("plain", None)
    content, artifact = ComponentStructuredTool._content_and_artifact({"rows": 2})
    assert content == {"rows": 2}
    assert artifact == {"rows": 2}
