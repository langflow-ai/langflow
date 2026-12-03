"""The one write path for playground artifacts: version claims, refusals and cascades."""

import asyncio
from uuid import uuid4

import pytest
from langflow.services.auth.utils import get_password_hash
from langflow.services.data_subjects.builder_account_steps import erase_artifacts
from langflow.services.data_subjects.context import EraseContext
from langflow.services.database.models.artifact.model import (
    ARTIFACT_CONTENT_MAX_BYTES,
    PlaygroundArtifact,
    PlaygroundArtifactVersion,
)
from langflow.services.database.models.user.model import User
from langflow.services.deps import session_scope
from langflow.services.playground_artifacts.exceptions import (
    ArtifactAnonymousActorError,
    ArtifactEmptyInputError,
    ArtifactValidationError,
    ArtifactVersionConflictError,
)
from langflow.services.playground_artifacts.service import create_artifact_revision
from lfx.services.authorization.base import PUBLIC_ANONYMOUS_ACTOR_ID
from sqlalchemy import func
from sqlmodel import col, select

pytestmark = pytest.mark.usefixtures("client")


async def _create_user(username: str):
    async with session_scope() as session:
        user = User(
            username=username,
            password=get_password_hash("test-password-123"),
            is_active=True,
            is_superuser=False,
        )
        session.add(user)
        await session.flush()
        return user.id


async def _revise(user_id, **overrides):
    """Run one revision in its own committed session, the way a real caller does."""
    payload = {
        "key": "report",
        "title": "Report",
        "kind": "markdown",
        "content": "# hello",
    }
    payload.update(overrides)
    async with session_scope() as session:
        revision = await create_artifact_revision(session, actor_id=user_id, **payload)
        return revision.artifact.id, revision.version.version


async def _count(model, *where) -> int:
    async with session_scope() as session:
        return (await session.exec(select(func.count()).select_from(model).where(*where))).one()


async def test_should_store_version_one_when_the_key_is_new():
    user_id = await _create_user(f"artifact-new-{uuid4().hex[:8]}")

    artifact_id, version = await _revise(user_id, session_id="session-a")

    assert version == 1
    async with session_scope() as session:
        artifact = await session.get(PlaygroundArtifact, artifact_id)
        rows = (
            await session.exec(
                select(PlaygroundArtifactVersion).where(PlaygroundArtifactVersion.artifact_id == artifact_id)
            )
        ).all()
    assert artifact.latest_version == 1
    assert artifact.kind == "markdown"
    assert artifact.flow_id is None
    assert [row.version for row in rows] == [1]
    assert rows[0].size_bytes == len(b"# hello")
    assert rows[0].session_id == "session-a"


async def test_should_append_the_next_version_when_the_same_key_is_revised():
    user_id = await _create_user(f"artifact-revise-{uuid4().hex[:8]}")

    first_id, first_version = await _revise(user_id)
    second_id, second_version = await _revise(user_id, content="# hello again")

    assert (first_version, second_version) == (1, 2)
    assert first_id == second_id
    async with session_scope() as session:
        artifact = await session.get(PlaygroundArtifact, first_id)
    assert artifact.latest_version == 2


async def test_should_scope_the_key_to_one_owner():
    """``UNIQUE(user_id, key)`` must not make one user's key block another's."""
    first = await _create_user(f"artifact-own-a-{uuid4().hex[:8]}")
    second = await _create_user(f"artifact-own-b-{uuid4().hex[:8]}")

    first_id, _ = await _revise(first)
    second_id, second_version = await _revise(second)

    assert first_id != second_id
    assert second_version == 1


async def test_should_refuse_a_revision_whose_precondition_is_stale():
    user_id = await _create_user(f"artifact-stale-{uuid4().hex[:8]}")
    await _revise(user_id)
    await _revise(user_id, content="# v2")

    with pytest.raises(ArtifactVersionConflictError) as refusal:
        await _revise(user_id, content="# v2 again", expected_version=1)

    assert refusal.value.current_version == 2
    assert "current version is 2" in str(refusal.value)
    # The refused writer must not have left a row behind.
    assert await _count(PlaygroundArtifactVersion) == 2


async def test_should_let_exactly_one_of_many_simultaneous_revisers_win():
    """One winner, and five callers told so in their own terms.

    ``UNIQUE(artifact_id, version)`` is what keeps the losers from overwriting the
    winner's row, so a read-compare-write reviser would also end at two versions.
    What the conditional UPDATE adds is the answer the losers get: a stale claim
    becomes this feature's conflict error (a 409 at the API boundary) instead of a
    raw ``IntegrityError`` escaping as a 500. Each caller here runs in its own
    committed session against the real database.
    """
    user_id = await _create_user(f"artifact-race-{uuid4().hex[:8]}")
    await _revise(user_id)

    results = await asyncio.gather(
        *(_revise(user_id, content=f"# racer {index}", expected_version=1) for index in range(6)),
        return_exceptions=True,
    )

    winners = [result for result in results if not isinstance(result, BaseException)]
    conflicts = [result for result in results if isinstance(result, ArtifactVersionConflictError)]
    assert len(winners) == 1, results
    assert len(conflicts) == 5, results
    assert winners[0][1] == 2
    assert await _count(PlaygroundArtifactVersion) == 2


async def test_should_give_concurrent_revisers_without_a_precondition_distinct_versions():
    """No precondition means "append"; the bounded retry must never reuse a number."""
    user_id = await _create_user(f"artifact-append-{uuid4().hex[:8]}")
    await _revise(user_id)

    results = await asyncio.gather(
        *(_revise(user_id, content=f"# append {index}") for index in range(3)),
        return_exceptions=True,
    )

    versions = sorted(result[1] for result in results if not isinstance(result, BaseException))
    assert len(set(versions)) == len(versions), results
    assert 1 not in versions
    async with session_scope() as session:
        artifact = (await session.exec(select(PlaygroundArtifact).where(PlaygroundArtifact.user_id == user_id))).one()
    assert artifact.latest_version == max(versions)
    assert await _count(PlaygroundArtifactVersion) == len(versions) + 1


async def test_should_refuse_an_anonymous_public_actor():
    with pytest.raises(ArtifactAnonymousActorError) as refusal:
        await _revise(PUBLIC_ANONYMOUS_ACTOR_ID)

    assert "signed in" in str(refusal.value)
    assert await _count(PlaygroundArtifact, PlaygroundArtifact.user_id == PUBLIC_ANONYMOUS_ACTOR_ID) == 0


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"content": "   "}, ArtifactEmptyInputError),
        ({"title": ""}, ArtifactEmptyInputError),
        ({"key": ""}, ArtifactEmptyInputError),
        ({"kind": ""}, ArtifactEmptyInputError),
        ({"kind": "pdf"}, ArtifactValidationError),
        ({"key": "../etc/passwd"}, ArtifactValidationError),
        ({"key": "a" * 129}, ArtifactValidationError),
        ({"title": "t" * 256}, ArtifactValidationError),
        ({"language": "python"}, ArtifactValidationError),
        ({"kind": "code", "language": "py thon"}, ArtifactValidationError),
        ({"content": "x" * (ARTIFACT_CONTENT_MAX_BYTES + 1)}, ArtifactValidationError),
    ],
)
async def test_should_refuse_bad_input_before_writing_anything(overrides, expected):
    user_id = await _create_user(f"artifact-bad-{uuid4().hex[:8]}")

    with pytest.raises(expected):
        await _revise(user_id, **overrides)

    assert await _count(PlaygroundArtifact, PlaygroundArtifact.user_id == user_id) == 0


@pytest.mark.parametrize(
    ("overrides", "sentence"),
    [
        ({"kind": "react"}, "Kind 'react' isn't supported. Use html, markdown, svg, mermaid or code."),
        ({"content": "   "}, "Artifact content is empty."),
    ],
)
async def test_should_word_a_refusal_exactly_as_the_user_reads_it(overrides, sentence):
    """These two sentences reach the user verbatim, so a typo in one has to fail a test."""
    user_id = await _create_user(f"artifact-wording-{uuid4().hex[:8]}")

    with pytest.raises((ArtifactEmptyInputError, ArtifactValidationError)) as refusal:
        await _revise(user_id, **overrides)

    assert str(refusal.value) == sentence


async def test_should_refuse_a_revision_that_changes_the_kind():
    user_id = await _create_user(f"artifact-kind-{uuid4().hex[:8]}")
    await _revise(user_id)

    with pytest.raises(ArtifactValidationError) as refusal:
        await _revise(user_id, kind="html", content="<p>hi</p>")

    assert "kind cannot change" in str(refusal.value)
    assert await _count(PlaygroundArtifactVersion) == 1


async def test_should_keep_the_stored_language_when_a_revision_omits_it():
    user_id = await _create_user(f"artifact-lang-{uuid4().hex[:8]}")
    await _revise(user_id, kind="code", language="python", content="print(1)")

    _, version = await _revise(user_id, kind="code", content="print(2)")

    assert version == 2
    async with session_scope() as session:
        artifact = (await session.exec(select(PlaygroundArtifact).where(PlaygroundArtifact.user_id == user_id))).one()
    assert artifact.language == "python"


async def test_should_remove_artifacts_and_versions_when_the_owner_is_deleted():
    user_id = await _create_user(f"artifact-cascade-{uuid4().hex[:8]}")
    artifact_id, _ = await _revise(user_id)
    await _revise(user_id, content="# v2")

    async with session_scope() as session:
        await session.delete(await session.get(User, user_id))

    assert await _count(PlaygroundArtifact, PlaygroundArtifact.id == artifact_id) == 0
    assert await _count(PlaygroundArtifactVersion, PlaygroundArtifactVersion.artifact_id == artifact_id) == 0


async def test_should_erase_artifacts_of_the_subject_only():
    subject_id = await _create_user(f"artifact-erase-{uuid4().hex[:8]}")
    other_id = await _create_user(f"artifact-keep-{uuid4().hex[:8]}")
    subject_artifact, _ = await _revise(subject_id)
    await _revise(subject_id, content="# v2")
    other_artifact, _ = await _revise(other_id)

    async with session_scope() as session:
        erased = await erase_artifacts(session, EraseContext(request_id=uuid4(), subject_user_id=subject_id))

    assert erased == 1
    assert await _count(PlaygroundArtifactVersion, PlaygroundArtifactVersion.artifact_id == subject_artifact) == 0
    assert await _count(PlaygroundArtifact, col(PlaygroundArtifact.id).in_([subject_artifact])) == 0
    assert await _count(PlaygroundArtifact, PlaygroundArtifact.id == other_artifact) == 1
    assert await _count(PlaygroundArtifactVersion, PlaygroundArtifactVersion.artifact_id == other_artifact) == 1


async def test_should_see_a_version_committed_inside_the_gap_between_read_and_claim():
    """A writer that re-reads must act on what the other writer committed, not its snapshot."""
    from langflow.services.database.models.artifact.crud import find_artifact_by_key

    user_id = await _create_user(f"artifact-gap-{uuid4().hex[:8]}")
    await _revise(user_id)

    async with session_scope() as session:
        stale = await find_artifact_by_key(session, user_id, "report")
        assert stale.latest_version == 1
        # Another writer commits version 2 inside the gap.
        await _revise(user_id, content="# winner")
        revision = await create_artifact_revision(
            session,
            actor_id=user_id,
            key="report",
            title="Report",
            kind="markdown",
            content="# mine",
        )

    assert revision.version.version == 3
    assert await _count(PlaygroundArtifactVersion) == 3
