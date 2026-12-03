"""The three agent tools: what they write, what they refuse, and what the model gets to see."""

from uuid import uuid4

import pytest
from langchain_core.messages import ToolMessage
from langflow.services.auth.utils import get_password_hash
from langflow.services.database.models.artifact.model import PlaygroundArtifact, PlaygroundArtifactVersion
from langflow.services.database.models.user.model import User
from langflow.services.deps import session_scope
from lfx.components.files_and_knowledge._chat_artifact_formatting import READ_MAX_BYTES, READ_MAX_LINES
from lfx.components.files_and_knowledge.chat_artifact import ChatArtifactComponent
from lfx.schema.tool_blocks import extract_artifact_blocks
from lfx.services.authorization.base import PUBLIC_ANONYMOUS_ACTOR_ID
from sqlalchemy import func
from sqlmodel import select

from tests.base import ComponentTestBaseWithClient

REPORT = "<h1>Q3</h1>\n<p>Revenue is up.</p>"
_CREATE_DEFAULTS = {"title": "Q3 Plan", "kind": "html", "content": REPORT}


async def _tools(user_id) -> dict:
    component = ChatArtifactComponent(_user_id=user_id, _session_id="session-a")
    return {tool.name: tool for tool in await component._get_tools()}


async def _call(user_id, tool_name: str, **args) -> ToolMessage:
    """Invoke a tool the way an agent does: as a tool call, so the artifact comes back."""
    tool = (await _tools(user_id))[tool_name]
    return await tool.ainvoke({"name": tool_name, "args": args, "id": "call-1", "type": "tool_call"})


async def _create(user_id, **overrides) -> ToolMessage:
    return await _call(user_id, "create_artifact", **{**_CREATE_DEFAULTS, **overrides})


async def _count(model, *where) -> int:
    async with session_scope() as session:
        return (await session.exec(select(func.count()).select_from(model).where(*where))).one()


async def _stored_content(user_id) -> str:
    async with session_scope() as session:
        artifact = (await session.exec(select(PlaygroundArtifact).where(PlaygroundArtifact.user_id == user_id))).one()
        version = (
            await session.exec(
                select(PlaygroundArtifactVersion)
                .where(PlaygroundArtifactVersion.artifact_id == artifact.id)
                .order_by(PlaygroundArtifactVersion.version.desc())
            )
        ).first()
        return version.content


class TestChatArtifactComponentTools(ComponentTestBaseWithClient):
    """Tool Mode of the same component; the node surface is covered in ``test_chat_artifact_node.py``."""

    @pytest.fixture
    def component_class(self):
        return ChatArtifactComponent

    @pytest.fixture
    def default_kwargs(self, active_user):
        return {**_CREATE_DEFAULTS, "_user_id": active_user.id, "_session_id": "session-a"}

    @pytest.fixture
    def file_names_mapping(self):
        """New component: it exists in no earlier version, so there is no file name to map."""
        return []

    async def test_should_register_exactly_the_three_artifact_tools(self, active_user):
        assert sorted(await _tools(active_user.id)) == ["create_artifact", "read_artifact", "update_artifact"]

    async def test_should_name_both_bundled_libraries_in_the_create_description(self, active_user):
        """The model has to get the script names right on the first try."""
        description = (await _tools(active_user.id))["create_artifact"].description

        assert 'src="artifact-lib:chartjs"' in description
        assert 'src="artifact-lib:mermaid"' in description
        assert "echarts" not in description.lower()

    @pytest.mark.parametrize("tool_name", ["create_artifact", "update_artifact"])
    async def test_should_name_the_blocked_remote_resources_in_every_writing_description(self, active_user, tool_name):
        """A webfont or remote image fails silently, so both writing tools must warn before the model emits one."""
        description = (await _tools(active_user.id))[tool_name].description.lower()

        assert "stylesheets" in description
        assert "webfonts" in description
        assert "remote images" in description
        assert "fetch" in description
        assert "system font" in description
        assert "data: uri" in description
        assert "inline <style> is unrestricted" in description

    async def test_should_keep_the_resource_rules_off_the_read_description(self, active_user):
        """Reading cannot introduce a blocked resource; the rules only spend attention where a write can."""
        description = (await _tools(active_user.id))["read_artifact"].description.lower()

        assert "webfonts" not in description
        assert "system font" not in description

    async def test_should_hand_the_block_to_the_chat_and_only_text_to_the_model(self, active_user):
        result = await _create(active_user.id)

        assert result.content == "Saved 'q3-plan' v1"
        assert "Revenue is up" not in result.content
        (block,) = extract_artifact_blocks(result)
        assert (block.artifact_key, block.version, block.kind) == ("q3-plan", 1, "html")
        assert block.size_bytes == len(REPORT.encode("utf-8"))
        assert await _count(PlaygroundArtifactVersion) == 1

    async def test_should_add_a_version_when_create_names_an_existing_id(self, active_user):
        await _create(active_user.id)

        result = await _create(active_user.id, id="q3-plan", content="<h1>Q3</h1>\n<p>Revenue is flat.</p>")

        assert result.content == "Saved 'q3-plan' v2"
        assert await _count(PlaygroundArtifactVersion) == 2

    async def test_should_replace_exactly_one_match_and_create_the_next_version(self, active_user):
        await _create(active_user.id)

        result = await _call(active_user.id, "update_artifact", id="q3-plan", old_text="up", new_text="down")

        assert result.content == "Updated 'q3-plan' to v2"
        assert extract_artifact_blocks(result)[0].version == 2
        assert await _stored_content(active_user.id) == "<h1>Q3</h1>\n<p>Revenue is down.</p>"

    async def test_should_give_two_updates_in_one_run_consecutive_versions(self, active_user):
        await _create(active_user.id)

        first = await _call(active_user.id, "update_artifact", id="q3-plan", old_text="Revenue", new_text="Income")
        second = await _call(active_user.id, "update_artifact", id="q3-plan", old_text="Q3", new_text="Q4")

        assert (extract_artifact_blocks(first)[0].version, extract_artifact_blocks(second)[0].version) == (2, 3)
        assert await _stored_content(active_user.id) == "<h1>Q4</h1>\n<p>Income is up.</p>"

    @pytest.mark.parametrize(
        ("old_text", "expected"),
        [
            ("missing text", "Text to replace wasn't found in 'q3-plan' v1."),
            ("<", "Text to replace appears 4 times in 'q3-plan' v1. Include more surrounding text."),
            ("", "Text to replace is empty."),
        ],
    )
    async def test_should_refuse_an_ambiguous_or_absent_replacement_without_writing(
        self, active_user, old_text, expected
    ):
        await _create(active_user.id)

        result = await _call(active_user.id, "update_artifact", id="q3-plan", old_text=old_text, new_text="x")

        assert result.content == expected
        assert result.artifact is None
        assert await _count(PlaygroundArtifactVersion) == 1
        assert await _stored_content(active_user.id) == REPORT

    async def test_should_refuse_a_revision_another_writer_overtook_inside_the_gap(self, active_user, monkeypatch):
        """The read and the write are a gap: the version claim has to decide who wins.

        The competing version is committed after the tool has read v1 and before its
        own write, by wrapping the real write path -- the call that commits is still
        the real one.
        """
        import langflow.services.playground_artifacts.service as service_module

        real_create = service_module.create_artifact_revision
        overtaken = False

        async def create_after_a_competing_commit(session, **kwargs):
            nonlocal overtaken
            if not overtaken and kwargs.get("expected_version") is not None:
                overtaken = True
                async with session_scope() as other:
                    await real_create(
                        other,
                        actor_id=active_user.id,
                        key="q3-plan",
                        title="Q3 Plan",
                        kind="html",
                        content="<h1>Q3</h1>\n<p>Someone else was here.</p>",
                    )
            return await real_create(session, **kwargs)

        await _create(active_user.id)
        monkeypatch.setattr(service_module, "create_artifact_revision", create_after_a_competing_commit)

        result = await _call(active_user.id, "update_artifact", id="q3-plan", old_text="up", new_text="down")

        assert result.content == "Artifact was revised by another writer: expected version 1, current version is 2."
        assert result.artifact is None
        # Two versions: the original and the competitor's. The refused update wrote nothing.
        assert await _count(PlaygroundArtifactVersion) == 2
        assert "Someone else was here." in await _stored_content(active_user.id)

    async def test_should_read_a_small_artifact_whole_with_line_numbers(self, active_user):
        await _create(active_user.id)

        result = await _call(active_user.id, "read_artifact", id="q3-plan")

        assert result.content.splitlines() == [
            "'q3-plan' v1 (html, 2 lines)",
            "     1: <h1>Q3</h1>",
            "     2: <p>Revenue is up.</p>",
        ]
        assert result.artifact is None

    async def test_should_read_a_large_artifact_as_an_outline_within_the_byte_cap(self, active_user):
        content = "\n".join(['<div id="chart"></div>', *[f"<p>row {number} {'x' * 200}</p>" for number in range(900)]])
        await _create(active_user.id, content=content)

        result = await _call(active_user.id, "read_artifact", id="q3-plan")

        assert "Outline below" in result.content
        assert '<div id="chart">' in result.content
        assert len(result.content.encode("utf-8")) <= READ_MAX_BYTES

    async def test_should_cap_a_range_read_at_the_byte_limit(self, active_user):
        await _create(active_user.id, content="\n".join(["y" * 400] * (READ_MAX_LINES - 1)))

        result = await _call(active_user.id, "read_artifact", id="q3-plan", start_line=1, line_count=READ_MAX_LINES)

        assert len(result.content.encode("utf-8")) <= READ_MAX_BYTES

    async def test_should_say_a_range_is_past_the_end_rather_than_returning_nothing(self, active_user):
        await _create(active_user.id, title="Release Notes 1 14", content="\n".join(["note"] * 1420))

        result = await _call(active_user.id, "read_artifact", id="release-notes-1-14", start_line=2000)

        assert result.content == "'release-notes-1-14' v1 has 1420 lines; start_line 2000 is past the end."

    @pytest.mark.parametrize("tool_name", ["update_artifact", "read_artifact"])
    async def test_should_refuse_an_unknown_id(self, active_user, tool_name):
        args = {"id": "q3-plan"} | ({"old_text": "a", "new_text": "b"} if tool_name == "update_artifact" else {})

        result = await _call(active_user.id, tool_name, **args)

        assert result.content == "No artifact 'q3-plan' in this session."
        assert result.artifact is None

    async def test_should_not_see_another_users_artifact(self, active_user):
        """Keys are per owner: one user's id must not resolve to another user's artifact."""
        async with session_scope() as session:
            other = User(
                username=f"artifact-other-{uuid4().hex[:8]}",
                password=get_password_hash("pw-123"),
                is_active=True,
            )
            session.add(other)
            await session.flush()
            other_id = other.id
        await _create(other_id)

        result = await _call(active_user.id, "read_artifact", id="q3-plan")

        assert result.content == "No artifact 'q3-plan' in this session."

    @pytest.mark.parametrize(
        ("overrides", "expected"),
        [
            ({"content": " "}, "Artifact content is empty."),
            ({"kind": "react"}, "Kind 'react' isn't supported. Use html, markdown, svg, mermaid or code."),
            ({"content": "x" * int(2.4 * 1024 * 1024)}, "Artifact is 2.4 MB; the limit is 2 MB."),
            (
                {"content": '<script src="https://cdn.example.com/chart.js"></script>'},
                "External scripts aren't allowed. Use artifact-lib:chartjs or artifact-lib:mermaid.",
            ),
            (
                {"kind": "svg", "content": '<svg><script src="//evil.example/x.js"></script></svg>'},
                "External scripts aren't allowed. Use artifact-lib:chartjs or artifact-lib:mermaid.",
            ),
            ({"kind": "markdown", "language": "python"}, None),
        ],
    )
    async def test_should_return_the_refusal_as_the_tools_answer_and_write_nothing(
        self, active_user, overrides, expected
    ):
        """A refusal the model can act on is the result, not a crash — but nothing is stored."""
        result = await _create(active_user.id, **overrides)

        if expected is not None:
            assert result.content == expected
        assert result.artifact is None
        assert await _count(PlaygroundArtifact) == 0

    async def test_should_allow_a_bundled_library_script(self, active_user):
        result = await _create(
            active_user.id,
            content='<canvas id="c"></canvas><script src="artifact-lib:chartjs"></script>',
        )

        assert result.content == "Saved 'q3-plan' v1"

    async def test_should_refuse_an_anonymous_public_actor_rather_than_skip_the_write(self):
        result = await _create(PUBLIC_ANONYMOUS_ACTOR_ID)

        assert "signed in" in result.content
        assert result.artifact is None
        assert await _count(PlaygroundArtifact) == 0

    async def test_should_let_an_unexpected_failure_surface_instead_of_reading_as_a_result(
        self, active_user, monkeypatch
    ):
        """Only this feature's refusals become text; anything else must not look like success."""
        import langflow.services.playground_artifacts.service as service_module

        async def boom(*_args, **_kwargs):
            msg = "database is on fire"
            raise RuntimeError(msg)

        monkeypatch.setattr(service_module, "create_artifact_revision", boom)

        with pytest.raises(RuntimeError, match="database is on fire"):
            await _create(active_user.id)

    @pytest.mark.parametrize(
        "titles",
        [
            ("売上レポート", "人事計画"),
            ("Отчёт по продажам", "Кадровый план"),
            ("تقرير المبيعات", "خطة الموارد"),
            # Same ASCII remainder: only the whole title separates these two.
            ("売上レポート Q3", "人事計画 Q3"),
        ],
    )
    async def test_should_give_two_non_latin_titles_two_artifacts(self, active_user, titles):
        """A title in any script identifies its own artifact; a second one must not revise the first."""
        first_title, second_title = titles

        first = await _create(active_user.id, title=first_title)
        second = await _create(active_user.id, title=second_title)

        first_block, second_block = extract_artifact_blocks(first)[0], extract_artifact_blocks(second)[0]
        assert first_block.artifact_key != second_block.artifact_key
        assert first_block.artifact_id != second_block.artifact_id
        assert (first_block.version, second_block.version) == (1, 1)
        assert (first_block.title, second_block.title) == (first_title, second_title)
        assert await _count(PlaygroundArtifact) == 2
        assert await _count(PlaygroundArtifactVersion) == 2

    async def test_should_give_one_non_latin_title_two_versions_of_one_artifact(self, active_user):
        """The flip side: the same title has to keep revising the artifact it created."""
        first = await _create(active_user.id, title="売上レポート")
        second = await _create(active_user.id, title="売上レポート", content="<p>Updated.</p>")

        first_block, second_block = extract_artifact_blocks(first)[0], extract_artifact_blocks(second)[0]
        assert first_block.artifact_id == second_block.artifact_id
        assert (first_block.version, second_block.version) == (1, 2)
        assert await _count(PlaygroundArtifact) == 1
        assert await _count(PlaygroundArtifactVersion) == 2

    async def test_should_let_the_model_read_back_a_non_latin_artifact_by_the_id_it_was_given(self, active_user):
        """The derived key has to be usable as an id, not just storable."""
        created = await _create(active_user.id, title="売上レポート")
        key = extract_artifact_blocks(created)[0].artifact_key

        result = await _call(active_user.id, "read_artifact", id=key)

        assert result.content.startswith(f"'{key}' v1 (html, 2 lines)")

    async def test_should_find_an_artifact_when_the_model_mis_cases_its_id(self, active_user):
        """The model echoes ids back inconsistently; the lookup normalizes like the write does."""
        await _create(active_user.id)

        result = await _call(active_user.id, "update_artifact", id="Q3-Plan", old_text="up", new_text="down")

        assert result.content == "Updated 'q3-plan' to v2"

    async def test_should_say_why_an_id_is_unusable_rather_than_claim_it_is_missing(self, active_user):
        result = await _call(active_user.id, "read_artifact", id="../etc/passwd")

        assert "must be a slug" in result.content
