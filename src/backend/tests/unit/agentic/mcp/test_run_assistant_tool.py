"""The Langflow Assistant must be callable from external MCP clients.

User report (Discord, 2026-06-11): "i can't call the assistant by mcp."
Verified live (2026-06-12): the ``langflow-agentic`` MCP server exposes 18
tools (templates, components, flow inspection) but none invokes the
assistant; the assistant is HTTP-only.

These tests pin the new ``run_assistant`` MCP tool and its runner:
- the tool is registered on the FastMCP server;
- the runner creates a flow when none is given, persists canvas changes
  the assistant produced (headless clients have no frontend to apply
  ``flow_update`` events), and enforces flow ownership.

The runner must consume the SAME streaming pipeline the UI uses
(``execute_flow_with_validation_streaming``) — the non-streaming path
skips intent classification and the agent just chats instead of building
(observed live, 2026-06-12, via a real MCP stdio call with gpt-oss:20b).

Mock boundaries: the streaming generator (full LLM round-trip) and the
DB session, mirroring ``test_template_create.py``.
"""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from lfx.base.mcp.security import AGENTIC_USER_ID_ENV_VAR
from lfx.services.catalog_policy import CatalogPolicySnapshot

RUNNER_MODULE = "langflow.agentic.utils.assistant_runner"

NEW_FLOW_DATA = {"nodes": [{"id": "ChatInput-abc"}], "edges": []}


@pytest.fixture(autouse=True)
def _trusted_assistant_authoring(monkeypatch):
    """Exercise assistant operations in a deployment that permits this test author's code."""
    from langflow.services.deps import get_settings_service

    monkeypatch.setattr(get_settings_service().settings, "custom_component_admin_only", False)


EVENTS_WITH_FLOW = [
    {"event": "progress", "step": "generating_flow"},
    {"event": "flow_update", "action": "set_flow", "flow": {"name": "Simple Chat Flow", "data": NEW_FLOW_DATA}},
    {"event": "complete", "data": {"result": "Built a simple chat flow.", "success": True}},
]

EVENTS_TEXT_ONLY = [
    {"event": "progress", "step": "generating"},
    {"event": "complete", "data": {"result": "Langflow is a visual flow builder."}},
]

INCREMENTAL_NODE_A = {"id": "ChatInput-abc", "data": {"id": "ChatInput-abc", "type": "ChatInput"}}
INCREMENTAL_NODE_B = {"id": "ChatOutput-def", "data": {"id": "ChatOutput-def", "type": "ChatOutput"}}
INCREMENTAL_EDGE = {"id": "edge-1", "source": "ChatInput-abc", "target": "ChatOutput-def"}

EVENTS_INCREMENTAL = [
    {"event": "flow_update", "action": "add_component", "node": INCREMENTAL_NODE_A},
    {"event": "flow_update", "action": "add_component", "node": INCREMENTAL_NODE_B},
    {"event": "flow_update", "action": "connect", "edge": INCREMENTAL_EDGE},
    {"event": "complete", "data": {"result": "Added two components and connected them."}},
]


def _stream_of(events: list[dict]):
    def factory(*_args, **_kwargs):
        async def gen():
            for event in events:
                yield f"data: {json.dumps(event)}\n\n"

        return gen()

    return factory


def _context_stub() -> SimpleNamespace:
    return SimpleNamespace(
        provider="Ollama",
        model_name="gpt-oss:20b",
        api_key_name="OLLAMA_BASE_URL",
        session_id="mcp-session",
        global_vars={"PROVIDER": "Ollama"},
        max_retries=2,
    )


def _session_mock() -> AsyncMock:
    session = AsyncMock()
    # SQLAlchemy's add() API is synchronous even on AsyncSession.
    session.add = MagicMock()
    return session


class TestRunAssistantToolRegistration:
    @pytest.mark.asyncio
    async def test_should_expose_run_assistant_tool_on_the_agentic_mcp_server(self):
        from langflow.agentic.mcp.server import mcp

        tools = await mcp.list_tools()
        tool_names = [tool.name for tool in tools]

        assert "run_assistant" in tool_names, f"The assistant must be callable via MCP; available tools: {tool_names}"


class TestRunAssistantAndPersist:
    @pytest.mark.parametrize(
        "acting_user", [SimpleNamespace(is_superuser=False), None], ids=["non-admin", "missing-user"]
    )
    async def test_should_reject_non_admin_before_creating_flow_when_admin_only(self, acting_user):
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        session = _session_mock()
        session.get = AsyncMock(return_value=acting_user)
        with (
            patch(
                "lfx.services.deps.get_settings_service",
                return_value=SimpleNamespace(settings=SimpleNamespace(custom_component_admin_only=True)),
            ),
            patch(f"{RUNNER_MODULE}._ensure_flow", new_callable=AsyncMock) as ensure_flow,
            pytest.raises(HTTPException) as exc,
        ):
            await run_assistant_and_persist(session=session, user_id=uuid4(), instruction="Build a component")

        assert exc.value.status_code == 403
        ensure_flow.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_should_allow_admin_to_create_flow_when_admin_only(self):
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        user_id = uuid4()
        created_flow = SimpleNamespace(id=uuid4(), name="Assistant Flow", data=None, user_id=user_id)
        session = _session_mock()
        session.get = AsyncMock(side_effect=[SimpleNamespace(is_superuser=True), created_flow])
        with (
            patch(
                "lfx.services.deps.get_settings_service",
                return_value=SimpleNamespace(settings=SimpleNamespace(custom_component_admin_only=True)),
            ),
            patch(f"{RUNNER_MODULE}._new_flow", new_callable=AsyncMock, return_value=created_flow) as new_flow,
            patch(f"{RUNNER_MODULE}._save_flow_to_fs", new_callable=AsyncMock),
            patch(
                f"{RUNNER_MODULE}.get_or_create_default_folder",
                new_callable=AsyncMock,
                return_value=SimpleNamespace(id=uuid4()),
            ),
            patch(f"{RUNNER_MODULE}.get_storage_service", MagicMock()),
            patch(
                f"{RUNNER_MODULE}._resolve_assistant_context",
                new_callable=AsyncMock,
                return_value=_context_stub(),
            ),
            patch(
                f"{RUNNER_MODULE}.execute_flow_with_validation_streaming",
                side_effect=_stream_of(EVENTS_WITH_FLOW),
            ),
        ):
            result = await run_assistant_and_persist(session=session, user_id=user_id, instruction="Build a component")

        new_flow.assert_awaited_once()
        assert result["flow_id"] == str(created_flow.id)
        assert result["flow_changed"] is True

    @pytest.mark.asyncio
    async def test_should_create_a_new_flow_when_no_flow_id_is_given(self):
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        user_id = uuid4()
        created_flow = SimpleNamespace(
            id=uuid4(), name="Assistant Flow", data=None, version_token=None, user_id=user_id
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=created_flow)
        with (
            patch(f"{RUNNER_MODULE}._new_flow", new_callable=AsyncMock, return_value=created_flow) as new_flow,
            patch(f"{RUNNER_MODULE}._save_flow_to_fs", new_callable=AsyncMock),
            patch(
                f"{RUNNER_MODULE}.get_or_create_default_folder",
                new_callable=AsyncMock,
                return_value=SimpleNamespace(id=uuid4()),
            ),
            patch(f"{RUNNER_MODULE}.get_storage_service", MagicMock()),
            patch(
                f"{RUNNER_MODULE}._resolve_assistant_context",
                new_callable=AsyncMock,
                return_value=_context_stub(),
            ),
            patch(
                f"{RUNNER_MODULE}.execute_flow_with_validation_streaming",
                side_effect=_stream_of(EVENTS_WITH_FLOW),
            ),
        ):
            result = await run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction="Build a chat flow",
            )

        new_flow.assert_awaited_once()
        assert result["flow_id"] == str(created_flow.id)
        assert result["flow_changed"] is True
        assert created_flow.data == NEW_FLOW_DATA

    @pytest.mark.asyncio
    async def test_should_discard_the_provisional_flow_when_nothing_was_built(self):
        """A general-chat question must not leave an empty "Untitled" flow behind."""
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        user_id = uuid4()
        created_flow = SimpleNamespace(
            id=uuid4(), name="Assistant Flow", data=None, version_token=None, user_id=user_id
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=created_flow)
        with (
            patch(f"{RUNNER_MODULE}._new_flow", new_callable=AsyncMock, return_value=created_flow),
            patch(f"{RUNNER_MODULE}._save_flow_to_fs", new_callable=AsyncMock) as save_flow,
            patch(
                f"{RUNNER_MODULE}.get_or_create_default_folder",
                new_callable=AsyncMock,
                return_value=SimpleNamespace(id=uuid4()),
            ),
            patch(f"{RUNNER_MODULE}.get_storage_service", MagicMock()),
            patch(
                f"{RUNNER_MODULE}._resolve_assistant_context",
                new_callable=AsyncMock,
                return_value=_context_stub(),
            ),
            patch(
                f"{RUNNER_MODULE}.execute_flow_with_validation_streaming",
                side_effect=_stream_of(EVENTS_TEXT_ONLY),
            ),
        ):
            result = await run_assistant_and_persist(session=session, user_id=user_id, instruction="List my agents")

        session.delete.assert_awaited_once_with(created_flow)
        save_flow.assert_not_awaited()
        assert result["flow_id"] is None
        assert result["link"] is None
        assert result["flow_changed"] is False
        assert result["result"] == "Langflow is a visual flow builder."

    @pytest.mark.asyncio
    async def test_should_discard_the_provisional_flow_when_the_run_fails(self):
        """No model provider configured: the error surfaces, the empty flow does not linger."""
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        user_id = uuid4()
        created_flow = SimpleNamespace(
            id=uuid4(), name="Assistant Flow", data=None, version_token=None, user_id=user_id
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=created_flow)
        with (
            patch(f"{RUNNER_MODULE}._new_flow", new_callable=AsyncMock, return_value=created_flow),
            patch(
                f"{RUNNER_MODULE}.get_or_create_default_folder",
                new_callable=AsyncMock,
                return_value=SimpleNamespace(id=uuid4()),
            ),
            patch(f"{RUNNER_MODULE}.get_storage_service", MagicMock()),
            patch(
                f"{RUNNER_MODULE}._resolve_assistant_context",
                new_callable=AsyncMock,
                side_effect=HTTPException(status_code=400, detail="No model provider is configured."),
            ),
            pytest.raises(HTTPException) as exc,
        ):
            await run_assistant_and_persist(session=session, user_id=user_id, instruction="Build an agent")

        assert exc.value.status_code == 400
        session.delete.assert_awaited_once_with(created_flow)

    @pytest.mark.asyncio
    async def test_should_persist_canvas_changes_on_an_existing_flow(self):
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        user_id = uuid4()
        previous_updated_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
        flow = SimpleNamespace(
            id=uuid4(),
            name="My Flow",
            data={"nodes": [], "edges": []},
            version_token=None,
            user_id=user_id,
            updated_at=previous_updated_at,
        )
        session = _session_mock()
        session.add = MagicMock()
        session.get = AsyncMock(return_value=flow)
        with (
            patch(
                f"{RUNNER_MODULE}._resolve_assistant_context",
                new_callable=AsyncMock,
                return_value=_context_stub(),
            ),
            patch(
                f"{RUNNER_MODULE}.execute_flow_with_validation_streaming",
                side_effect=_stream_of(EVENTS_WITH_FLOW),
            ),
            patch(f"{RUNNER_MODULE}._save_flow_to_fs", new_callable=AsyncMock),
            patch(f"{RUNNER_MODULE}.get_storage_service", MagicMock()),
        ):
            result = await run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction="Add a chat output",
                flow_id=str(flow.id),
            )

        assert flow.data == NEW_FLOW_DATA
        assert flow.updated_at > previous_updated_at
        assert flow.updated_at.tzinfo is timezone.utc
        session.commit.assert_awaited()
        assert result["flow_changed"] is True
        assert result["result"] == "Built a simple chat flow."

    async def test_should_reject_locked_flow_before_running_assistant(self):
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist
        from langflow.services.database.models.flow.guards import LockedFlowError

        user_id = uuid4()
        flow = SimpleNamespace(
            id=uuid4(),
            name="Locked Flow",
            data={"nodes": [], "edges": []},
            version_token=None,
            user_id=user_id,
            locked=True,
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)

        with (
            patch(f"{RUNNER_MODULE}._resolve_assistant_context", new_callable=AsyncMock) as resolve_context,
            patch(f"{RUNNER_MODULE}.execute_flow_with_validation_streaming") as execute_stream,
            pytest.raises(LockedFlowError, match="Flow is locked"),
        ):
            await run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction="Modify this flow",
                flow_id=str(flow.id),
            )

        resolve_context.assert_not_awaited()
        execute_stream.assert_not_called()

    async def test_should_reject_flow_locked_during_assistant_execution(self):
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist
        from langflow.services.database.models.flow.guards import LockedFlowError

        user_id = uuid4()
        flow = SimpleNamespace(
            id=uuid4(),
            name="Unlocked Flow",
            data={"nodes": [], "edges": []},
            version_token=None,
            user_id=user_id,
            locked=False,
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)

        async def acquire_lock(*_args, **_kwargs):
            flow.locked = True

        session.refresh = AsyncMock(side_effect=acquire_lock)

        with (
            patch(
                f"{RUNNER_MODULE}._resolve_assistant_context",
                new_callable=AsyncMock,
                return_value=_context_stub(),
            ),
            patch(
                f"{RUNNER_MODULE}.execute_flow_with_validation_streaming",
                side_effect=_stream_of(EVENTS_WITH_FLOW),
            ),
            patch(f"{RUNNER_MODULE}._save_flow_to_fs", new_callable=AsyncMock) as save_flow,
            pytest.raises(LockedFlowError, match="Flow is locked"),
        ):
            await run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction="Modify this flow",
                flow_id=str(flow.id),
            )

        session.refresh.assert_awaited_once_with(flow, with_for_update=True)
        # Exactly one commit: the pre-run transaction release (#14445). The
        # locked write itself must not be committed.
        assert session.commit.await_count == 1
        session.add.assert_not_called()
        save_flow.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_should_not_touch_the_flow_when_assistant_only_answers_text(self):
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        user_id = uuid4()
        original_data = {"nodes": [], "edges": []}
        flow = SimpleNamespace(id=uuid4(), name="My Flow", data=original_data, version_token=None, user_id=user_id)
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)
        with (
            patch(
                f"{RUNNER_MODULE}._resolve_assistant_context",
                new_callable=AsyncMock,
                return_value=_context_stub(),
            ),
            patch(
                f"{RUNNER_MODULE}.execute_flow_with_validation_streaming",
                side_effect=_stream_of(EVENTS_TEXT_ONLY),
            ),
        ):
            result = await run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction="What is Langflow?",
                flow_id=str(flow.id),
            )

        assert flow.data is original_data
        assert result["flow_changed"] is False
        assert result["result"] == "Langflow is a visual flow builder."

    @pytest.mark.asyncio
    async def test_should_persist_canvas_when_agent_emits_incremental_events(self):
        """Observed live (2026-06-12, LM Studio): incremental-only build was discarded."""
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        user_id = uuid4()
        flow = SimpleNamespace(
            id=uuid4(), name="My Flow", data={"nodes": [], "edges": []}, version_token=None, user_id=user_id
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)
        with (
            patch(
                f"{RUNNER_MODULE}._resolve_assistant_context",
                new_callable=AsyncMock,
                return_value=_context_stub(),
            ),
            patch(
                f"{RUNNER_MODULE}.execute_flow_with_validation_streaming",
                side_effect=_stream_of(EVENTS_INCREMENTAL),
            ),
            patch(f"{RUNNER_MODULE}._save_flow_to_fs", new_callable=AsyncMock),
            patch(f"{RUNNER_MODULE}.get_storage_service", MagicMock()),
        ):
            result = await run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction="Build a chat flow",
                flow_id=str(flow.id),
            )

        assert result["flow_changed"] is True
        assert [n["id"] for n in flow.data["nodes"]] == ["ChatInput-abc", "ChatOutput-def"]
        assert [e["id"] for e in flow.data["edges"]] == ["edge-1"]

    @pytest.mark.asyncio
    async def test_should_compose_incremental_events_on_top_of_existing_flow_data(self):
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        user_id = uuid4()
        existing_node = {"id": "Prompt-xyz", "data": {"id": "Prompt-xyz", "type": "Prompt Template"}}
        flow = SimpleNamespace(
            id=uuid4(),
            name="My Flow",
            data={"nodes": [existing_node], "edges": []},
            version_token=None,
            user_id=user_id,
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)
        with (
            patch(
                f"{RUNNER_MODULE}._resolve_assistant_context",
                new_callable=AsyncMock,
                return_value=_context_stub(),
            ),
            patch(
                f"{RUNNER_MODULE}.execute_flow_with_validation_streaming",
                side_effect=_stream_of(EVENTS_INCREMENTAL[:1] + EVENTS_INCREMENTAL[-1:]),
            ),
            patch(f"{RUNNER_MODULE}._save_flow_to_fs", new_callable=AsyncMock),
            patch(f"{RUNNER_MODULE}.get_storage_service", MagicMock()),
        ):
            result = await run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction="Add a chat input",
                flow_id=str(flow.id),
            )

        assert result["flow_changed"] is True
        assert [n["id"] for n in flow.data["nodes"]] == ["Prompt-xyz", "ChatInput-abc"]

    @pytest.mark.asyncio
    async def test_should_reject_a_flow_owned_by_another_user(self):
        from fastapi import HTTPException
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        flow = SimpleNamespace(id=uuid4(), name="Not yours", data=None, version_token=None, user_id=uuid4())
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)

        with pytest.raises(HTTPException) as exc_info:
            await run_assistant_and_persist(
                session=session,
                user_id=uuid4(),
                instruction="Edit this flow",
                flow_id=str(flow.id),
            )

        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_should_drive_the_stream_with_apply_edits_immediately(self):
        # Wiring guard (Bug #13641): the runner must tell the streaming service it
        # is headless so the propose tools apply edits live and narrate them as
        # done instead of "(pending user approval)".
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        user_id = uuid4()
        flow = SimpleNamespace(
            id=uuid4(), name="My Flow", data={"nodes": [], "edges": []}, version_token=None, user_id=user_id
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)

        captured_kwargs: dict = {}

        def _capturing_stream(*_args, **kwargs):
            captured_kwargs.update(kwargs)
            return _stream_of(EVENTS_TEXT_ONLY)()

        with (
            patch(f"{RUNNER_MODULE}._resolve_assistant_context", new_callable=AsyncMock, return_value=_context_stub()),
            patch(f"{RUNNER_MODULE}.execute_flow_with_validation_streaming", side_effect=_capturing_stream),
            patch(f"{RUNNER_MODULE}._save_flow_to_fs", new_callable=AsyncMock),
            patch(f"{RUNNER_MODULE}.get_storage_service", MagicMock()),
        ):
            await run_assistant_and_persist(
                session=session, user_id=user_id, instruction="Set the prompt to 'X'.", flow_id=str(flow.id)
            )

        assert captured_kwargs.get("apply_edits_immediately") is True, (
            f"headless runner must request immediate edit apply; got {captured_kwargs!r}"
        )

    @pytest.mark.asyncio
    async def test_should_reject_catalog_blocked_canvas_changes_before_persisting(self):
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        user_id = uuid4()
        original_data = {"nodes": [], "edges": []}
        flow = SimpleNamespace(id=uuid4(), name="My Flow", data=original_data, version_token=None, user_id=user_id)
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)
        blocked_data = {
            "nodes": [{"id": "Blocked-1", "data": {"id": "Blocked-1", "type": "BlockedComponent"}}],
            "edges": [],
        }
        blocked_events = [
            {"event": "flow_update", "action": "set_flow", "flow": {"name": "Blocked", "data": blocked_data}},
            {"event": "complete", "data": {"result": "Built it."}},
        ]
        service = SimpleNamespace(snapshot=CatalogPolicySnapshot(blocked_component_keys={"BlockedComponent"}))

        with (
            patch(f"{RUNNER_MODULE}._resolve_assistant_context", new_callable=AsyncMock, return_value=_context_stub()),
            patch(
                f"{RUNNER_MODULE}.execute_flow_with_validation_streaming",
                side_effect=_stream_of(blocked_events),
            ),
            patch(f"{RUNNER_MODULE}.get_catalog_policy_service", return_value=service),
            patch(f"{RUNNER_MODULE}._save_flow_to_fs", new_callable=AsyncMock) as save_flow,
            pytest.raises(HTTPException) as exc_info,
        ):
            await run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction="Add the blocked component",
                flow_id=str(flow.id),
            )

        assert exc_info.value.status_code == 400
        assert "BlockedComponent" in exc_info.value.detail
        assert flow.data is original_data
        session.add.assert_not_called()
        # Exactly one commit: the pre-run transaction release (#14445). The
        # blocked write itself must not be committed.
        assert session.commit.await_count == 1
        save_flow.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_should_delete_provisional_flow_when_catalog_rejects_new_canvas(self):
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        user_id = uuid4()
        created_flow = SimpleNamespace(
            id=uuid4(), name="Assistant Flow", data=None, version_token=None, user_id=user_id
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=created_flow)
        blocked_data = {
            "nodes": [{"id": "Blocked-1", "data": {"id": "Blocked-1", "type": "BlockedComponent"}}],
            "edges": [],
        }
        blocked_events = [
            {"event": "flow_update", "action": "set_flow", "flow": {"name": "Blocked", "data": blocked_data}},
            {"event": "complete", "data": {"result": "Built it."}},
        ]
        policy_service = SimpleNamespace(snapshot=CatalogPolicySnapshot(blocked_component_keys={"BlockedComponent"}))

        with (
            patch(f"{RUNNER_MODULE}._new_flow", new_callable=AsyncMock, return_value=created_flow),
            patch(
                f"{RUNNER_MODULE}.get_or_create_default_folder",
                new_callable=AsyncMock,
                return_value=SimpleNamespace(id=uuid4()),
            ),
            patch(f"{RUNNER_MODULE}.get_storage_service", MagicMock()),
            patch(f"{RUNNER_MODULE}._resolve_assistant_context", new_callable=AsyncMock, return_value=_context_stub()),
            patch(
                f"{RUNNER_MODULE}.execute_flow_with_validation_streaming",
                side_effect=_stream_of(blocked_events),
            ),
            patch(f"{RUNNER_MODULE}.get_catalog_policy_service", return_value=policy_service),
            patch(f"{RUNNER_MODULE}._save_flow_to_fs", new_callable=AsyncMock) as save_flow,
            pytest.raises(HTTPException) as exc_info,
        ):
            await run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction="Build a blocked flow",
            )

        assert exc_info.value.status_code == 400
        session.delete.assert_awaited_once_with(created_flow)
        # Three commits: the provisional-flow create, the pre-run transaction
        # release (#14445), and the delete that cleans the provisional row up.
        assert session.commit.await_count == 3
        save_flow.assert_not_awaited()


class TestRunAssistantReleasesTransactionBeforeRun:
    """Issue #14445: the caller's DB transaction must not span the assistant run.

    The MCP ``run_assistant`` tool hands the runner one session for flow
    loading, the agent loop, and persistence. The runner must commit the read
    transaction before the (potentially minutes-long) stream starts; the
    persistence write then re-reads under a fresh short FOR UPDATE transaction.
    """

    @pytest.mark.asyncio
    async def test_should_commit_the_read_transaction_before_the_stream_starts(self):
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        user_id = uuid4()
        flow = SimpleNamespace(
            id=uuid4(), name="My Flow", data={"nodes": [], "edges": []}, version_token=None, user_id=user_id
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)

        commits_when_stream_created: list[int] = []

        def _tracking_stream(*_args, **_kwargs):
            commits_when_stream_created.append(session.commit.await_count)
            return _stream_of(EVENTS_WITH_FLOW)()

        with (
            patch(
                f"{RUNNER_MODULE}._resolve_assistant_context",
                new_callable=AsyncMock,
                return_value=_context_stub(),
            ),
            patch(f"{RUNNER_MODULE}.execute_flow_with_validation_streaming", side_effect=_tracking_stream),
            patch(f"{RUNNER_MODULE}._save_flow_to_fs", new_callable=AsyncMock),
            patch(f"{RUNNER_MODULE}.get_storage_service", MagicMock()),
        ):
            result = await run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction="Build a chat flow",
                flow_id=str(flow.id),
            )

        assert commits_when_stream_created == [1], (
            "the read transaction must be committed before the assistant stream is created"
        )
        # Second commit is the persistence write, after the FOR UPDATE re-read.
        assert session.commit.await_count == 2
        session.refresh.assert_awaited_once_with(flow, with_for_update=True)
        assert result["flow_changed"] is True


class TestRunAssistantProgressForwarding:
    """run_assistant is a black box for external callers — forward progress.

    Each ``progress`` SSE event must reach the MCP caller as a progress/log
    notification, and any forwarding failure must be swallowed so it can
    never break the run (stdio clients without progress support included).
    """

    PROGRESS_EVENTS = [
        {"event": "progress", "step": "analyzing", "message": "Analyzing your request"},
        {"event": "progress", "step": "generating_flow"},
        {"event": "complete", "data": {"result": "Done."}},
    ]

    @pytest.mark.asyncio
    async def test_should_forward_each_progress_event_to_the_callback(self):
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        user_id = uuid4()
        flow = SimpleNamespace(
            id=uuid4(), name="My Flow", data={"nodes": [], "edges": []}, version_token=None, user_id=user_id
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)
        received: list[dict] = []

        async def on_progress(event: dict) -> None:
            received.append(event)

        with (
            patch(f"{RUNNER_MODULE}._resolve_assistant_context", new_callable=AsyncMock, return_value=_context_stub()),
            patch(
                f"{RUNNER_MODULE}.execute_flow_with_validation_streaming",
                side_effect=_stream_of(self.PROGRESS_EVENTS),
            ),
        ):
            result = await run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction="Build something",
                flow_id=str(flow.id),
                on_progress=on_progress,
            )

        assert [e["step"] for e in received] == ["analyzing", "generating_flow"]
        assert result["result"] == "Done."

    @pytest.mark.asyncio
    async def test_should_swallow_callback_failures_and_finish_the_run(self):
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        user_id = uuid4()
        flow = SimpleNamespace(
            id=uuid4(), name="My Flow", data={"nodes": [], "edges": []}, version_token=None, user_id=user_id
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)

        async def broken_callback(_event: dict) -> None:
            msg = "notification channel is gone"
            raise RuntimeError(msg)

        with (
            patch(f"{RUNNER_MODULE}._resolve_assistant_context", new_callable=AsyncMock, return_value=_context_stub()),
            patch(
                f"{RUNNER_MODULE}.execute_flow_with_validation_streaming",
                side_effect=_stream_of(self.PROGRESS_EVENTS),
            ),
        ):
            result = await run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction="Build something",
                flow_id=str(flow.id),
                on_progress=broken_callback,
            )

        assert result["result"] == "Done."

    @pytest.mark.asyncio
    async def test_should_run_unchanged_without_a_progress_callback(self):
        from langflow.agentic.utils.assistant_runner import run_assistant_and_persist

        user_id = uuid4()
        flow = SimpleNamespace(
            id=uuid4(), name="My Flow", data={"nodes": [], "edges": []}, version_token=None, user_id=user_id
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)
        with (
            patch(f"{RUNNER_MODULE}._resolve_assistant_context", new_callable=AsyncMock, return_value=_context_stub()),
            patch(
                f"{RUNNER_MODULE}.execute_flow_with_validation_streaming",
                side_effect=_stream_of(self.PROGRESS_EVENTS),
            ),
        ):
            result = await run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction="Build something",
                flow_id=str(flow.id),
            )

        assert result["result"] == "Done."


class TestRunAssistantToolContextBridge:
    """The MCP tool must translate progress events into ctx notifications.

    Progress is sent via session.send_progress_notification WITH
    related_request_id — ctx.report_progress omits it and the stateless
    streamable-http transport then drops the notification (observed live,
    2026-07-08, on /api/v1/agentic/mcp: logs arrived, progress did not).
    """

    def _ctx_stub(self, progress_token: str | None = "prog-1") -> SimpleNamespace:  # noqa: S107 — MCP token, not a secret
        session = SimpleNamespace(send_progress_notification=AsyncMock())
        request_context = SimpleNamespace(
            meta=SimpleNamespace(progressToken=progress_token) if progress_token else None,
            session=session,
        )
        return SimpleNamespace(request_context=request_context, request_id="req-1", info=AsyncMock())

    @pytest.mark.asyncio
    async def test_should_emit_mcp_progress_and_log_for_each_event(self):
        from langflow.agentic.mcp.server import _make_progress_forwarder

        ctx = self._ctx_stub()
        forward = _make_progress_forwarder(ctx)
        assert forward is not None

        await forward({"event": "progress", "step": "analyzing", "message": "Analyzing your request"})
        await forward({"event": "progress", "step": "generating_flow"})

        send = ctx.request_context.session.send_progress_notification
        assert send.await_count == 2
        first_call = send.await_args_list[0].kwargs
        assert first_call["progress"] == 1.0
        assert first_call["message"] == "Analyzing your request"
        assert first_call["progress_token"] == "prog-1"  # noqa: S105 — MCP token, not a secret
        assert first_call["related_request_id"] == "req-1"
        second_call = send.await_args_list[1].kwargs
        assert second_call["progress"] == 2.0
        assert second_call["message"] == "generating_flow"
        assert ctx.info.await_count == 2

    @pytest.mark.asyncio
    async def test_should_only_log_when_the_caller_sent_no_progress_token(self):
        from langflow.agentic.mcp.server import _make_progress_forwarder

        ctx = self._ctx_stub(progress_token=None)
        forward = _make_progress_forwarder(ctx)

        await forward({"event": "progress", "step": "analyzing"})

        ctx.request_context.session.send_progress_notification.assert_not_awaited()
        assert ctx.info.await_count == 1

    @pytest.mark.asyncio
    async def test_should_return_none_without_a_context(self):
        from langflow.agentic.mcp.server import _make_progress_forwarder

        assert _make_progress_forwarder(None) is None

    @pytest.mark.asyncio
    async def test_should_swallow_context_notification_failures(self):
        from langflow.agentic.mcp.server import _make_progress_forwarder

        ctx = self._ctx_stub()
        ctx.request_context.session.send_progress_notification.side_effect = RuntimeError("client went away")
        forward = _make_progress_forwarder(ctx)

        await forward({"event": "progress", "step": "analyzing"})

    @pytest.mark.asyncio
    async def test_should_pass_a_forwarder_into_the_runner_when_ctx_is_present(self):
        from langflow.agentic.mcp import server as mcp_server

        captured_kwargs: dict = {}

        async def capture(**kwargs):
            captured_kwargs.update(kwargs)
            return {"flow_id": "x", "link": "/flow/x", "result": "ok", "flow_changed": False}

        session_ctx = AsyncMock()
        session_ctx.__aenter__ = AsyncMock(return_value=AsyncMock())
        session_ctx.__aexit__ = AsyncMock(return_value=False)

        with (
            patch.object(mcp_server, "_ensure_services", new_callable=AsyncMock),
            patch.object(mcp_server, "session_scope", return_value=session_ctx),
            patch.object(mcp_server, "run_assistant_and_persist", side_effect=capture),
            patch.dict("os.environ", {AGENTIC_USER_ID_ENV_VAR: str(uuid4())}),
        ):
            await mcp_server.run_assistant(
                instruction="Build a chat flow",
                ctx=self._ctx_stub(),
            )

        assert callable(captured_kwargs.get("on_progress")), "ctx must be bridged into on_progress"

        await captured_kwargs["on_progress"]({"event": "progress", "step": "analyzing"})

    @pytest.mark.asyncio
    async def test_should_pass_no_forwarder_when_ctx_is_absent(self):
        from langflow.agentic.mcp import server as mcp_server

        captured_kwargs: dict = {}

        async def capture(**kwargs):
            captured_kwargs.update(kwargs)
            return {"flow_id": "x", "link": "/flow/x", "result": "ok", "flow_changed": False}

        session_ctx = AsyncMock()
        session_ctx.__aenter__ = AsyncMock(return_value=AsyncMock())
        session_ctx.__aexit__ = AsyncMock(return_value=False)

        with (
            patch.object(mcp_server, "_ensure_services", new_callable=AsyncMock),
            patch.object(mcp_server, "session_scope", return_value=session_ctx),
            patch.object(mcp_server, "run_assistant_and_persist", side_effect=capture),
            patch.dict("os.environ", {AGENTIC_USER_ID_ENV_VAR: str(uuid4())}),
        ):
            await mcp_server.run_assistant(instruction="Build a chat flow")

        assert captured_kwargs.get("on_progress") is None


class TestRunAssistantAppliesProposedFieldEdits:
    """Bug #13641: headless MCP must persist proposed text edits.

    A proposed text edit (configure_component in propose-mode OR a direct
    ProposeFieldEdit call) emits an edit_field event but never writes the value
    into the working flow. Headless MCP has no UI to apply the proposal, so the
    runner must apply it before persisting or the change is silently dropped.
    """

    MARKER = "PIRATE-MARKER-9000"

    @staticmethod
    def _agent_data(system_prompt_value: str) -> dict:
        """Inner flow data (nodes/edges) — the shape stored in ``Flow.data``."""
        return {
            "nodes": [
                {
                    "id": "Agent-1",
                    "data": {
                        "id": "Agent-1",
                        "type": "Agent",
                        "node": {"template": {"system_prompt": {"value": system_prompt_value}}},
                    },
                }
            ],
            "edges": [],
        }

    def _edit_field_events(self) -> list[dict]:
        return [
            {
                "event": "flow_update",
                "action": "edit_field",
                "component_id": "Agent-1",
                "field": "system_prompt",
                "old_value": "You are a Langflow Agent.",
                "new_value": self.MARKER,
                "patch": [
                    {
                        "op": "replace",
                        "path": "/data/nodes/0/data/node/template/system_prompt/value",
                        "value": self.MARKER,
                    }
                ],
            },
            {"event": "complete", "data": {"result": "Proposed the system prompt change."}},
        ]

    @pytest.mark.asyncio
    async def test_should_persist_proposed_edit_when_working_flow_omits_it(self):
        from langflow.agentic.utils import assistant_runner

        user_id = uuid4()
        flow = SimpleNamespace(
            id=uuid4(),
            name="My Flow",
            data=self._agent_data("You are a Langflow Agent."),
            version_token=None,
            user_id=user_id,
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)

        # The working flow snapshot still holds the OLD prompt — the proposal was
        # never applied to it (the bug). The runner must apply the edit_field.
        working_without_edit = {"data": self._agent_data("You are a Langflow Agent.")}

        with (
            patch.object(
                assistant_runner, "_resolve_assistant_context", new_callable=AsyncMock, return_value=_context_stub()
            ),
            patch.object(
                assistant_runner,
                "execute_flow_with_validation_streaming",
                side_effect=_stream_of(self._edit_field_events()),
            ),
            patch.object(assistant_runner, "get_working_flow", return_value=working_without_edit),
            patch.object(assistant_runner, "_save_flow_to_fs", new_callable=AsyncMock),
            patch.object(assistant_runner, "get_storage_service", MagicMock()),
        ):
            result = await assistant_runner.run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction=f"Set the Agent's system prompt to exactly '{self.MARKER}'.",
                flow_id=str(flow.id),
            )

        assert result["flow_changed"] is True
        persisted = flow.data["nodes"][0]["data"]["node"]["template"]["system_prompt"]["value"]
        assert persisted == self.MARKER, f"the proposed text edit must persist headlessly; got {persisted!r}"

    @pytest.mark.asyncio
    async def test_should_apply_proposed_edit_on_the_event_replay_fallback(self):
        # No working-flow snapshot (empty) → the runner falls back to canvas.data
        # built from the flow's initial data; the edit_field must still land.
        from langflow.agentic.utils import assistant_runner

        user_id = uuid4()
        flow = SimpleNamespace(
            id=uuid4(),
            name="My Flow",
            data=self._agent_data("You are a Langflow Agent."),
            version_token=None,
            user_id=user_id,
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)

        with (
            patch.object(
                assistant_runner, "_resolve_assistant_context", new_callable=AsyncMock, return_value=_context_stub()
            ),
            patch.object(
                assistant_runner,
                "execute_flow_with_validation_streaming",
                side_effect=_stream_of(self._edit_field_events()),
            ),
            patch.object(assistant_runner, "get_working_flow", return_value=None),
            patch.object(assistant_runner, "_save_flow_to_fs", new_callable=AsyncMock),
            patch.object(assistant_runner, "get_storage_service", MagicMock()),
        ):
            await assistant_runner.run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction=f"Set the Agent's system prompt to exactly '{self.MARKER}'.",
                flow_id=str(flow.id),
            )

        persisted = flow.data["nodes"][0]["data"]["node"]["template"]["system_prompt"]["value"]
        assert persisted == self.MARKER, f"the proposed edit must land on the replay fallback too; got {persisted!r}"


class TestRunAssistantPersistsAuthoritativeWorkingFlow:
    """E1 (Eric): persist the authoritative working-flow snapshot so configure/remove/tool-mode survive."""

    AUTHORITATIVE_FLOW = {
        "data": {
            "nodes": [
                {
                    "id": "Agent-1",
                    "data": {
                        "id": "Agent-1",
                        "type": "Agent",
                        "node": {"template": {"system_prompt": {"value": "baker"}}},
                    },
                }
            ],
            "edges": [],
        }
    }

    @pytest.mark.asyncio
    async def test_should_persist_working_flow_snapshot_when_agent_configured_and_removed(self):
        from langflow.agentic.utils import assistant_runner

        user_id = uuid4()
        flow = SimpleNamespace(
            id=uuid4(),
            name="My Flow",
            data={"nodes": [{"id": "Agent-1"}, {"id": "Old-1"}], "edges": []},
            version_token=None,
            user_id=user_id,
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)

        events = [
            {
                "event": "flow_update",
                "action": "configure",
                "component_id": "Agent-1",
                "params": {"system_prompt": "baker"},
            },
            {"event": "flow_update", "action": "remove_component", "component_id": "Old-1"},
            {"event": "complete", "data": {"result": "Configured the agent and removed a node."}},
        ]
        with (
            patch.object(
                assistant_runner, "_resolve_assistant_context", new_callable=AsyncMock, return_value=_context_stub()
            ),
            patch.object(assistant_runner, "execute_flow_with_validation_streaming", side_effect=_stream_of(events)),
            patch.object(assistant_runner, "get_working_flow", return_value=self.AUTHORITATIVE_FLOW),
            patch.object(assistant_runner, "_save_flow_to_fs", new_callable=AsyncMock),
            patch.object(assistant_runner, "get_storage_service", MagicMock()),
        ):
            result = await assistant_runner.run_assistant_and_persist(
                session=session, user_id=user_id, instruction="configure the agent", flow_id=str(flow.id)
            )

        assert result["flow_changed"] is True
        # The authoritative working flow wins: configure applied, Old-1 gone.
        assert [n["id"] for n in flow.data["nodes"]] == ["Agent-1"]
        agent = flow.data["nodes"][0]
        assert agent["data"]["node"]["template"]["system_prompt"]["value"] == "baker"

    @pytest.mark.asyncio
    async def test_should_persist_empty_working_flow_after_removing_last_blocked_component(self):
        from langflow.agentic.utils import assistant_runner

        user_id = uuid4()
        blocked_node = {
            "id": "Blocked-1",
            "data": {"id": "Blocked-1", "type": "BlockedComponent"},
        }
        flow = SimpleNamespace(
            id=uuid4(),
            name="My Flow",
            data={"nodes": [blocked_node], "edges": []},
            version_token=None,
            user_id=user_id,
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)
        events = [
            {"event": "flow_update", "action": "remove_component", "component_id": "Blocked-1"},
            {"event": "complete", "data": {"result": "Removed the blocked component."}},
        ]
        policy_service = SimpleNamespace(snapshot=CatalogPolicySnapshot(blocked_component_keys={"BlockedComponent"}))

        with (
            patch.object(
                assistant_runner, "_resolve_assistant_context", new_callable=AsyncMock, return_value=_context_stub()
            ),
            patch.object(assistant_runner, "execute_flow_with_validation_streaming", side_effect=_stream_of(events)),
            patch.object(
                assistant_runner,
                "get_working_flow",
                return_value={"data": {"nodes": [], "edges": []}},
            ),
            patch.object(assistant_runner, "get_catalog_policy_service", return_value=policy_service),
            patch.object(assistant_runner, "_save_flow_to_fs", new_callable=AsyncMock),
            patch.object(assistant_runner, "get_storage_service", MagicMock()),
        ):
            result = await assistant_runner.run_assistant_and_persist(
                session=session,
                user_id=user_id,
                instruction="remove the blocked component",
                flow_id=str(flow.id),
            )

        assert result["flow_changed"] is True
        assert flow.data == {"nodes": [], "edges": []}
        # Two commits: the pre-run transaction release (#14445) and the
        # persistence write after the FOR UPDATE re-read.
        assert session.commit.await_count == 2

    @pytest.mark.asyncio
    async def test_should_fall_back_to_event_replay_when_working_flow_is_empty(self):
        from langflow.agentic.utils import assistant_runner

        user_id = uuid4()
        flow = SimpleNamespace(
            id=uuid4(), name="My Flow", data={"nodes": [], "edges": []}, version_token=None, user_id=user_id
        )
        session = _session_mock()
        session.get = AsyncMock(return_value=flow)

        node = {"id": "ChatInput-x", "data": {"id": "ChatInput-x", "type": "ChatInput"}}
        events = [
            {"event": "flow_update", "action": "add_component", "node": node},
            {"event": "complete", "data": {"result": "Added it."}},
        ]
        with (
            patch.object(
                assistant_runner, "_resolve_assistant_context", new_callable=AsyncMock, return_value=_context_stub()
            ),
            patch.object(assistant_runner, "execute_flow_with_validation_streaming", side_effect=_stream_of(events)),
            patch.object(assistant_runner, "get_working_flow", return_value=None),
            patch.object(assistant_runner, "_save_flow_to_fs", new_callable=AsyncMock),
            patch.object(assistant_runner, "get_storage_service", MagicMock()),
        ):
            result = await assistant_runner.run_assistant_and_persist(
                session=session, user_id=user_id, instruction="add input", flow_id=str(flow.id)
            )

        assert result["flow_changed"] is True
        assert [n["id"] for n in flow.data["nodes"]] == ["ChatInput-x"]
