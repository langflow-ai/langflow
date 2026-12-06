"""Writes a rendered document the playground shows beside the chat, as a node or as agent tools."""

from __future__ import annotations

import hashlib
import re
from typing import TYPE_CHECKING, Any
from uuid import UUID

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from lfx.components.files_and_knowledge._chat_artifact_formatting import (
    READ_MAX_LINES,
    format_artifact_read,
)
from lfx.custom.custom_component.component import Component
from lfx.inputs.inputs import DropdownInput, MessageTextInput, MultilineInput, StrInput
from lfx.io import Output
from lfx.schema.content_types import ARTIFACT_KINDS, ArtifactContent, ContentBlock
from lfx.schema.message import Message
from lfx.schema.tool_blocks import TOOL_BLOCKS_KEY
from lfx.services.deps import session_scope

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sqlmodel.ext.asyncio.session import AsyncSession

    from lfx.field_typing import Tool

_SLUG_SEPARATORS = re.compile(r"[^a-z0-9]+")
_FALLBACK_KEY = "artifact"
_DIGEST_LENGTH = 12
# Title of the group the plain-node block sits in. On this path it must be a group:
# the v1 projection (``lfx.schema.legacy_render``) keeps top-level leaves only when a
# ``tool_use`` leaf is there to reconstruct "Agent Steps" around, and a node message
# has none, which is how the card went missing before.
_GROUP_TITLE = "Artifact"

_LIB_EXAMPLES = (
    'Only two libraries can be loaded, by name: <script src="artifact-lib:chartjs"></script> for a Chart.js '
    'chart, <script src="artifact-lib:mermaid"></script> for a Mermaid diagram. Inline <script> is fine; any '
    "other src is refused."
)
_RESOURCE_RULES = (
    "Remote stylesheets, webfonts, remote images, fetch and XHR never load, and fail silently: use system font "
    "stacks and inline data: URIs for images. The artifact's own inline <style> is unrestricted."
)
_CREATE_DESCRIPTION = (
    "Create a document the user sees rendered beside the chat, or add a new version of one you created earlier. "
    f"Kinds: {', '.join(ARTIFACT_KINDS)}. Put the complete document in 'content' and do not repeat it in your "
    f"reply. Interactive pages and charts are kind 'html'. {_LIB_EXAMPLES} {_RESOURCE_RULES}"
)
_UPDATE_DESCRIPTION = (
    "Replace one exact passage of an artifact and save the result as its next version. 'old_text' must appear "
    "exactly once, so include enough surrounding text to make it unique. Prefer this over re-creating a whole "
    f"document to change a few lines. {_RESOURCE_RULES}"
)
_READ_DESCRIPTION = (
    "Read back the current version of an artifact, with line numbers. A small one comes back whole; a large one "
    f"comes back as an outline, which you then read a range of with start_line and line_count (at most "
    f"{READ_MAX_LINES} lines per call). This is the only way to see an artifact's content."
)


class _CreateArtifactArgs(BaseModel):
    title: str = Field(..., description="Short title shown on the artifact card.")
    kind: str = Field(..., description=f"One of {', '.join(ARTIFACT_KINDS)}.")
    content: str = Field(..., description="The complete document, not a summary of it.")
    language: str | None = Field(
        default=None, description="Language of the code, for kind 'code' only (e.g. 'python')."
    )
    id: str | None = Field(
        default=None, description="Id of an artifact to add a new version to. Omit to start a new one."
    )


class _UpdateArtifactArgs(BaseModel):
    id: str = Field(..., description="Id of the artifact to change, as reported by create_artifact.")
    old_text: str = Field(..., description="Exact text to replace. Must occur exactly once in the artifact.")
    new_text: str = Field(..., description="Text to put in its place.")


class _ReadArtifactArgs(BaseModel):
    id: str = Field(..., description="Id of the artifact to read.")
    start_line: int | None = Field(default=None, ge=1, description="1-based first line to return.")
    line_count: int | None = Field(
        default=None, ge=1, description=f"How many lines to return, at most {READ_MAX_LINES}."
    )


class ChatArtifactComponent(Component):
    """One component, two modes: a node that emits an artifact, and three tools for an agent.

    Both modes write through ``create_artifact_revision``, so the size cap, the
    kind vocabulary, the script policy and the version claim hold wherever the
    write came from. The message carries only a reference; content is fetched from
    ``/api/v1/artifacts`` by the panel and never rides in chat history or model
    context.
    """

    display_name = "Chat Artifact"
    description = "Show a rendered HTML, Markdown, SVG, Mermaid or code document beside the chat."
    documentation: str = "https://docs.langflow.org/concepts-playground"
    icon = "layout-template"
    name = "ChatArtifact"
    add_tool_output = True

    inputs = [
        MessageTextInput(
            name="title",
            display_name="Title",
            info="Shown on the card. Also derives the artifact's id, so re-running with the same title "
            "adds the next version instead of a second artifact.",
        ),
        DropdownInput(
            name="kind",
            display_name="Kind",
            options=list(ARTIFACT_KINDS),
            value=ARTIFACT_KINDS[0],
            info="How the panel renders the content.",
        ),
        MultilineInput(
            name="content",
            display_name="Content",
            info="The complete document to render.",
        ),
        MessageTextInput(
            name="language",
            display_name="Language",
            advanced=True,
            info="Only for kind 'code', e.g. 'python'. Fixed for the life of an artifact.",
        ),
        # Synthetic hidden input: its only job is to make the node's "Tool Mode"
        # toggle appear (see FileSystemToolComponent for the same pattern and the
        # frontend/backend rules behind it). ``_get_tools`` ignores it — each tool
        # has its own schema.
        StrInput(name="tool_mode_trigger", display_name="", show=False, tool_mode=True, required=False),
    ]

    outputs = [
        Output(display_name="Message", name="message", method="build_artifact_message"),
    ]

    async def build_artifact_message(self) -> Message:
        """Plain-node path: write a version and hand Chat Output a card-ready message.

        A refusal raises, so the node goes red with the reason instead of quietly
        passing a message with no artifact in it.
        """
        block = await self._write_artifact(
            key=_slug(self.title),
            title=self.title,
            kind=self.kind,
            content=self.content,
            language=self.language or None,
        )
        message = Message(
            text=f"{block.title} (v{block.version})",
            content_blocks=[ContentBlock(title=_GROUP_TITLE, contents=[block])],
        )
        self.status = message
        return message

    async def _get_tools(self) -> list[Tool]:
        """Tool Mode entrypoint, called by ``Component.to_toolkit``.

        Three schemas, so three tools built here rather than through
        ``ComponentToolkit``, which gives every output of a component the same
        tool-mode argument schema.
        """
        return [
            StructuredTool.from_function(
                name="create_artifact",
                description=_CREATE_DESCRIPTION,
                coroutine=self._run_create,
                args_schema=_CreateArtifactArgs,
                response_format="content_and_artifact",
                tags=["create_artifact"],
            ),
            StructuredTool.from_function(
                name="update_artifact",
                description=_UPDATE_DESCRIPTION,
                coroutine=self._run_update,
                args_schema=_UpdateArtifactArgs,
                response_format="content_and_artifact",
                tags=["update_artifact"],
            ),
            StructuredTool.from_function(
                name="read_artifact",
                description=_READ_DESCRIPTION,
                coroutine=self._run_read,
                args_schema=_ReadArtifactArgs,
                response_format="content_and_artifact",
                tags=["read_artifact"],
            ),
        ]

    async def _run_create(
        self,
        title: str,
        kind: str,
        content: str,
        language: str | None = None,
        id: str | None = None,  # noqa: A002 - the model-facing argument name is part of the tool contract
    ) -> tuple[str, dict[str, Any] | None]:
        async def write() -> tuple[str, dict[str, Any] | None]:
            block = await self._write_artifact(
                key=id or _slug(title),
                title=title,
                kind=kind,
                content=content,
                language=language,
            )
            return _tool_result(f"Saved '{block.artifact_key}' v{block.version}", block)

        return await self._refusable(write)

    async def _run_update(self, id: str, old_text: str, new_text: str) -> tuple[str, dict[str, Any] | None]:  # noqa: A002
        async def write() -> tuple[str, dict[str, Any] | None]:
            block = await self._replace_in_artifact(key=id, old_text=old_text, new_text=new_text)
            return _tool_result(f"Updated '{block.artifact_key}' to v{block.version}", block)

        return await self._refusable(write)

    async def _run_read(
        self,
        id: str,  # noqa: A002
        start_line: int | None = None,
        line_count: int | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        async def read() -> tuple[str, dict[str, Any] | None]:
            return await self._read_artifact(key=id, start_line=start_line, line_count=line_count), None

        return await self._refusable(read)

    @staticmethod
    async def _refusable(
        action: Callable[[], Awaitable[tuple[str, dict[str, Any] | None]]],
    ) -> tuple[str, dict[str, Any] | None]:
        """Turn a refusal into the tool's answer so the model can correct its own call.

        Only this feature's refusals are converted. Anything else propagates and
        becomes a tool error, because a failure the model cannot act on must not
        be dressed up as a result.
        """
        from langflow.services.playground_artifacts.exceptions import PlaygroundArtifactError

        try:
            return await action()
        except PlaygroundArtifactError as exc:
            return str(exc), None

    async def _write_artifact(
        self,
        *,
        key: str,
        title: str,
        kind: str,
        content: str,
        language: str | None,
        expected_version: int | None = None,
    ) -> ArtifactContent:
        from langflow.services.playground_artifacts.service import create_artifact_revision

        actor_id = self._actor_id()
        async with session_scope() as session:
            revision = await create_artifact_revision(
                session,
                actor_id=actor_id,
                key=key,
                title=title,
                kind=kind,
                content=content,
                language=language,
                session_id=self._run_session_id(),
                flow_id=await self._stored_flow_id(session),
                expected_version=expected_version,
            )
            return _artifact_block(revision)

    async def _replace_in_artifact(self, *, key: str, old_text: str, new_text: str) -> ArtifactContent:
        """Replace the single occurrence of ``old_text`` in the current version.

        The read and the write share one session and the write carries
        ``expected_version``, so a revision committed between them loses the
        conditional claim and is refused with a conflict rather than silently
        dropping the other writer's change.
        """
        from langflow.services.playground_artifacts.exceptions import ArtifactEmptyInputError, ArtifactValidationError
        from langflow.services.playground_artifacts.service import create_artifact_revision

        if not old_text:
            msg = "Text to replace is empty."
            raise ArtifactEmptyInputError(msg)

        actor_id = self._actor_id()
        async with session_scope() as session:
            artifact, version = await self._load_current(session, actor_id, key)
            occurrences = version.content.count(old_text)
            if occurrences == 0:
                msg = f"Text to replace wasn't found in '{artifact.key}' v{version.version}."
                raise ArtifactValidationError(msg)
            if occurrences > 1:
                msg = (
                    f"Text to replace appears {occurrences} times in '{artifact.key}' v{version.version}. "
                    "Include more surrounding text."
                )
                raise ArtifactValidationError(msg)

            revision = await create_artifact_revision(
                session,
                actor_id=actor_id,
                key=artifact.key,
                title=artifact.title,
                kind=artifact.kind,
                content=version.content.replace(old_text, new_text, 1),
                session_id=self._run_session_id(),
                expected_version=version.version,
            )
            return _artifact_block(revision)

    async def _read_artifact(self, *, key: str, start_line: int | None, line_count: int | None) -> str:
        from langflow.services.playground_artifacts.exceptions import ArtifactValidationError

        async with session_scope() as session:
            artifact, version = await self._load_current(session, self._actor_id(), key)
            total_lines = len(version.content.splitlines())
            if start_line is not None and start_line > total_lines:
                msg = (
                    f"'{artifact.key}' v{version.version} has {total_lines} lines; "
                    f"start_line {start_line} is past the end."
                )
                raise ArtifactValidationError(msg)
            header = f"'{artifact.key}' v{version.version} ({artifact.kind}, {total_lines} lines)"
            return format_artifact_read(
                header,
                version.content,
                artifact.kind,
                start_line=start_line,
                line_count=line_count,
            )

    @staticmethod
    async def _load_current(session: AsyncSession, actor_id: UUID, key: str):
        """The artifact addressed by ``key`` and its current version row.

        The key is normalized the same way the write path normalizes it, so an id
        the model title-cases still finds the artifact it just created.
        """
        from langflow.services.database.models.artifact.crud import find_artifact_by_key, find_artifact_version
        from langflow.services.playground_artifacts.exceptions import ArtifactNotFoundError
        from langflow.services.playground_artifacts.validation import validate_artifact_key

        lookup = validate_artifact_key(key)
        artifact = await find_artifact_by_key(session, actor_id, lookup)
        version = (
            None if artifact is None else await find_artifact_version(session, artifact.id, artifact.latest_version)
        )
        if artifact is None or version is None:
            msg = f"No artifact '{lookup}' in this session."
            raise ArtifactNotFoundError(msg)
        return artifact, version

    def _actor_id(self) -> UUID:
        """The account that will own the artifact, or a refusal.

        A run with no user (public playground, scheduled run) has no account to
        own an artifact; the service refuses the shared anonymous actor for the
        same reason, and this covers the case where there is no id at all.
        """
        from langflow.services.playground_artifacts.exceptions import (
            ANONYMOUS_ACTOR_MESSAGE,
            ArtifactAnonymousActorError,
        )

        raw = getattr(self, "user_id", None)
        if raw is None or str(raw) in {"", "None"}:
            raise ArtifactAnonymousActorError(ANONYMOUS_ACTOR_MESSAGE)
        return raw if isinstance(raw, UUID) else UUID(str(raw))

    def _run_session_id(self) -> str | None:
        graph = getattr(self, "graph", None)
        session_id = getattr(graph, "session_id", None)
        return str(session_id) if session_id else None

    async def _stored_flow_id(self, session: AsyncSession) -> UUID | None:
        """The run's flow id, but only when that flow really has a row.

        ``flow_id`` is a foreign key, and a virtual or public run can carry an id
        with no ``flow`` row behind it; passing it through would fail the insert on
        any backend that enforces the constraint. A flow deleted between this read
        and the insert still fails the insert, loudly, which is the right outcome
        for an artifact that claims a flow that no longer exists.
        """
        from langflow.services.database.models.flow.model import Flow

        graph = getattr(self, "graph", None)
        raw = getattr(graph, "flow_id", None)
        if raw is None or str(raw) in {"", "None"}:
            return None
        try:
            flow_id = raw if isinstance(raw, UUID) else UUID(str(raw))
        except ValueError:
            return None
        return flow_id if await session.get(Flow, flow_id) is not None else None


def _artifact_block(revision) -> ArtifactContent:
    artifact, version = revision
    return ArtifactContent(
        artifact_id=str(artifact.id),
        artifact_key=artifact.key,
        version=version.version,
        kind=artifact.kind,
        language=artifact.language,
        title=artifact.title,
        size_bytes=version.size_bytes,
    )


def _tool_result(text: str, block: ArtifactContent) -> tuple[str, dict[str, Any]]:
    """Text for the model, block for the chat message. The content goes in neither."""
    return text, {TOOL_BLOCKS_KEY: [block.model_dump()]}


def _slug(title: str | None) -> str:
    """Derive an artifact id from a title, so re-running a node revises one artifact.

    The key alphabet is ASCII (``validate_artifact_key``), so the slug alone cannot
    identify a title written in another script: every character of 売上レポート is
    dropped, and two Japanese titles that differ would address one artifact and
    overwrite each other as versions of it. Whenever the slug is not a faithful
    rendering of the title -- any non-ASCII character, or nothing left at all -- the
    key is bound to the whole title with a digest of it, so distinct titles get
    distinct keys while the same title keeps the same key. The ASCII part is kept in
    front for readability.

    Only a title that is empty or blank falls back to the shared id; such a write is
    refused by ``validate_artifact_title`` before the key is used.
    """
    from langflow.services.database.models.artifact.model import ARTIFACT_KEY_MAX_LENGTH

    normalized = (title or "").strip().lower()
    slug = _SLUG_SEPARATORS.sub("-", normalized).strip("-")[:ARTIFACT_KEY_MAX_LENGTH].strip("-")
    if not normalized:
        return _FALLBACK_KEY
    if slug and normalized.isascii():
        return slug
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:_DIGEST_LENGTH]
    head = slug[: ARTIFACT_KEY_MAX_LENGTH - _DIGEST_LENGTH - 1].strip("-")
    return f"{head}-{digest}".strip("-")
