"""The Chat Artifact component as a plain node: one card-ready message, one version per run."""

import pytest
from langflow.services.database.models.artifact.model import (
    ARTIFACT_CONTENT_MAX_BYTES,
    ARTIFACT_KEY_MAX_LENGTH,
    PlaygroundArtifact,
)
from langflow.services.deps import session_scope
from langflow.services.playground_artifacts.exceptions import (
    ArtifactAnonymousActorError,
    ArtifactEmptyInputError,
    ArtifactValidationError,
)
from langflow.services.playground_artifacts.validation import validate_artifact_key
from lfx.components.files_and_knowledge.chat_artifact import ChatArtifactComponent, _slug
from lfx.components.input_output.chat_output import ChatOutput
from lfx.schema.content_types import ArtifactContent, ContentBlock
from lfx.schema.legacy_render import render_v1_content_blocks
from sqlmodel import select

from tests.base import ComponentTestBaseWithClient

_NODE_DEFAULTS = {
    "title": "Sales Report",
    "kind": "html",
    "content": "<p>Revenue is up.</p>",
    "language": "",
}


def _component(user_id, **kwargs) -> ChatArtifactComponent:
    return ChatArtifactComponent(**{**_NODE_DEFAULTS, **kwargs}, _user_id=user_id, _session_id="session-a")


def _only_block(message) -> ArtifactContent:
    group = message.content_blocks[0]
    assert isinstance(group, ContentBlock), message.content_blocks
    return group.contents[0]


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Sales Report", "sales-report"),
        ("  Q3  Plan!  ", "q3-plan"),
        (None, "artifact"),
        ("", "artifact"),
        ("   ", "artifact"),
    ],
)
def test_should_keep_an_ascii_title_readable_as_its_key(title, expected):
    assert _slug(title) == expected


@pytest.mark.parametrize(
    "titles",
    [
        ("売上レポート", "人事計画"),
        ("매출 보고서", "인사 계획"),
        ("销售报告", "人事计划"),
        ("Отчёт по продажам", "Кадровый план"),
        ("تقرير المبيعات", "خطة الموارد"),
        # The ASCII part alone is identical, so only the whole title can tell them apart.
        ("売上レポート Q3", "人事計画 Q3"),
        # Punctuation-only titles leave nothing to slug either.
        ("###", "???"),
    ],
)
def test_should_give_two_titles_of_the_same_script_two_keys(titles):
    first, second = titles

    assert _slug(first) != _slug(second)


@pytest.mark.parametrize("title", ["売上レポート", "Отчёт по продажам", "###", "Sales Report"])
def test_should_give_one_title_the_same_key_every_time(title):
    """Re-running a node must revise one artifact, so the key has to be stable."""
    assert _slug(title) == _slug(f" {title} ")


@pytest.mark.parametrize("title", ["売" * 255, ("あ" * 100) + ("a" * 155), "x" * 255, "###"])
def test_should_return_a_storable_key_for_a_title_at_the_length_limit(title):
    key = _slug(title)

    assert len(key) <= ARTIFACT_KEY_MAX_LENGTH
    # The write path validates the derived key; a key it refuses is not a key.
    assert validate_artifact_key(key) == key


class TestChatArtifactComponent(ComponentTestBaseWithClient):
    @pytest.fixture
    def component_class(self):
        return ChatArtifactComponent

    @pytest.fixture
    def default_kwargs(self, active_user):
        return {**_NODE_DEFAULTS, "_user_id": active_user.id, "_session_id": "session-a"}

    @pytest.fixture
    def file_names_mapping(self):
        """New component: it exists in no earlier version, so there is no file name to map."""
        return []

    async def test_should_emit_a_card_ready_message_when_the_node_runs(self, active_user):
        message = await _component(active_user.id).build_artifact_message()

        block = _only_block(message)
        assert block.type == "artifact"
        assert (block.artifact_key, block.version, block.kind, block.title) == (
            "sales-report",
            1,
            "html",
            "Sales Report",
        )
        assert block.size_bytes == len(b"<p>Revenue is up.</p>")
        # The reference travels, the document does not.
        assert "Revenue is up" not in str(message.model_dump())
        assert message.text == "Sales Report (v1)"

    async def test_should_survive_the_v1_projection_so_the_card_can_paint(self, active_user):
        """A top-level leaf would be deleted here; the node emits a group for that reason."""
        message = await _component(active_user.id).build_artifact_message()

        projected = render_v1_content_blocks(message.model_dump()["content_blocks"])

        assert [leaf["type"] for leaf in projected[0]["contents"]] == ["artifact"]

    async def test_should_add_the_next_version_when_the_node_runs_again_in_the_same_session(self, active_user):
        first = await _component(active_user.id).build_artifact_message()
        second = await _component(active_user.id, content="<p>Revenue is flat.</p>").build_artifact_message()

        assert (_only_block(first).version, _only_block(second).version) == (1, 2)
        assert _only_block(first).artifact_id == _only_block(second).artifact_id
        async with session_scope() as session:
            artifact = (
                await session.exec(select(PlaygroundArtifact).where(PlaygroundArtifact.user_id == active_user.id))
            ).one()
        assert artifact.latest_version == 2

    async def test_should_keep_the_artifact_group_through_chat_output(self, active_user):
        """Chat Output rewrites the message's text; the card must not be rewritten away."""
        message = await _component(active_user.id).build_artifact_message()
        chat_output = ChatOutput(input_value=message, should_store_message=False, _session_id="session-a")

        result = await chat_output.message_response()

        assert _only_block(result).artifact_key == "sales-report"

    async def test_should_derive_a_key_from_the_title_when_it_slugs_to_nothing(self, active_user):
        message = await _component(active_user.id, title="###").build_artifact_message()

        assert _only_block(message).artifact_key == _slug("###")
        assert _only_block(message).artifact_key != "artifact"
        assert _only_block(message).title == "###"

    @pytest.mark.parametrize(
        ("overrides", "error", "message"),
        [
            ({"content": "   "}, ArtifactEmptyInputError, "Artifact content is empty."),
            (
                {"kind": "react"},
                ArtifactValidationError,
                "Kind 'react' isn't supported. Use html, markdown, svg, mermaid or code.",
            ),
            (
                {"content": "x" * int(2.4 * 1024 * 1024)},
                ArtifactValidationError,
                "Artifact is 2.4 MB; the limit is 2 MB.",
            ),
            (
                {"content": '<script src="https://cdn.example.com/x.js"></script>'},
                ArtifactValidationError,
                "External scripts aren't allowed. Use artifact-lib:chartjs or artifact-lib:mermaid.",
            ),
        ],
    )
    async def test_should_refuse_loudly_and_write_nothing(self, active_user, overrides, error, message):
        """A node that cannot store its artifact must go red, not pass an empty message on."""
        with pytest.raises(error) as refusal:
            await _component(active_user.id, **overrides).build_artifact_message()

        assert str(refusal.value) == message
        async with session_scope() as session:
            rows = (
                await session.exec(select(PlaygroundArtifact).where(PlaygroundArtifact.user_id == active_user.id))
            ).all()
        assert rows == []

    async def test_should_state_the_cap_with_one_number(self, active_user):
        """The limit in the message and the limit enforced must be the same number."""
        with pytest.raises(ArtifactValidationError) as refusal:
            await _component(active_user.id, content="x" * (ARTIFACT_CONTENT_MAX_BYTES + 1)).build_artifact_message()

        assert str(refusal.value).endswith("the limit is 2 MB.")

    async def test_should_refuse_a_run_with_no_account_to_own_the_artifact(self):
        component = ChatArtifactComponent(title="T", kind="markdown", content="# hi")

        with pytest.raises(ArtifactAnonymousActorError) as refusal:
            await component.build_artifact_message()

        assert "signed in" in str(refusal.value)

    @pytest.mark.parametrize(
        "content",
        [
            '<script src="artifact-lib:chartjs"></script><canvas id="c"></canvas>',
            '<script src="ARTIFACT-LIB:MERMAID"></script>',
            "<script>const x = 1;</script>",
        ],
    )
    async def test_should_allow_the_bundled_libraries_and_inline_scripts(self, active_user, content):
        message = await _component(active_user.id, content=content).build_artifact_message()

        assert _only_block(message).version == 1
