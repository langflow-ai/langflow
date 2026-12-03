"""The artifact content block: where it may sit, what it must never carry, and version skew."""

import json

import pytest
from langflow.schema.content_types import ArtifactContent as LangflowArtifactContent
from langflow.schema.content_types import UnknownContent as LangflowUnknownContent
from lfx.schema.content_types import ARTIFACT_KINDS, ArtifactContent, ContentBlock, TextContent, ToolContent
from lfx.schema.legacy_render import legacy_content_blocks, render_v1_content_blocks
from lfx.schema.message import Message
from lfx.utils.constants import MESSAGE_SENDER_AI
from pydantic import ValidationError

ARTIFACT_PAYLOAD = {
    "type": "artifact",
    "artifact_id": "9f1c4e0e-0000-4000-8000-000000000001",
    "artifact_key": "sales-report",
    "version": 2,
    "kind": "html",
    "language": None,
    "title": "Sales report",
    "size_bytes": 1024,
}


def _artifact(**overrides) -> ArtifactContent:
    return ArtifactContent.model_validate({**ARTIFACT_PAYLOAD, **overrides})


def test_should_carry_only_a_reference_when_an_artifact_block_is_built():
    block = _artifact()

    dumped = block.model_dump()

    assert dumped["artifact_id"] == ARTIFACT_PAYLOAD["artifact_id"]
    assert dumped["version"] == 2
    assert "content" not in dumped


@pytest.mark.parametrize("kind", ARTIFACT_KINDS)
def test_should_accept_every_supported_kind(kind):
    assert _artifact(kind=kind).kind == kind


@pytest.mark.parametrize(
    "overrides",
    [
        {"kind": "react"},
        {"version": 0},
        {"size_bytes": -1},
        {"artifact_key": None},
        {"title": None},
    ],
)
def test_should_refuse_a_malformed_artifact_block(overrides):
    with pytest.raises(ValidationError):
        _artifact(**overrides)


def test_should_keep_artifact_content_out_of_text_and_model_context():
    """The model must only ever see the artifact's content through read_artifact."""
    message = Message(
        text="Sales report (v2)",
        sender=MESSAGE_SENDER_AI,
        content_blocks=[ContentBlock(title="Artifact", contents=[_artifact()])],
    )

    assert message.text == "Sales report (v2)"
    assert message.get_text() == "Sales report (v2)"
    assert message.to_lc_message().content == "Sales report (v2)"
    assert "artifact" not in message.to_lc_message().content


def test_should_degrade_an_unknown_content_type_instead_of_failing_the_list():
    """A block from a newer producer must not make the whole message unreadable."""
    message = Message(
        text="hi",
        content_blocks=[{"type": "something_new_in_1_15", "payload": {"a": 1}}, _artifact()],
    )

    unknown = message.content_blocks[0]
    assert unknown.type == "something_new_in_1_15"
    assert unknown.model_dump()["payload"] == {"a": 1}
    assert isinstance(message.content_blocks[1], ArtifactContent)


def test_should_still_refuse_a_block_with_no_type_at_all():
    with pytest.raises(ValidationError):
        Message(text="hi", content_blocks=[{"payload": 1}])


def test_should_survive_the_v1_projection_when_nested_in_a_group():
    """The projection test §2 asks for: the card is painted from a group's leaves."""
    blocks = [ContentBlock(title="Artifact", contents=[_artifact()]).model_dump()]

    projected = legacy_content_blocks(blocks)

    assert len(projected) == 1
    assert projected[0]["title"] == "Artifact"
    assert [leaf["type"] for leaf in projected[0]["contents"]] == ["artifact"]
    assert projected[0]["contents"][0]["artifact_id"] == ARTIFACT_PAYLOAD["artifact_id"]


def test_should_lose_a_top_level_artifact_leaf_that_sits_beside_no_tool_call():
    """Why the plain node must emit a group: this is the deletion the projection does."""
    projected = legacy_content_blocks([_artifact().model_dump()])

    assert projected == []


def test_should_fold_a_top_level_artifact_leaf_into_the_reconstructed_agent_group():
    """The agent path: the artifact leaf rides beside the tool_use leaf into "Agent Steps"."""
    blocks = [ToolContent(name="create_artifact").model_dump(), _artifact().model_dump()]

    projected = legacy_content_blocks(blocks)

    assert len(projected) == 1
    assert projected[0]["title"] == "Agent Steps"
    assert [leaf["type"] for leaf in projected[0]["contents"]] == ["tool_use", "artifact"]
    assert "contents" not in projected[0]["contents"][1]


def test_should_drop_an_artifact_nested_inside_a_tool_leaf():
    """Why the lift targets the top level: the projection strips every leaf's ``contents``."""
    tool = ToolContent(name="create_artifact", contents=[_artifact()])

    projected = legacy_content_blocks([tool.model_dump()])

    assert projected[0]["contents"][0]["type"] == "tool_use"
    assert "contents" not in projected[0]["contents"][0]


def test_should_project_an_artifact_group_read_back_from_the_database():
    """A history reload goes through serialized dicts, not live models."""
    stored = Message(
        text="Sales report (v2)",
        content_blocks=[ContentBlock(title="Artifact", contents=[_artifact()]), TextContent(text="Sales report (v2)")],
    ).model_dump()["content_blocks"]

    projected = render_v1_content_blocks(stored)

    artifacts = [leaf for group in projected for leaf in group["contents"] if leaf["type"] == "artifact"]
    assert len(artifacts) == 1
    assert artifacts[0]["artifact_key"] == "sales-report"


def test_should_keep_the_agent_block_when_a_message_row_is_read_back_as_json():
    """A history reload hands the v1 model a JSON string, not a list of dicts."""
    agent_message = Message(
        text="Saved it.",
        sender=MESSAGE_SENDER_AI,
        content_blocks=[ToolContent(name="create_artifact"), _artifact()],
    )
    stored = json.dumps(agent_message.model_dump()["content_blocks"])

    projected = render_v1_content_blocks(stored)

    assert projected[0]["title"] == "Agent Steps"
    assert [leaf["type"] for leaf in projected[0]["contents"]] == ["tool_use", "artifact"]


def test_should_offer_the_same_members_in_both_content_types_copies():
    """The two copies have drifted before; an artifact block must validate in either."""
    assert LangflowArtifactContent.model_validate(ARTIFACT_PAYLOAD).artifact_key == "sales-report"
    assert LangflowUnknownContent.model_validate({"type": "future"}).type == "future"
    assert set(LangflowArtifactContent.model_fields) == set(ArtifactContent.model_fields)
