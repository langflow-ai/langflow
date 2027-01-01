"""Unit tests for langflow.services.memory_base.task.

Covers the gaps not addressed by TestIngestMemoryTask in test_memory_bases.py:
- ingest_memory_task: missing kb_root, pre-ingestion cancel, zero-document early-out
- extract_content_block_text: all block types, edge cases
- build_documents_from_messages: chunking, content-block text, missing fields
- _advance_cursor: vanished session, normal update
- _mark_messages_ingested: correct DB update shape
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langflow.api.utils.kb_helpers import DocumentWriteResult
from langflow.services.database.models.message.model import MessageTable
from lfx.services.model_provider_policy import (
    ModelProviderPolicyError,
    ModelProviderPolicyPurpose,
    ModelProviderPolicySnapshot,
)

# ------------------------------------------------------------------ #
#  Shared helpers                                                      #
# ------------------------------------------------------------------ #


def _make_message(
    *,
    flow_id: uuid.UUID | None = None,
    session_id: str = "sess-1",
    text: str = "hello",
    run_id: uuid.UUID | None = None,
    timestamp: datetime | None = None,
    content_blocks: list | None = None,
) -> MessageTable:
    return MessageTable(
        id=uuid.uuid4(),
        sender="AI",
        sender_name="Bot",
        session_id=session_id,
        text=text,
        flow_id=flow_id or uuid.uuid4(),
        timestamp=timestamp or datetime.now(timezone.utc),
        run_id=run_id,
        content_blocks=content_blocks or [],
    )


def _fake_scope(mock_db):
    class _FakeCtx:
        async def __aenter__(self):
            return mock_db

        async def __aexit__(self, *a):
            pass

    scope = MagicMock()
    scope.return_value = _FakeCtx()
    return scope


def _owner_actor_fields(user_id: uuid.UUID | None = None) -> dict:
    resolved_user_id = user_id or uuid.uuid4()
    return {
        "owner_user_id": resolved_user_id,
        "actor_user_id": resolved_user_id,
    }


def _request(*, flow_id: uuid.UUID, user_id: uuid.UUID, memory_base_id: uuid.UUID | None = None):
    from langflow.services.memory_base.task import IngestionRequest

    return IngestionRequest(
        memory_base_id=memory_base_id or uuid.uuid4(),
        session_id="scope-test",
        flow_id=flow_id,
        kb_name="kb",
        kb_username="user",
        **_owner_actor_fields(user_id),
        embedding_provider="OpenAI",
        embedding_model="text-embedding-3-small",
        cursor_id=None,
        task_job_id=uuid.uuid4(),
        job_service=MagicMock(),
    )


class _ScopePolicy:
    def __init__(self, *, allowed_project_id: uuid.UUID | None) -> None:
        self.allowed_project_id = allowed_project_id
        self.calls = []

    def _decision(self, *, context, candidate_provider_ids, purpose):
        self.calls.append((context, candidate_provider_ids, purpose))
        allowed = (
            candidate_provider_ids if context.attributes.get("project_id") == self.allowed_project_id else frozenset()
        )
        return ModelProviderPolicySnapshot(
            context=context,
            purpose=purpose,
            candidate_provider_ids=candidate_provider_ids,
            allowed_provider_ids=allowed,
        )

    def resolve(self, *, context, candidate_provider_ids, purpose):
        return self._decision(
            context=context,
            candidate_provider_ids=candidate_provider_ids,
            purpose=purpose,
        )

    async def aresolve(self, *, context, candidate_provider_ids, purpose):
        return self._decision(
            context=context,
            candidate_provider_ids=candidate_provider_ids,
            purpose=purpose,
        )


class TestIngestionProviderScope:
    @staticmethod
    def _flow_db(flow, user, *, memory_base_id, flow_id, owner_user_id):
        from langflow.services.database.models.memory_base.model import MemoryBase

        memory_base = MemoryBase(
            id=memory_base_id,
            name="memory",
            flow_id=flow_id,
            user_id=owner_user_id,
            kb_name="kb",
        )
        memory_base_result = MagicMock()
        memory_base_result.first.return_value = memory_base
        flow_result = MagicMock()
        flow_result.first.return_value = flow
        db = AsyncMock()
        db.exec = AsyncMock(side_effect=[memory_base_result, flow_result])
        db.get = AsyncMock(return_value=user)
        return db

    @staticmethod
    def _early_exit_patches():
        return (
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[])),
        )

    @pytest.mark.asyncio
    async def test_preflight_uses_async_hierarchy_refresh_for_both_providers(self):
        from langflow.services.database.models.flow.model import Flow
        from langflow.services.database.models.memory_base.model import MemoryBase
        from langflow.services.memory_base.provider_scope import (
            MemoryProviderScope,
            preflight_memory_provider_use,
        )

        owner_user_id = uuid.uuid4()
        actor_user_id = uuid.uuid4()
        project_id = uuid.uuid4()
        workspace_id = uuid.uuid4()
        flow = Flow(
            id=uuid.uuid4(),
            user_id=owner_user_id,
            name="moved flow",
            folder_id=project_id,
            workspace_id=workspace_id,
        )
        scope = MemoryProviderScope(
            memory_base=MemoryBase(
                id=uuid.uuid4(),
                name="memory",
                flow_id=flow.id,
                user_id=owner_user_id,
                kb_name="kb",
            ),
            flow=flow,
            actor_user_id=actor_user_id,
            is_superuser=False,
        )
        async_calls = []

        class _AsyncHierarchyPolicy:
            def resolve(self, **_kwargs):
                msg = "Memory preflight must not use the stale synchronous policy path"
                raise AssertionError(msg)

            async def aresolve(self, *, context, candidate_provider_ids, purpose):
                async_calls.append((context, candidate_provider_ids, purpose))
                return ModelProviderPolicySnapshot(
                    context=context,
                    purpose=purpose,
                    candidate_provider_ids=candidate_provider_ids,
                    allowed_provider_ids=candidate_provider_ids,
                )

        with (
            patch("lfx.services.deps.get_model_provider_policy_service", return_value=_AsyncHierarchyPolicy()),
            patch("langflow.services.memory_base.provider_scope.infer_llm_provider", return_value="Anthropic"),
        ):
            policies = await preflight_memory_provider_use(
                scope,
                embedding_provider="OpenAI",
                preprocessing=True,
                preproc_model="claude-test",
            )

        assert len(async_calls) == 2
        assert all(call[0].user_id == actor_user_id for call in async_calls)
        assert all(call[0].attributes["project_id"] == project_id for call in async_calls)
        assert all(call[0].attributes["workspace_id"] == workspace_id for call in async_calls)
        assert all(call[2] is ModelProviderPolicyPurpose.USE for call in async_calls)
        assert policies.embedding.context == async_calls[0][0]
        assert policies.preprocessing is not None
        assert policies.preprocessing.context == async_calls[1][0]

    @pytest.mark.asyncio
    async def test_project_grant_overrides_global_deny_using_server_flow_scope(self):
        from langflow.services.database.models.flow.model import Flow
        from langflow.services.memory_base.task import ingest_memory_task

        user_id = uuid.uuid4()
        memory_base_id = uuid.uuid4()
        flow_id = uuid.uuid4()
        project_id = uuid.uuid4()
        workspace_id = uuid.uuid4()
        flow = Flow(
            id=flow_id,
            user_id=user_id,
            name="stored flow",
            folder_id=project_id,
            workspace_id=workspace_id,
        )
        user = MagicMock(id=user_id, is_superuser=False)
        db = self._flow_db(
            flow,
            user,
            memory_base_id=memory_base_id,
            flow_id=flow_id,
            owner_user_id=user_id,
        )
        policy = _ScopePolicy(allowed_project_id=project_id)
        lock, release, cursor, pending = self._early_exit_patches()

        with (
            patch("langflow.services.memory_base.task.session_scope", _fake_scope(db)),
            patch("lfx.services.deps.get_model_provider_policy_service", return_value=policy),
            lock,
            release,
            cursor,
            pending,
        ):
            result = await ingest_memory_task(
                request=_request(flow_id=flow_id, user_id=user_id, memory_base_id=memory_base_id)
            )

        assert result["ingested"] == 0
        context, _candidates, purpose = policy.calls[0]
        assert context.attributes["project_id"] == project_id
        assert context.attributes["workspace_id"] == workspace_id
        assert context.attributes["provider_scope_required"] is True
        assert purpose is ModelProviderPolicyPurpose.USE

    @pytest.mark.asyncio
    async def test_project_deny_overrides_global_grant_before_lock_or_provider_work(self):
        from langflow.services.database.models.flow.model import Flow
        from langflow.services.memory_base.task import ingest_memory_task

        user_id = uuid.uuid4()
        memory_base_id = uuid.uuid4()
        flow_id = uuid.uuid4()
        denied_project_id = uuid.uuid4()
        flow = Flow(id=flow_id, user_id=user_id, name="stored flow", folder_id=denied_project_id)
        user = MagicMock(id=user_id, is_superuser=False)
        db = self._flow_db(
            flow,
            user,
            memory_base_id=memory_base_id,
            flow_id=flow_id,
            owner_user_id=user_id,
        )
        policy = _ScopePolicy(allowed_project_id=uuid.uuid4())
        acquire = AsyncMock(return_value=asyncio.Lock())

        with (
            patch("langflow.services.memory_base.task.session_scope", _fake_scope(db)),
            patch("lfx.services.deps.get_model_provider_policy_service", return_value=policy),
            patch("langflow.services.memory_base.task._acquire_session_lock", acquire),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[])),
            patch("langflow.services.memory_base.task.KBIngestionHelper.build_embeddings", AsyncMock()) as embeddings,
            patch("langflow.services.memory_base.task.backend_for_name") as create_backend,
            pytest.raises(ModelProviderPolicyError),
        ):
            await ingest_memory_task(request=_request(flow_id=flow_id, user_id=user_id, memory_base_id=memory_base_id))

        acquire.assert_not_awaited()
        embeddings.assert_not_awaited()
        create_backend.assert_not_called()

    @pytest.mark.asyncio
    async def test_missing_flow_fails_closed_before_lock_or_provider_work(self):
        from langflow.services.memory_base.task import ingest_memory_task

        user_id = uuid.uuid4()
        memory_base_id = uuid.uuid4()
        flow_id = uuid.uuid4()
        user = MagicMock(id=user_id, is_superuser=False)
        db = self._flow_db(
            None,
            user,
            memory_base_id=memory_base_id,
            flow_id=flow_id,
            owner_user_id=user_id,
        )
        acquire = AsyncMock(return_value=asyncio.Lock())

        with (
            patch("langflow.services.memory_base.task.session_scope", _fake_scope(db)),
            patch("langflow.services.memory_base.task._acquire_session_lock", acquire),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[])),
            patch("langflow.services.memory_base.task.KBIngestionHelper.build_embeddings", AsyncMock()) as embeddings,
            patch("langflow.services.memory_base.task.backend_for_name") as create_backend,
            pytest.raises(PermissionError, match=r"Flow .* not found"),
        ):
            await ingest_memory_task(request=_request(flow_id=flow_id, user_id=user_id, memory_base_id=memory_base_id))

        acquire.assert_not_awaited()
        embeddings.assert_not_awaited()
        create_backend.assert_not_called()

    def test_distributed_job_payload_has_no_client_supplied_scope_fields(self):
        from dataclasses import fields

        from langflow.services.memory_base.task import IngestionRequest

        field_names = {field.name for field in fields(IngestionRequest)}

        assert "workspace_id" not in field_names
        assert "project_id" not in field_names
        assert "owner_user_id" in field_names
        assert "actor_user_id" in field_names
        assert "user_id" not in field_names

    @pytest.mark.asyncio
    @pytest.mark.parametrize("actor_state", [None, False], ids=["deleted", "inactive"])
    async def test_scope_resolution_rejects_deleted_or_inactive_actor(self, actor_state):
        from langflow.services.database.models.flow.model import Flow
        from langflow.services.database.models.memory_base.model import MemoryBase
        from langflow.services.database.models.user.model import User
        from langflow.services.memory_base.provider_scope import resolve_memory_provider_scope

        owner_user_id = uuid.uuid4()
        actor_user_id = uuid.uuid4()
        flow = Flow(id=uuid.uuid4(), user_id=owner_user_id, name="stored flow")
        memory_base = MemoryBase(
            id=uuid.uuid4(),
            name="memory",
            flow_id=flow.id,
            user_id=owner_user_id,
            kb_name="kb",
        )
        mb_result = MagicMock()
        mb_result.first.return_value = memory_base
        flow_result = MagicMock()
        flow_result.first.return_value = flow
        db = AsyncMock()
        db.exec = AsyncMock(side_effect=[mb_result, flow_result])
        db.get = AsyncMock(
            return_value=None
            if actor_state is None
            else User(id=actor_user_id, username="actor", is_active=actor_state)
        )

        with pytest.raises(PermissionError, match="actor"):
            await resolve_memory_provider_scope(
                db,
                memory_base_id=memory_base.id,
                owner_user_id=owner_user_id,
                actor_user_id=actor_user_id,
            )

    @pytest.mark.asyncio
    async def test_worker_reloads_moved_flow_for_actor_and_resets_context(self):
        from langflow.services.database.models.flow.model import Flow
        from langflow.services.database.models.memory_base.model import MemoryBase
        from langflow.services.memory_base.provider_scope import MemoryProviderScope
        from langflow.services.memory_base.task import IngestionRequest, ingest_memory_task
        from lfx.services.model_provider_policy import current_model_provider_policy_context

        owner_user_id = uuid.uuid4()
        actor_user_id = uuid.uuid4()
        current_project_id = uuid.uuid4()
        flow = Flow(
            id=uuid.uuid4(),
            user_id=owner_user_id,
            name="moved flow",
            folder_id=current_project_id,
        )
        memory_base = MemoryBase(
            id=uuid.uuid4(),
            name="memory",
            flow_id=flow.id,
            user_id=owner_user_id,
            kb_name="kb",
        )
        scope = MemoryProviderScope(
            memory_base=memory_base,
            flow=flow,
            actor_user_id=actor_user_id,
            is_superuser=False,
        )
        policy = _ScopePolicy(allowed_project_id=current_project_id)
        acquire = AsyncMock(return_value=asyncio.Lock())

        with (
            patch("langflow.services.memory_base.task.session_scope", _fake_scope(AsyncMock())),
            patch("langflow.services.memory_base.task.resolve_memory_provider_scope", AsyncMock(return_value=scope)),
            patch("lfx.services.deps.get_model_provider_policy_service", return_value=policy),
            patch("langflow.services.memory_base.task._acquire_session_lock", acquire),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[])),
        ):
            result = await ingest_memory_task(
                request=IngestionRequest(
                    memory_base_id=memory_base.id,
                    session_id="moved",
                    flow_id=uuid.uuid4(),  # stale dispatch snapshot; current MB row wins
                    kb_name="stale-kb",
                    kb_username="owner",
                    owner_user_id=owner_user_id,
                    actor_user_id=actor_user_id,
                    embedding_provider="stale-provider",
                    embedding_model="stale-model",
                    cursor_id=None,
                    task_job_id=uuid.uuid4(),
                    job_service=MagicMock(),
                )
            )

        assert result["ingested"] == 0
        assert acquire.await_count == 1
        context, _candidates, _purpose = policy.calls[0]
        assert context.user_id == actor_user_id
        assert context.attributes["project_id"] == current_project_id
        assert current_model_provider_policy_context() is None

    @pytest.mark.asyncio
    async def test_worker_revocation_fails_before_lock_secrets_or_network(self):
        from langflow.services.memory_base.task import IngestionRequest, ingest_memory_task

        owner_user_id = uuid.uuid4()
        actor_user_id = uuid.uuid4()
        acquire = AsyncMock()
        preproc = AsyncMock()
        embeddings = AsyncMock()
        create_backend = MagicMock()

        with (
            patch("langflow.services.memory_base.task.session_scope", _fake_scope(AsyncMock())),
            patch(
                "langflow.services.memory_base.task.resolve_memory_provider_scope",
                AsyncMock(side_effect=PermissionError("memory provider actor is inactive")),
            ),
            patch("langflow.services.memory_base.task._acquire_session_lock", acquire),
            patch("langflow.services.memory_base.task.run_preprocessing", preproc),
            patch("langflow.services.memory_base.task._build_embeddings_for_owner", embeddings),
            patch("langflow.services.memory_base.task.backend_for_name", create_backend),
            pytest.raises(PermissionError, match="inactive"),
        ):
            await ingest_memory_task(
                request=IngestionRequest(
                    memory_base_id=uuid.uuid4(),
                    session_id="revoked",
                    flow_id=uuid.uuid4(),
                    kb_name="kb",
                    kb_username="owner",
                    owner_user_id=owner_user_id,
                    actor_user_id=actor_user_id,
                    embedding_provider="OpenAI",
                    embedding_model="text-embedding-3-small",
                    cursor_id=None,
                    task_job_id=uuid.uuid4(),
                    job_service=MagicMock(),
                )
            )

        acquire.assert_not_awaited()
        preproc.assert_not_awaited()
        embeddings.assert_not_awaited()
        create_backend.assert_not_called()

    @pytest.mark.asyncio
    async def test_worker_preflights_both_providers_before_any_owner_secret(self):
        from langflow.services.database.models.flow.model import Flow
        from langflow.services.database.models.memory_base.model import MemoryBase
        from langflow.services.memory_base.provider_scope import MemoryProviderScope
        from langflow.services.memory_base.task import IngestionRequest, ingest_memory_task
        from lfx.base.models.provider_registry import resolve_provider_id

        owner_user_id = uuid.uuid4()
        actor_user_id = uuid.uuid4()
        project_id = uuid.uuid4()
        flow = Flow(id=uuid.uuid4(), user_id=owner_user_id, name="stored flow", folder_id=project_id)
        memory_base = MemoryBase(
            id=uuid.uuid4(),
            name="memory",
            flow_id=flow.id,
            user_id=owner_user_id,
            kb_name="kb",
        )
        scope = MemoryProviderScope(
            memory_base=memory_base,
            flow=flow,
            actor_user_id=actor_user_id,
            is_superuser=False,
        )
        calls: list[str] = []

        class _DenyPreprocessingPolicy:
            async def aresolve(self, *, context, candidate_provider_ids, purpose):
                provider_id = next(iter(candidate_provider_ids))
                calls.append(f"policy:{provider_id}")
                allowed = candidate_provider_ids if provider_id == resolve_provider_id("OpenAI") else frozenset()
                return ModelProviderPolicySnapshot(
                    context=context,
                    purpose=purpose,
                    candidate_provider_ids=candidate_provider_ids,
                    allowed_provider_ids=allowed,
                )

        acquire = AsyncMock()
        embedding_secret = AsyncMock(side_effect=lambda **_kwargs: calls.append("secret:embedding"))
        preprocessing_secret = MagicMock(side_effect=lambda *_args: calls.append("secret:preprocessing"))

        with (
            patch("langflow.services.memory_base.task.session_scope", _fake_scope(AsyncMock())),
            patch("langflow.services.memory_base.task.resolve_memory_provider_scope", AsyncMock(return_value=scope)),
            patch("langflow.services.memory_base.provider_scope.infer_llm_provider", return_value="Anthropic"),
            patch("lfx.services.deps.get_model_provider_policy_service", return_value=_DenyPreprocessingPolicy()),
            patch("langflow.services.memory_base.task._acquire_session_lock", acquire),
            patch("langflow.services.memory_base.task._build_embeddings_for_owner", embedding_secret),
            patch(
                "langflow.services.memory_base.preprocessing.get_api_key_for_provider",
                preprocessing_secret,
            ),
            pytest.raises(ModelProviderPolicyError),
        ):
            await ingest_memory_task(
                request=IngestionRequest(
                    memory_base_id=memory_base.id,
                    session_id="preflight",
                    flow_id=flow.id,
                    kb_name="kb",
                    kb_username="owner",
                    owner_user_id=owner_user_id,
                    actor_user_id=actor_user_id,
                    embedding_provider="OpenAI",
                    embedding_model="text-embedding-3-small",
                    cursor_id=None,
                    task_job_id=uuid.uuid4(),
                    job_service=MagicMock(),
                    preprocessing=True,
                    preproc_model="claude-test",
                )
            )

        assert calls == [
            f"policy:{resolve_provider_id('OpenAI')}",
            f"policy:{resolve_provider_id('Anthropic')}",
        ]
        acquire.assert_not_awaited()
        embedding_secret.assert_not_awaited()
        preprocessing_secret.assert_not_called()

    @pytest.mark.asyncio
    async def test_delegated_embeddings_use_actor_policy_with_owner_credentials(self):
        from langflow.services.memory_base.task import _build_embeddings_for_owner
        from lfx.base.models.provider_registry import resolve_provider_id
        from lfx.services.model_provider_policy import ModelProviderPolicyContext

        owner_user_id = uuid.uuid4()
        actor_user_id = uuid.uuid4()
        provider_id = resolve_provider_id("OpenAI")
        actor_policy = ModelProviderPolicySnapshot(
            context=ModelProviderPolicyContext(user_id=actor_user_id, attributes={"project_id": str(uuid.uuid4())}),
            purpose=ModelProviderPolicyPurpose.USE,
            candidate_provider_ids=frozenset({provider_id}),
            allowed_provider_ids=frozenset({provider_id}),
        )

        with patch("lfx.base.models.unified_models.get_embeddings", return_value=MagicMock()) as get_embeddings:
            await _build_embeddings_for_owner(
                provider="OpenAI",
                model="text-embedding-3-small",
                owner_user_id=owner_user_id,
                actor_user_id=actor_user_id,
                provider_policy=actor_policy,
            )

        assert get_embeddings.call_args.kwargs["user_id"] == owner_user_id
        assert get_embeddings.call_args.kwargs["provider_policy"] is actor_policy

    @pytest.mark.asyncio
    async def test_preprocessing_uses_actor_policy_and_owner_credentials(self):
        from langflow.services.memory_base.preprocessing import run_preprocessing
        from lfx.base.models.provider_registry import resolve_provider_id
        from lfx.services.model_provider_policy import ModelProviderPolicyContext

        owner_user_id = uuid.uuid4()
        actor_user_id = uuid.uuid4()
        mock_llm = MagicMock()
        actor_policy = ModelProviderPolicySnapshot(
            context=ModelProviderPolicyContext(user_id=actor_user_id, attributes={"project_id": str(uuid.uuid4())}),
            purpose=ModelProviderPolicyPurpose.USE,
            candidate_provider_ids=frozenset({resolve_provider_id("Anthropic")}),
            allowed_provider_ids=frozenset({resolve_provider_id("Anthropic")}),
        )

        async def _build_then_respond():
            mock_llm.build_model()
            return MagicMock(text="summary")

        mock_llm.text_response = AsyncMock(side_effect=_build_then_respond)

        with (
            patch("langflow.services.memory_base.preprocessing.infer_llm_provider", return_value="Anthropic"),
            patch(
                "lfx.services.model_provider_policy.require_model_provider",
                return_value=actor_policy,
            ) as require,
            patch(
                "langflow.services.memory_base.preprocessing.get_api_key_for_provider",
                return_value="owner-secret",
            ) as get_key,
            patch("langflow.services.memory_base.preprocessing.LanguageModelComponent", return_value=mock_llm),
            patch("lfx.base.models.unified_models.get_llm", return_value=MagicMock()) as get_llm,
        ):
            await run_preprocessing(
                messages=[_make_message()],
                preproc_model="claude-test",
                preproc_instructions=None,
                kill_phrase="NO_INGEST",
                owner_user_id=owner_user_id,
                actor_user_id=actor_user_id,
            )

        require.assert_called_once_with(user_id=actor_user_id, provider="Anthropic")
        get_key.assert_called_once_with(owner_user_id, "Anthropic")
        assert get_llm.call_args.kwargs["user_id"] == owner_user_id
        assert get_llm.call_args.kwargs["provider_policy"] is actor_policy


@pytest.fixture(autouse=True)
def _storage_operation_for_unit_tests(monkeypatch):
    """Real storage-fence behavior is covered by test_sqlite_application."""
    from langflow.services.memory_base import task

    record = MagicMock(id=uuid.uuid4())
    monkeypatch.setattr(task, "resolve_record", AsyncMock(return_value=record))
    monkeypatch.setattr(task, "operation", lambda *_args, **_kwargs: contextlib.nullcontext(record))
    monkeypatch.setattr(task, "_read_live_session_id", AsyncMock(return_value=uuid.uuid4()))


@pytest.fixture(autouse=True)
def _stored_flow_scope_for_legacy_ingestion_tests(monkeypatch, request):
    """Keep older task-unit fixtures focused below the new scope preflight."""
    if request.cls is TestIngestionProviderScope:
        return

    import langflow.services.memory_base.task as task_module
    from langflow.services.database.models.flow.model import Flow
    from langflow.services.database.models.memory_base.model import MemoryBase
    from langflow.services.memory_base.provider_scope import MemoryProviderScope

    async def resolve_scope(_db, *, memory_base_id, owner_user_id, actor_user_id):
        flow = Flow(id=uuid.uuid4(), user_id=owner_user_id, name="stored test flow")
        return MemoryProviderScope(
            memory_base=MemoryBase(
                id=memory_base_id,
                name="memory",
                flow_id=flow.id,
                user_id=owner_user_id,
                kb_name="kb",
            ),
            flow=flow,
            actor_user_id=actor_user_id,
            is_superuser=False,
        )

    monkeypatch.setattr(task_module, "resolve_memory_provider_scope", resolve_scope)


# ------------------------------------------------------------------ #
#  ingest_memory_task — orchestrator edge cases                       #
# ------------------------------------------------------------------ #


@pytest.fixture
async def ingestion_job_store(tmp_path, monkeypatch):
    """Exercise real job transactions without changing the app's global services."""
    from langflow.services.database.models.jobs.model import Job
    from langflow.services.jobs.service import JobService
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlmodel.ext.asyncio.session import AsyncSession

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'jobs.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Job.__table__.create)

    @contextlib.asynccontextmanager
    async def job_session():
        async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
            yield session

    monkeypatch.setattr("langflow.services.jobs.service.session_scope", job_session)
    try:
        yield JobService()
    finally:
        await engine.dispose()


class TestIngestMemoryTaskEdgeCases:
    @pytest.mark.parametrize("during_write", [False, True], ids=["before-write", "partial-write"])
    async def test_cooperative_cancellation_remains_cancelled_in_job_store(
        self, tmp_path, during_write, ingestion_job_store
    ):
        from langflow.services.database.models.jobs.model import JobStatus, JobType
        from langflow.services.memory_base.task import IngestionRequest, ingest_memory_task

        service = ingestion_job_store
        job_id, flow_id, asset_id, user_id = (uuid.uuid4() for _ in range(4))
        await service.create_job(
            job_id=job_id,
            flow_id=flow_id,
            job_type=JobType.INGESTION,
            asset_id=asset_id,
            asset_type="memory_base",
            user_id=user_id,
        )

        async def cancel_before_write(*_args):
            if during_write:
                return False
            await service.cancel_in_flight_jobs_by_asset(asset_id, "memory_base", user_id=user_id)
            return True

        async def write_partial(**_kwargs):
            await service.cancel_in_flight_jobs_by_asset(asset_id, "memory_base", user_id=user_id)
            return DocumentWriteResult()

        backend = AsyncMock()
        with (
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch(
                "langflow.services.memory_base.task._fetch_pending_messages",
                AsyncMock(return_value=[_make_message(flow_id=flow_id)]),
            ),
            patch("langflow.services.memory_base.task._build_embeddings_for_owner", AsyncMock()),
            patch(
                "langflow.services.memory_base.task.resolve_backend_selection", AsyncMock(return_value=("chroma", {}))
            ),
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task.backend_for_name", AsyncMock(return_value=backend)),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.is_job_cancelled", side_effect=cancel_before_write
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.write_documents_to_backend",
                side_effect=write_partial,
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.cleanup_chroma_chunks_by_job", AsyncMock()
            ) as cleanup,
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()) as mark_ingested,
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()) as advance_cursor,
            contextlib.suppress(asyncio.CancelledError),
        ):
            await service.execute_with_status(
                job_id,
                ingest_memory_task,
                request=IngestionRequest(
                    memory_base_id=asset_id,
                    session_id="cancel-status",
                    flow_id=flow_id,
                    kb_name="kb",
                    kb_username="user",
                    **_owner_actor_fields(user_id),
                    embedding_provider="OpenAI",
                    embedding_model="text-embedding-3-small",
                    cursor_id=None,
                    task_job_id=job_id,
                    job_service=service,
                ),
            )

        stored = await service.get_job_by_job_id(job_id)
        assert stored.status == JobStatus.CANCELLED
        assert stored.finished_timestamp is not None
        mark_ingested.assert_not_awaited()
        advance_cursor.assert_not_awaited()
        assert cleanup.await_count == int(during_write)
        assert backend.teardown.await_count == int(during_write)

    @pytest.mark.asyncio
    async def test_returns_early_when_job_cancelled_before_write(self, tmp_path):
        """Cancellation after fetch must propagate without touching Chroma."""
        from langflow.services.memory_base.task import IngestionRequest, ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        backend_created = False

        def fake_create_backend(*_args, **_kwargs):
            nonlocal backend_created
            backend_created = True
            return MagicMock()

        with (
            pytest.raises(asyncio.CancelledError, match="LANGFLOW_USER_CANCELLED"),
            patch(
                "langflow.services.memory_base.task._acquire_session_lock",
                AsyncMock(return_value=asyncio.Lock()),
            ),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch(
                "langflow.services.memory_base.task._fetch_pending_messages",
                AsyncMock(return_value=[msg]),
            ),
            patch(
                "langflow.services.memory_base.task.build_documents_from_messages",
                return_value=[MagicMock()],
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.is_job_cancelled",
                AsyncMock(return_value=True),
            ),
            patch(
                "langflow.services.memory_base.task.backend_for_name",
                side_effect=fake_create_backend,
            ),
            patch(
                "langflow.services.memory_base.task.resolve_local_store_path",
                return_value=tmp_path,
            ),
        ):
            await ingest_memory_task(
                request=IngestionRequest(
                    memory_base_id=uuid.uuid4(),
                    session_id="s1",
                    flow_id=flow_id,
                    kb_name="kb",
                    kb_username="user",
                    **_owner_actor_fields(),
                    embedding_provider="OpenAI",
                    embedding_model="text-embedding-3-small",
                    cursor_id=None,
                    task_job_id=uuid.uuid4(),
                    job_service=MagicMock(),
                ),
            )

        assert not backend_created

    @pytest.mark.asyncio
    async def test_returns_early_when_documents_list_is_empty(self, tmp_path):
        """All-whitespace messages produce zero documents — early exit before Chroma."""
        from langflow.services.memory_base.task import IngestionRequest, ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id, text="   ")  # whitespace only

        with (
            patch(
                "langflow.services.memory_base.task._acquire_session_lock",
                AsyncMock(return_value=asyncio.Lock()),
            ),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch(
                "langflow.services.memory_base.task._fetch_pending_messages",
                AsyncMock(return_value=[msg]),
            ),
            patch(
                "langflow.services.memory_base.task.resolve_local_store_path",
                return_value=tmp_path,
            ),
        ):
            result = await ingest_memory_task(
                request=IngestionRequest(
                    memory_base_id=uuid.uuid4(),
                    session_id="s1",
                    flow_id=flow_id,
                    kb_name="kb",
                    kb_username="user",
                    **_owner_actor_fields(),
                    embedding_provider="OpenAI",
                    embedding_model="text-embedding-3-small",
                    cursor_id=None,
                    task_job_id=uuid.uuid4(),
                    job_service=MagicMock(),
                ),
            )

        assert result == {"message": "No non-empty messages to ingest", "ingested": 0}

    @pytest.mark.asyncio
    async def test_mark_messages_ingested_called_on_success(self, tmp_path):
        """_mark_messages_ingested must be called exactly once on a successful run."""
        from langflow.services.memory_base.task import IngestionRequest, ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)

        mark_ingested_mock = AsyncMock()

        with (
            patch(
                "langflow.services.memory_base.task._acquire_session_lock",
                AsyncMock(return_value=asyncio.Lock()),
            ),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch(
                "langflow.services.memory_base.task._fetch_pending_messages",
                AsyncMock(return_value=[msg]),
            ),
            patch(
                "langflow.services.memory_base.task.build_documents_from_messages",
                return_value=[MagicMock()],
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.is_job_cancelled",
                AsyncMock(return_value=False),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.build_embeddings",
                AsyncMock(return_value=MagicMock()),
            ),
            patch(
                "langflow.services.memory_base.task.resolve_backend_selection",
                AsyncMock(return_value=("chroma", {})),
            ),
            patch(
                "langflow.services.memory_base.task.backend_for_name",
                return_value=AsyncMock(),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.write_documents_to_backend",
                AsyncMock(return_value=DocumentWriteResult(processed=1, created=1)),
            ),
            patch("langflow.services.memory_base.task.sync_kb_stats_to_record", AsyncMock()),
            patch("langflow.services.memory_base.task._mark_messages_ingested", mark_ingested_mock),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
            patch(
                "langflow.services.memory_base.task.resolve_local_store_path",
                return_value=tmp_path,
            ),
        ):
            await ingest_memory_task(
                request=IngestionRequest(
                    memory_base_id=uuid.uuid4(),
                    session_id="s1",
                    flow_id=flow_id,
                    kb_name="kb",
                    kb_username="user",
                    **_owner_actor_fields(),
                    embedding_provider="OpenAI",
                    embedding_model="text-embedding-3-small",
                    cursor_id=None,
                    task_job_id=uuid.uuid4(),
                    job_service=MagicMock(),
                ),
            )

        mark_ingested_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_mark_messages_ingested_not_called_when_cancelled(self, tmp_path):
        """When write returns fewer docs than sent, messages must NOT be stamped."""
        from langflow.services.memory_base.task import IngestionRequest, ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)

        mark_ingested_mock = AsyncMock()

        with (
            pytest.raises(asyncio.CancelledError, match="LANGFLOW_USER_CANCELLED"),
            patch(
                "langflow.services.memory_base.task._acquire_session_lock",
                AsyncMock(return_value=asyncio.Lock()),
            ),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch(
                "langflow.services.memory_base.task._fetch_pending_messages",
                AsyncMock(return_value=[msg]),
            ),
            patch(
                "langflow.services.memory_base.task.build_documents_from_messages",
                return_value=[MagicMock()],
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.is_job_cancelled",
                AsyncMock(return_value=False),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.build_embeddings",
                AsyncMock(return_value=MagicMock()),
            ),
            patch(
                "langflow.services.memory_base.task.resolve_backend_selection",
                AsyncMock(return_value=("chroma", {})),
            ),
            patch(
                "langflow.services.memory_base.task.backend_for_name",
                return_value=AsyncMock(),
            ),
            # Partial write simulates mid-run cancellation
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.write_documents_to_backend",
                AsyncMock(return_value=DocumentWriteResult(processed=0, created=0)),
            ),
            patch("langflow.services.memory_base.task.sync_kb_stats_to_record", AsyncMock()),
            patch("langflow.services.memory_base.task._mark_messages_ingested", mark_ingested_mock),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
            patch(
                "langflow.services.memory_base.task.resolve_local_store_path",
                return_value=tmp_path,
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.cleanup_chroma_chunks_by_job",
                AsyncMock(),
            ) as cleanup_mock,
        ):
            await ingest_memory_task(
                request=IngestionRequest(
                    memory_base_id=uuid.uuid4(),
                    session_id="s1",
                    flow_id=flow_id,
                    kb_name="kb",
                    kb_username="user",
                    **_owner_actor_fields(),
                    embedding_provider="OpenAI",
                    embedding_model="text-embedding-3-small",
                    cursor_id=None,
                    task_job_id=uuid.uuid4(),
                    job_service=MagicMock(),
                ),
            )

        mark_ingested_mock.assert_not_awaited()
        cleanup_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_cleanup_called_on_write_exception(self, tmp_path):
        """When write_documents_to_backend raises, partial chunks must be cleaned up."""
        from langflow.services.memory_base.task import IngestionRequest, ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)

        with (
            patch(
                "langflow.services.memory_base.task._acquire_session_lock",
                AsyncMock(return_value=asyncio.Lock()),
            ),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch(
                "langflow.services.memory_base.task._fetch_pending_messages",
                AsyncMock(return_value=[msg]),
            ),
            patch(
                "langflow.services.memory_base.task.build_documents_from_messages",
                return_value=[MagicMock()],
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.is_job_cancelled",
                AsyncMock(return_value=False),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.build_embeddings",
                AsyncMock(return_value=MagicMock()),
            ),
            patch(
                "langflow.services.memory_base.task.resolve_backend_selection",
                AsyncMock(return_value=("chroma", {})),
            ),
            patch(
                "langflow.services.memory_base.task.backend_for_name",
                return_value=AsyncMock(),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.write_documents_to_backend",
                AsyncMock(side_effect=RuntimeError("Chroma write failed")),
            ),
            patch(
                "langflow.services.memory_base.task.resolve_local_store_path",
                return_value=tmp_path,
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.cleanup_chroma_chunks_by_job",
                AsyncMock(),
            ) as cleanup_mock,
            pytest.raises(RuntimeError, match="Chroma write failed"),
        ):
            await ingest_memory_task(
                request=IngestionRequest(
                    memory_base_id=uuid.uuid4(),
                    session_id="s1",
                    flow_id=flow_id,
                    kb_name="kb",
                    kb_username="user",
                    **_owner_actor_fields(),
                    embedding_provider="OpenAI",
                    embedding_model="text-embedding-3-small",
                    cursor_id=None,
                    task_job_id=uuid.uuid4(),
                    job_service=MagicMock(),
                ),
            )

        cleanup_mock.assert_awaited_once()


# ------------------------------------------------------------------ #
#  extract_content_block_text                                         #
# ------------------------------------------------------------------ #


class TestExtractContentBlockText:
    def _call(self, blocks):
        from langflow.services.memory_base.document_builders import extract_content_block_text

        return extract_content_block_text(blocks)

    def test_empty_list_returns_empty_string(self):
        assert self._call([]) == ""

    def test_text_block_extracted(self):
        blocks = [{"contents": [{"type": "text", "text": "hello world"}]}]
        result = self._call(blocks)
        assert result == "hello world"

    def test_text_block_whitespace_only_skipped(self):
        blocks = [{"contents": [{"type": "text", "text": "   "}]}]
        result = self._call(blocks)
        assert result == ""

    def test_code_block_with_language(self):
        blocks = [{"contents": [{"type": "code", "language": "python", "code": "print('hi')"}]}]
        result = self._call(blocks)
        assert result == "```python\nprint('hi')\n```"

    def test_code_block_without_language(self):
        blocks = [{"contents": [{"type": "code", "language": "", "code": "x = 1"}]}]
        result = self._call(blocks)
        assert result == "```\nx = 1\n```"

    def test_code_block_empty_code_skipped(self):
        blocks = [{"contents": [{"type": "code", "language": "python", "code": ""}]}]
        result = self._call(blocks)
        assert result == ""

    def test_json_block_serialized(self):
        data = {"key": "value", "num": 42}
        blocks = [{"contents": [{"type": "json", "data": data}]}]
        result = self._call(blocks)
        assert result == json.dumps(data, ensure_ascii=False)

    def test_json_block_none_data_skipped(self):
        blocks = [{"contents": [{"type": "json", "data": None}]}]
        result = self._call(blocks)
        assert result == ""

    def test_unknown_block_type_skipped(self):
        blocks = [
            {
                "contents": [
                    {"type": "tool_use", "tool": "search"},
                    {"type": "error", "message": "failed"},
                    {"type": "media", "url": "http://x.com/img.png"},
                    {"type": "text", "text": "kept"},
                ]
            }
        ]
        result = self._call(blocks)
        assert result == "kept"

    def test_non_dict_entry_skipped(self):
        # entries that aren't dicts should be silently skipped
        blocks = [{"contents": ["not a dict", 42, None, {"type": "text", "text": "ok"}]}]
        result = self._call(blocks)
        assert result == "ok"

    def test_non_dict_block_skipped(self):
        # top-level block that isn't a dict
        blocks = ["string block", {"contents": [{"type": "text", "text": "valid"}]}]
        result = self._call(blocks)
        assert result == "valid"

    def test_multiple_blocks_joined_with_double_newline(self):
        blocks = [
            {"contents": [{"type": "text", "text": "first"}]},
            {"contents": [{"type": "text", "text": "second"}]},
        ]
        result = self._call(blocks)
        assert result == "first\n\nsecond"

    def test_multiple_entries_in_same_block_joined(self):
        blocks = [
            {
                "contents": [
                    {"type": "text", "text": "a"},
                    {"type": "text", "text": "b"},
                ]
            }
        ]
        result = self._call(blocks)
        assert result == "a\n\nb"


# ------------------------------------------------------------------ #
#  build_documents_from_messages                                      #
# ------------------------------------------------------------------ #


class TestBuildDocumentsFromMessages:
    def _call(self, messages, *, session_id="s1", flow_id=None, job_id="test-job-id", end_user_id=None):
        from langflow.services.memory_base.document_builders import build_documents_from_messages

        return build_documents_from_messages(
            messages,
            session_id=session_id,
            flow_id=flow_id or str(uuid.uuid4()),
            job_id=job_id,
            end_user_id=end_user_id,
        )

    def test_end_user_id_stamped_when_present(self):
        # Serving plane: the end-user id becomes its own metadata field so cross-session
        # recall can filter on it (the session-id prefix is dropped when filter_by_session off).
        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id, text="hello")
        docs = self._call([msg], flow_id=str(flow_id), end_user_id="alice")
        assert docs[0].metadata["end_user_id"] == "alice"

    def test_no_end_user_id_stamps_no_key(self):
        # Off / editor / anonymous: no key at all, so the retrieval exact-match filter never
        # falsely excludes these chunks (and metadata is byte-for-byte unchanged).
        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id, text="hello")
        docs = self._call([msg], flow_id=str(flow_id))
        assert "end_user_id" not in docs[0].metadata

    def test_content_blocks_contribute_to_doc_text(self):
        flow_id = uuid.uuid4()
        msg = _make_message(
            flow_id=flow_id,
            text="",
            content_blocks=[{"contents": [{"type": "text", "text": "from block"}]}],
        )
        docs = self._call([msg], flow_id=str(flow_id))
        assert len(docs) == 1
        assert "from block" in docs[0].page_content

    def test_text_and_content_blocks_combined(self):
        flow_id = uuid.uuid4()
        msg = _make_message(
            flow_id=flow_id,
            text="msg text",
            content_blocks=[{"contents": [{"type": "text", "text": "block text"}]}],
        )
        docs = self._call([msg], flow_id=str(flow_id))
        assert len(docs) == 1
        assert "msg text" in docs[0].page_content
        assert "block text" in docs[0].page_content

    def test_long_message_split_into_multiple_chunks(self):
        from langflow.services.memory_base.document_builders import MESSAGE_CHUNK_SIZE

        flow_id = uuid.uuid4()
        # Craft text longer than chunk size
        long_text = "x " * (MESSAGE_CHUNK_SIZE + 100)
        msg = _make_message(flow_id=flow_id, text=long_text)
        docs = self._call([msg], flow_id=str(flow_id))
        assert len(docs) > 1

    def test_chunk_index_and_total_chunks_metadata(self):
        from langflow.services.memory_base.document_builders import MESSAGE_CHUNK_SIZE

        flow_id = uuid.uuid4()
        long_text = "word " * (MESSAGE_CHUNK_SIZE // 4)
        msg = _make_message(flow_id=flow_id, text=long_text)
        docs = self._call([msg], flow_id=str(flow_id))
        for i, doc in enumerate(docs):
            assert doc.metadata["chunk_index"] == i
            assert doc.metadata["total_chunks"] == len(docs)

    def test_missing_run_id_stored_as_empty_string(self):
        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id, run_id=None)
        docs = self._call([msg], flow_id=str(flow_id))
        assert docs[0].metadata["run_id"] == ""

    def test_run_id_stored_as_string(self):
        flow_id = uuid.uuid4()
        run_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id, run_id=run_id)
        docs = self._call([msg], flow_id=str(flow_id))
        assert docs[0].metadata["run_id"] == str(run_id)

    def test_missing_timestamp_stored_as_empty_string(self):
        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        # validate_assignment=True on the model prevents setting timestamp=None
        # directly, so bypass Pydantic validation via object.__setattr__.
        object.__setattr__(msg, "timestamp", None)
        docs = self._call([msg], flow_id=str(flow_id))
        assert docs[0].metadata["timestamp"] == ""

    def test_source_metadata_uses_session_id(self):
        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id, session_id="my-session")
        docs = self._call([msg], session_id="my-session", flow_id=str(flow_id))
        assert docs[0].metadata["source"] == "memory_base/my-session"

    def test_job_id_included_in_metadata(self):
        flow_id = uuid.uuid4()
        job_id = str(uuid.uuid4())
        msg = _make_message(flow_id=flow_id)
        docs = self._call([msg], flow_id=str(flow_id), job_id=job_id)
        assert docs[0].metadata["job_id"] == job_id

    def test_job_id_defaults_to_empty_string(self):
        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        docs = self._call([msg], flow_id=str(flow_id), job_id="")
        assert docs[0].metadata["job_id"] == ""

    def test_multiple_messages_produce_separate_docs(self):
        flow_id = uuid.uuid4()
        msgs = [_make_message(flow_id=flow_id, text=f"msg {i}") for i in range(3)]
        docs = self._call(msgs, flow_id=str(flow_id))
        assert len(docs) == 3
        message_ids = [d.metadata["message_id"] for d in docs]
        assert len(set(message_ids)) == 3


class TestAdvanceCursor:
    @pytest.mark.asyncio
    async def test_normal_update(self):
        from langflow.services.database.models.memory_base.model import MemoryBaseSession
        from langflow.services.memory_base.task import _advance_cursor

        mb_id = uuid.uuid4()
        new_cursor = uuid.uuid4()
        task_job_id = uuid.uuid4()

        mbs = MemoryBaseSession(
            id=uuid.uuid4(),
            memory_base_id=mb_id,
            session_id="s1",
            cursor_id=None,
            total_processed=5,
        )

        mock_db = AsyncMock()
        mock_select_result = MagicMock()
        mock_select_result.first = MagicMock(return_value=mbs)
        # First exec = SELECT, second exec = UPDATE MemoryBaseWorkflowRun
        mock_db.exec = AsyncMock(side_effect=[mock_select_result, MagicMock()])

        await _advance_cursor(
            mock_db,
            memory_base_id=mb_id,
            session_id="s1",
            new_cursor_id=new_cursor,
            ingested_count=3,
            task_job_id=task_job_id,
        )

        assert mbs.cursor_id == new_cursor
        assert mbs.total_processed == 8  # 5 + 3
        assert mbs.last_sync_at is not None
        mock_db.add.assert_called_once_with(mbs)
        mock_db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_vanished_session_does_not_raise(self):
        """If MemoryBaseSession is gone, _advance_cursor must log a warning and return."""
        from langflow.services.memory_base.task import _advance_cursor

        mock_db = AsyncMock()
        mock_result = MagicMock()
        mock_result.first = MagicMock(return_value=None)  # session vanished
        mock_db.exec = AsyncMock(return_value=mock_result)

        await _advance_cursor(
            mock_db,
            memory_base_id=uuid.uuid4(),
            session_id="gone",
            new_cursor_id=uuid.uuid4(),
            ingested_count=1,
            task_job_id=uuid.uuid4(),
        )

        mock_db.add.assert_not_called()
        mock_db.commit.assert_not_awaited()


# ------------------------------------------------------------------ #
#  _mark_messages_ingested                                            #
# ------------------------------------------------------------------ #


class TestMarkMessagesIngested:
    @pytest.mark.asyncio
    async def test_executes_bulk_update(self):
        from langflow.services.memory_base.task import _mark_messages_ingested

        flow_id = uuid.uuid4()
        messages = [_make_message(flow_id=flow_id) for _ in range(3)]
        job_id = uuid.uuid4()
        memory_base_id = uuid.uuid4()

        mock_conn = MagicMock()
        mock_conn.dialect.name = "sqlite"

        mock_db = AsyncMock()
        mock_db.exec = AsyncMock()
        mock_db.connection = AsyncMock(return_value=mock_conn)

        await _mark_messages_ingested(mock_db, messages=messages, job_id=job_id, memory_base_id=memory_base_id)

        mock_db.exec.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_update_sets_ingestion_job_id_and_timestamp(self):
        """The INSERT statement must include job_id and ingested_at for each message."""
        from langflow.services.memory_base.task import _mark_messages_ingested

        flow_id = uuid.uuid4()
        messages = [_make_message(flow_id=flow_id)]
        job_id = uuid.uuid4()
        memory_base_id = uuid.uuid4()

        captured_stmt = {}

        mock_conn = MagicMock()
        mock_conn.dialect.name = "sqlite"

        async def capture_exec(stmt):
            captured_stmt["stmt"] = stmt
            return MagicMock()

        mock_db = AsyncMock()
        mock_db.exec = capture_exec
        mock_db.connection = AsyncMock(return_value=mock_conn)

        await _mark_messages_ingested(mock_db, messages=messages, job_id=job_id, memory_base_id=memory_base_id)

        assert "stmt" in captured_stmt, "db.exec was not called"
        stmt = captured_stmt["stmt"]
        # The INSERT statement must reference job_id and ingested_at columns
        stmt_str = str(stmt.compile())
        assert "job_id" in stmt_str
        assert "ingested_at" in stmt_str


# ------------------------------------------------------------------ #
#  TestIngestionLocking — serialization and cursor re-read           #
# ------------------------------------------------------------------ #


class TestIngestionLocking:
    """Tests for the per-session lock, live cursor re-read, and graceful early-exits."""

    _BASE_KWARGS: dict = {
        "session_id": "s1",
        "kb_name": "kb",
        "kb_username": "user",
        "embedding_provider": "OpenAI",
        "embedding_model": "text-embedding-3-small",
    }

    @pytest.mark.asyncio
    async def test_live_cursor_used_not_dispatch_snapshot(self, tmp_path):
        """_fetch_pending_messages must receive the live cursor, not the dispatch-time one."""
        import langflow.services.memory_base.task as task_module

        memory_base_id = uuid.uuid4()
        flow_id = uuid.uuid4()
        dispatch_cursor = uuid.uuid4()  # what was captured at dispatch time
        live_cursor = uuid.uuid4()  # what the DB currently says

        fetch_calls: list = []

        async def _recording_fetch(db, *, flow_id, session_id, cursor_id):  # noqa: ARG001
            fetch_calls.append(cursor_id)
            return []  # empty → early exit; no Chroma setup needed

        task_module._session_ingestion_locks.pop((memory_base_id, "s1"), None)

        with (
            patch(
                "langflow.services.memory_base.task.resolve_local_store_path",
                return_value=tmp_path,
            ),
            patch(
                "langflow.services.memory_base.task._read_live_cursor",
                AsyncMock(return_value=live_cursor),
            ),
            patch(
                "langflow.services.memory_base.task._fetch_pending_messages",
                side_effect=_recording_fetch,
            ),
        ):
            result = await task_module.ingest_memory_task(
                request=task_module.IngestionRequest(
                    memory_base_id=memory_base_id,
                    flow_id=flow_id,
                    **_owner_actor_fields(),
                    cursor_id=dispatch_cursor,
                    task_job_id=uuid.uuid4(),
                    job_service=MagicMock(),
                    **self._BASE_KWARGS,
                ),
            )

        assert result == {"message": "No pending messages", "ingested": 0}
        assert len(fetch_calls) == 1
        assert fetch_calls[0] == live_cursor, (
            f"Expected fetch called with live_cursor={live_cursor!r}, got {fetch_calls[0]!r}"
        )

    @pytest.mark.asyncio
    async def test_lock_released_on_task_exception(self, tmp_path):
        """Lock must be released via finally even when the task raises inside the lock body."""
        import langflow.services.memory_base.task as task_module

        memory_base_id = uuid.uuid4()

        task_module._session_ingestion_locks.pop((memory_base_id, "s1"), None)

        with (
            patch(
                "langflow.services.memory_base.task.resolve_local_store_path",
                return_value=tmp_path,
            ),
            patch(
                "langflow.services.memory_base.task._read_live_cursor",
                AsyncMock(return_value=None),
            ),
            patch(
                "langflow.services.memory_base.task._fetch_pending_messages",
                AsyncMock(side_effect=RuntimeError("DB exploded inside lock")),
            ),
            pytest.raises(RuntimeError, match="DB exploded inside lock"),
        ):
            await task_module.ingest_memory_task(
                request=task_module.IngestionRequest(
                    memory_base_id=memory_base_id,
                    flow_id=uuid.uuid4(),
                    **_owner_actor_fields(),
                    cursor_id=None,
                    task_job_id=uuid.uuid4(),
                    job_service=MagicMock(),
                    **self._BASE_KWARGS,
                ),
            )

        lock = task_module._session_ingestion_locks[(memory_base_id, "s1")]
        assert not lock.locked(), "Lock must be released after exception (finally block must have run)"

    @pytest.mark.asyncio
    async def test_lock_timeout_raises_asyncio_timeout_error(self, tmp_path):
        """When the lock cannot be acquired within the timeout, asyncio.TimeoutError is raised.

        This allows execute_with_status to record JobStatus.TIMED_OUT for an accurate audit trail.
        """
        import langflow.services.memory_base.task as task_module

        memory_base_id = uuid.uuid4()

        task_module._session_ingestion_locks.pop((memory_base_id, "s1"), None)
        # Use the factory so the lock is inserted into the WeakValueDictionary;
        # holding blocking_lock as a strong reference keeps it alive there so the
        # task finds the same lock object and blocks on acquire.
        blocking_lock = task_module._get_or_create_session_lock((memory_base_id, "s1"))
        await blocking_lock.acquire()  # hold it — task will timeout waiting

        try:
            with (
                patch(
                    "langflow.services.memory_base.task.resolve_local_store_path",
                    return_value=tmp_path,
                ),
                patch(
                    "langflow.services.memory_base.task.get_settings_service",
                    return_value=MagicMock(settings=MagicMock(max_ingestion_timeout_secs=0.01)),
                ),
                pytest.raises(asyncio.TimeoutError),
            ):
                await task_module.ingest_memory_task(
                    request=task_module.IngestionRequest(
                        memory_base_id=memory_base_id,
                        flow_id=uuid.uuid4(),
                        **_owner_actor_fields(),
                        cursor_id=None,
                        task_job_id=uuid.uuid4(),
                        job_service=MagicMock(),
                        **self._BASE_KWARGS,
                    ),
                )
        finally:
            blocking_lock.release()

    @pytest.mark.asyncio
    async def test_noop_when_cursor_advanced_by_prior_job(self, tmp_path):
        """If a prior job already advanced the cursor to msg3, fetch from msg3 finds nothing — graceful exit."""
        import langflow.services.memory_base.task as task_module

        memory_base_id = uuid.uuid4()
        msg3_id = uuid.uuid4()

        advance_cursor_mock = AsyncMock()

        task_module._session_ingestion_locks.pop((memory_base_id, "s1"), None)

        with (
            patch(
                "langflow.services.memory_base.task.resolve_local_store_path",
                return_value=tmp_path,
            ),
            patch(
                "langflow.services.memory_base.task._read_live_cursor",
                AsyncMock(return_value=msg3_id),  # prior job advanced to msg3
            ),
            patch(
                "langflow.services.memory_base.task._fetch_pending_messages",
                AsyncMock(return_value=[]),  # nothing after msg3
            ),
            patch(
                "langflow.services.memory_base.task._advance_cursor",
                advance_cursor_mock,
            ),
        ):
            result = await task_module.ingest_memory_task(
                request=task_module.IngestionRequest(
                    memory_base_id=memory_base_id,
                    flow_id=uuid.uuid4(),
                    **_owner_actor_fields(),
                    cursor_id=None,  # dispatch-time snapshot before prior job ran
                    task_job_id=uuid.uuid4(),
                    job_service=MagicMock(),
                    **self._BASE_KWARGS,
                ),
            )

        assert result == {"message": "No pending messages", "ingested": 0}
        advance_cursor_mock.assert_not_awaited()


# ------------------------------------------------------------------ #
#  build_preprocessed_document                                        #
# ------------------------------------------------------------------ #


class TestBuildPreprocessedDocument:
    def _call(
        self,
        output_text: str = "Summary text about the conversation.",
        source_message_ids: list | None = None,
        session_id: str = "s1",
        flow_id: str | None = None,
        job_id: str = "job-1",
        preproc_output_id: str = "preproc-1",
        end_user_id: str | None = None,
    ):
        from langflow.services.memory_base.document_builders import build_preprocessed_document

        return build_preprocessed_document(
            output_text=output_text,
            source_message_ids=source_message_ids or ["id1", "id2"],
            session_id=session_id,
            flow_id=flow_id or str(uuid.uuid4()),
            job_id=job_id,
            preproc_output_id=preproc_output_id,
            end_user_id=end_user_id,
        )

    def test_end_user_id_stamped_when_present(self):
        # Preprocessed chunks are scoped identically to the raw-message path — otherwise they
        # would leak across end users under the filter_by_session off toggle.
        docs = self._call(end_user_id="alice")
        assert docs[0].metadata["end_user_id"] == "alice"

    def test_no_end_user_id_stamps_no_key(self):
        docs = self._call()
        assert "end_user_id" not in docs[0].metadata

    def test_empty_output_text_returns_empty_list(self):
        assert self._call(output_text="") == []

    def test_whitespace_only_output_returns_empty_list(self):
        assert self._call(output_text="   ") == []

    def test_normal_text_returns_documents(self):
        docs = self._call()
        assert len(docs) >= 1

    def test_preprocessed_flag_true_in_metadata(self):
        docs = self._call()
        assert docs[0].metadata["preprocessed"] is True

    def test_preproc_output_id_in_metadata(self):
        docs = self._call(preproc_output_id="abc-123")
        assert docs[0].metadata["preproc_output_id"] == "abc-123"

    def test_source_message_ids_comma_joined_in_metadata(self):
        docs = self._call(source_message_ids=["id1", "id2"])
        assert docs[0].metadata["source_message_ids"] == "id1,id2"

    def test_single_source_id_not_mangled(self):
        docs = self._call(source_message_ids=["only-id"])
        assert docs[0].metadata["source_message_ids"] == "only-id"

    def test_session_id_in_metadata(self):
        docs = self._call(session_id="my-session")
        assert docs[0].metadata["session_id"] == "my-session"

    def test_source_is_memory_base_session(self):
        docs = self._call(session_id="my-sess")
        assert docs[0].metadata["source"] == "memory_base/my-sess"

    def test_job_id_in_metadata(self):
        docs = self._call(job_id="job-xyz")
        assert docs[0].metadata["job_id"] == "job-xyz"

    def test_sender_is_machine(self):
        docs = self._call()
        assert docs[0].metadata["sender"] == "Machine"

    def test_sender_name_is_preprocessor(self):
        docs = self._call()
        assert docs[0].metadata["sender_name"] == "Preprocessor"

    def test_long_text_produces_multiple_chunks(self):
        from langflow.services.memory_base.document_builders import MESSAGE_CHUNK_SIZE

        long_text = "word " * (MESSAGE_CHUNK_SIZE + 100)
        docs = self._call(output_text=long_text)
        assert len(docs) > 1

    def test_chunk_index_and_total_chunks_correct_for_multi_chunk(self):
        from langflow.services.memory_base.document_builders import MESSAGE_CHUNK_SIZE

        long_text = "word " * (MESSAGE_CHUNK_SIZE + 100)
        docs = self._call(output_text=long_text)
        for i, doc in enumerate(docs):
            assert doc.metadata["chunk_index"] == i
            assert doc.metadata["total_chunks"] == len(docs)

    def test_flow_id_in_metadata(self):
        flow_id = str(uuid.uuid4())
        docs = self._call(flow_id=flow_id)
        assert docs[0].metadata["flow_id"] == flow_id

    def test_timestamp_and_run_id_are_empty_strings(self):
        docs = self._call()
        assert docs[0].metadata["timestamp"] == ""
        assert docs[0].metadata["run_id"] == ""


# ------------------------------------------------------------------ #
#  ingest_memory_task — preprocessing path                           #
# ------------------------------------------------------------------ #


class TestIngestMemoryTaskPreprocessing:
    """Tests for the preprocessing=True branch of ingest_memory_task."""

    def _make_request(self, flow_id, memory_base_id=None, **kwargs):
        from langflow.services.memory_base.task import IngestionRequest

        defaults = {
            "memory_base_id": memory_base_id or uuid.uuid4(),
            "session_id": "s1",
            "flow_id": flow_id,
            "kb_name": "kb",
            "kb_username": "user",
            **_owner_actor_fields(),
            "embedding_provider": "OpenAI",
            "embedding_model": "text-embedding-3-small",
            "cursor_id": None,
            "task_job_id": uuid.uuid4(),
            "job_service": MagicMock(),
            "preprocessing": True,
            "preproc_model": "gpt-4o-mini",
            "preproc_instructions": "Summarize.",
            "preproc_kill_phrase": "NO_INGEST",
        }
        defaults.update(kwargs)
        return IngestionRequest(**defaults)

    def _make_preproc_row_mock(self, source_ids=None, output_text="Cached LLM output"):
        row = MagicMock()
        row.id = uuid.uuid4()
        row.source_message_ids = source_ids or []
        row.output_text = output_text
        row.status = "processed"
        return row

    @pytest.mark.asyncio
    async def test_kill_phrase_result_skips_chroma_write(self, tmp_path):
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        kill_result = PreprocessingResult(status="skipped", output_text="", raw_response="NO_INGEST")

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task.run_preprocessing", AsyncMock(return_value=kill_result)),
            patch("langflow.services.memory_base.task._insert_preproc_row", AsyncMock(return_value=MagicMock())),
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
        ):
            result = await ingest_memory_task(request=self._make_request(flow_id))

        assert result == {"message": "Skipped by kill phrase", "ingested": 0, "skipped": True}

    @pytest.mark.asyncio
    async def test_kill_phrase_inserts_skipped_preproc_row(self, tmp_path):
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        kill_result = PreprocessingResult(status="skipped", output_text="", raw_response="NO_INGEST")
        insert_mock = AsyncMock(return_value=MagicMock())

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task.run_preprocessing", AsyncMock(return_value=kill_result)),
            patch("langflow.services.memory_base.task._insert_preproc_row", insert_mock),
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        insert_mock.assert_awaited_once()
        call_kwargs = insert_mock.call_args.kwargs
        assert call_kwargs["status"] == "skipped"
        assert call_kwargs["output_text"] is None

    @pytest.mark.asyncio
    async def test_kill_phrase_does_not_open_chroma(self, tmp_path):
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        kill_result = PreprocessingResult(status="skipped", output_text="", raw_response="NO_INGEST")
        create_backend_mock = MagicMock()

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task.run_preprocessing", AsyncMock(return_value=kill_result)),
            patch("langflow.services.memory_base.task._insert_preproc_row", AsyncMock(return_value=MagicMock())),
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
            patch(
                "langflow.services.memory_base.task.backend_for_name",
                create_backend_mock,
            ),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        create_backend_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_kill_phrase_does_not_call_build_preprocessed_document(self, tmp_path):
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        kill_result = PreprocessingResult(status="skipped", output_text="", raw_response="NO_INGEST")
        build_doc_mock = MagicMock(return_value=[MagicMock()])

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task.run_preprocessing", AsyncMock(return_value=kill_result)),
            patch("langflow.services.memory_base.task._insert_preproc_row", AsyncMock(return_value=MagicMock())),
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
            patch("langflow.services.memory_base.task.build_preprocessed_document", build_doc_mock),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        build_doc_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_kill_phrase_does_not_call_update_preproc_row_status(self, tmp_path):
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        kill_result = PreprocessingResult(status="skipped", output_text="", raw_response="NO_INGEST")
        update_mock = AsyncMock()

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task.run_preprocessing", AsyncMock(return_value=kill_result)),
            patch("langflow.services.memory_base.task._insert_preproc_row", AsyncMock(return_value=MagicMock())),
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
            patch("langflow.services.memory_base.task._update_preproc_row_status", update_mock),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        update_mock.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_kill_phrase_marks_messages_ingested(self, tmp_path):
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        kill_result = PreprocessingResult(status="skipped", output_text="", raw_response="NO_INGEST")
        mark_mock = AsyncMock()

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task.run_preprocessing", AsyncMock(return_value=kill_result)),
            patch("langflow.services.memory_base.task._insert_preproc_row", AsyncMock(return_value=MagicMock())),
            patch("langflow.services.memory_base.task._mark_messages_ingested", mark_mock),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        mark_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_kill_phrase_advances_cursor(self, tmp_path):
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        kill_result = PreprocessingResult(status="skipped", output_text="", raw_response="NO_INGEST")
        advance_mock = AsyncMock()

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task.run_preprocessing", AsyncMock(return_value=kill_result)),
            patch("langflow.services.memory_base.task._insert_preproc_row", AsyncMock(return_value=MagicMock())),
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", advance_mock),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        advance_mock.assert_awaited_once()
        assert advance_mock.call_args.kwargs["new_cursor_id"] == msg.id

    @pytest.mark.asyncio
    async def test_normal_result_ingests_to_chroma(self, tmp_path):
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        ok_result = PreprocessingResult(status="ingested", output_text="Summary.", raw_response="Summary.")
        preproc_row = self._make_preproc_row_mock()

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task.run_preprocessing", AsyncMock(return_value=ok_result)),
            patch("langflow.services.memory_base.task._insert_preproc_row", AsyncMock(return_value=preproc_row)),
            patch("langflow.services.memory_base.task.build_preprocessed_document", return_value=[MagicMock()]),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.is_job_cancelled",
                AsyncMock(return_value=False),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.build_embeddings",
                AsyncMock(return_value=MagicMock()),
            ),
            patch(
                "langflow.services.memory_base.task.resolve_backend_selection",
                AsyncMock(return_value=("chroma", {})),
            ),
            patch(
                "langflow.services.memory_base.task.backend_for_name",
                return_value=AsyncMock(),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.write_documents_to_backend",
                AsyncMock(return_value=DocumentWriteResult(processed=1, created=1)),
            ),
            patch("langflow.services.memory_base.task.sync_kb_stats_to_record", AsyncMock()),
            patch("langflow.services.memory_base.task._update_preproc_row_status", AsyncMock()),
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
        ):
            result = await ingest_memory_task(request=self._make_request(flow_id))

        assert result == {"message": "Success", "ingested": 1}

    @pytest.mark.asyncio
    async def test_normal_result_inserts_processed_preproc_row(self, tmp_path):
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        ok_result = PreprocessingResult(status="ingested", output_text="Summary.", raw_response="Summary.")
        preproc_row = self._make_preproc_row_mock()
        insert_mock = AsyncMock(return_value=preproc_row)

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task.run_preprocessing", AsyncMock(return_value=ok_result)),
            patch("langflow.services.memory_base.task._insert_preproc_row", insert_mock),
            patch("langflow.services.memory_base.task.build_preprocessed_document", return_value=[MagicMock()]),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.is_job_cancelled",
                AsyncMock(return_value=False),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.build_embeddings",
                AsyncMock(return_value=MagicMock()),
            ),
            patch(
                "langflow.services.memory_base.task.resolve_backend_selection",
                AsyncMock(return_value=("chroma", {})),
            ),
            patch(
                "langflow.services.memory_base.task.backend_for_name",
                return_value=AsyncMock(),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.write_documents_to_backend",
                AsyncMock(return_value=DocumentWriteResult(processed=1, created=1)),
            ),
            patch("langflow.services.memory_base.task.sync_kb_stats_to_record", AsyncMock()),
            patch("langflow.services.memory_base.task._update_preproc_row_status", AsyncMock()),
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        insert_mock.assert_awaited_once()
        assert insert_mock.call_args.kwargs["status"] == "processed"

    @pytest.mark.asyncio
    async def test_normal_result_flips_row_to_ingested_after_chroma_write(self, tmp_path):
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        ok_result = PreprocessingResult(status="ingested", output_text="Summary.", raw_response="Summary.")
        preproc_row = self._make_preproc_row_mock()
        update_mock = AsyncMock()

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task.run_preprocessing", AsyncMock(return_value=ok_result)),
            patch("langflow.services.memory_base.task._insert_preproc_row", AsyncMock(return_value=preproc_row)),
            patch("langflow.services.memory_base.task.build_preprocessed_document", return_value=[MagicMock()]),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.is_job_cancelled",
                AsyncMock(return_value=False),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.build_embeddings",
                AsyncMock(return_value=MagicMock()),
            ),
            patch(
                "langflow.services.memory_base.task.resolve_backend_selection",
                AsyncMock(return_value=("chroma", {})),
            ),
            patch(
                "langflow.services.memory_base.task.backend_for_name",
                return_value=AsyncMock(),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.write_documents_to_backend",
                AsyncMock(return_value=DocumentWriteResult(processed=1, created=1)),
            ),
            patch("langflow.services.memory_base.task.sync_kb_stats_to_record", AsyncMock()),
            patch("langflow.services.memory_base.task._update_preproc_row_status", update_mock),
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        update_mock.assert_awaited_once()
        assert update_mock.call_args.kwargs["status"] == "ingested"

    @pytest.mark.asyncio
    async def test_normal_result_calls_build_preprocessed_document_with_source_ids(self, tmp_path):
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        ok_result = PreprocessingResult(status="ingested", output_text="Summary.", raw_response="Summary.")
        preproc_row = self._make_preproc_row_mock()
        build_doc_mock = MagicMock(return_value=[MagicMock()])

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task.run_preprocessing", AsyncMock(return_value=ok_result)),
            patch("langflow.services.memory_base.task._insert_preproc_row", AsyncMock(return_value=preproc_row)),
            patch("langflow.services.memory_base.task.build_preprocessed_document", build_doc_mock),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.is_job_cancelled",
                AsyncMock(return_value=False),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.build_embeddings",
                AsyncMock(return_value=MagicMock()),
            ),
            patch(
                "langflow.services.memory_base.task.resolve_backend_selection",
                AsyncMock(return_value=("chroma", {})),
            ),
            patch(
                "langflow.services.memory_base.task.backend_for_name",
                return_value=AsyncMock(),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.write_documents_to_backend",
                AsyncMock(return_value=DocumentWriteResult(processed=1, created=1)),
            ),
            patch("langflow.services.memory_base.task.sync_kb_stats_to_record", AsyncMock()),
            patch("langflow.services.memory_base.task._update_preproc_row_status", AsyncMock()),
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        build_doc_mock.assert_called_once()
        call_kwargs = build_doc_mock.call_args.kwargs
        assert str(msg.id) in call_kwargs["source_message_ids"]

    @pytest.mark.asyncio
    async def test_missing_preproc_model_raises_runtime_error(self, tmp_path):
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=None)),
            pytest.raises(RuntimeError, match="preproc_model is not set"),
        ):
            await ingest_memory_task(request=self._make_request(flow_id, preproc_model=None))

    @pytest.mark.asyncio
    async def test_resume_path_skips_llm_call(self, tmp_path):
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        preproc_row = self._make_preproc_row_mock(source_ids=[str(msg.id)])
        run_preproc_mock = AsyncMock(
            return_value=PreprocessingResult(status="ingested", output_text="Cached.", raw_response="Cached.")
        )

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=preproc_row)),
            patch("langflow.services.memory_base.task.run_preprocessing", run_preproc_mock),
            patch("langflow.services.memory_base.task.build_preprocessed_document", return_value=[MagicMock()]),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.is_job_cancelled",
                AsyncMock(return_value=False),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.build_embeddings",
                AsyncMock(return_value=MagicMock()),
            ),
            patch(
                "langflow.services.memory_base.task.resolve_backend_selection",
                AsyncMock(return_value=("chroma", {})),
            ),
            patch(
                "langflow.services.memory_base.task.backend_for_name",
                return_value=AsyncMock(),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.write_documents_to_backend",
                AsyncMock(return_value=DocumentWriteResult(processed=1, created=1)),
            ),
            patch("langflow.services.memory_base.task.sync_kb_stats_to_record", AsyncMock()),
            patch("langflow.services.memory_base.task._update_preproc_row_status", AsyncMock()),
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        run_preproc_mock.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_resume_does_not_call_insert_preproc_row(self, tmp_path):
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        preproc_row = self._make_preproc_row_mock(source_ids=[str(msg.id)])
        insert_mock = AsyncMock()

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=preproc_row)),
            patch("langflow.services.memory_base.task._insert_preproc_row", insert_mock),
            patch("langflow.services.memory_base.task.build_preprocessed_document", return_value=[MagicMock()]),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.is_job_cancelled",
                AsyncMock(return_value=False),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.build_embeddings",
                AsyncMock(return_value=MagicMock()),
            ),
            patch(
                "langflow.services.memory_base.task.resolve_backend_selection",
                AsyncMock(return_value=("chroma", {})),
            ),
            patch(
                "langflow.services.memory_base.task.backend_for_name",
                return_value=AsyncMock(),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.write_documents_to_backend",
                AsyncMock(return_value=DocumentWriteResult(processed=1, created=1)),
            ),
            patch("langflow.services.memory_base.task.sync_kb_stats_to_record", AsyncMock()),
            patch("langflow.services.memory_base.task._update_preproc_row_status", AsyncMock()),
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        insert_mock.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_resume_path_restricts_batch_to_source_ids(self, tmp_path):
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg1 = _make_message(flow_id=flow_id, text="first")
        msg2 = _make_message(flow_id=flow_id, text="second")
        preproc_row = self._make_preproc_row_mock(source_ids=[str(msg1.id)], output_text="Cached.")
        build_doc_mock = MagicMock(return_value=[MagicMock()])

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg1, msg2])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=preproc_row)),
            patch("langflow.services.memory_base.task.build_preprocessed_document", build_doc_mock),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.is_job_cancelled",
                AsyncMock(return_value=False),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.build_embeddings",
                AsyncMock(return_value=MagicMock()),
            ),
            patch(
                "langflow.services.memory_base.task.resolve_backend_selection",
                AsyncMock(return_value=("chroma", {})),
            ),
            patch(
                "langflow.services.memory_base.task.backend_for_name",
                return_value=AsyncMock(),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.write_documents_to_backend",
                AsyncMock(return_value=DocumentWriteResult(processed=1, created=1)),
            ),
            patch("langflow.services.memory_base.task.sync_kb_stats_to_record", AsyncMock()),
            patch("langflow.services.memory_base.task._update_preproc_row_status", AsyncMock()),
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        build_doc_mock.assert_called_once()
        call_ids = build_doc_mock.call_args.kwargs["source_message_ids"]
        assert str(msg1.id) in call_ids
        assert str(msg2.id) not in call_ids

    @pytest.mark.asyncio
    async def test_resume_path_vanished_messages_returns_early(self, tmp_path):
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        preproc_row = self._make_preproc_row_mock(source_ids=["ghost-id-1", "ghost-id-2"])

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=preproc_row)),
            patch("langflow.services.memory_base.task._update_preproc_row_status", AsyncMock()),
        ):
            result = await ingest_memory_task(request=self._make_request(flow_id))

        assert result == {"message": "Preprocessing source messages missing", "ingested": 0}

    @pytest.mark.asyncio
    async def test_resume_path_vanished_updates_row_to_skipped(self, tmp_path):
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        preproc_row = self._make_preproc_row_mock(source_ids=["ghost-id-1"])
        update_mock = AsyncMock()

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=preproc_row)),
            patch("langflow.services.memory_base.task._update_preproc_row_status", update_mock),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        update_mock.assert_awaited_once()
        call_kwargs = update_mock.call_args.kwargs
        assert call_kwargs["status"] == "skipped"
        assert call_kwargs["clear_output"] is True

    @pytest.mark.asyncio
    async def test_preprocessing_empty_document_output_returns_early(self, tmp_path):
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        ok_result = PreprocessingResult(status="ingested", output_text="", raw_response="")
        preproc_row = self._make_preproc_row_mock()

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task.run_preprocessing", AsyncMock(return_value=ok_result)),
            patch("langflow.services.memory_base.task._insert_preproc_row", AsyncMock(return_value=preproc_row)),
            patch("langflow.services.memory_base.task.build_preprocessed_document", return_value=[]),
        ):
            result = await ingest_memory_task(request=self._make_request(flow_id))

        assert result == {"message": "No non-empty messages to ingest", "ingested": 0}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reply", ["", "  \n\n "])
    async def test_blank_model_reply_raises_instead_of_being_stored(self, reply):
        from langflow.services.memory_base.preprocessing import run_preprocessing
        from lfx.schema.message import Message

        with (
            patch("langflow.services.memory_base.preprocessing.infer_llm_provider", return_value="OpenAI"),
            patch("langflow.services.memory_base.preprocessing.get_api_key_for_provider", return_value="k"),
            patch("langflow.services.memory_base.preprocessing.LanguageModelComponent") as component,
        ):
            component.return_value.text_response = AsyncMock(return_value=Message(text=reply))
            with pytest.raises(ValueError, match="empty response"):
                await run_preprocessing(
                    messages=[_make_message()],
                    preproc_model="gpt-4o-mini",
                    preproc_instructions=None,
                    kill_phrase="NO_INGEST",
                    user_id=uuid.uuid4(),
                    provider_policy=MagicMock(),
                )

    @pytest.mark.asyncio
    async def test_blank_pending_row_is_retired_and_preprocessing_runs_again(self, tmp_path):
        """A blank ``processed`` row must not be reused by every later run."""
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        stuck_row = self._make_preproc_row_mock(source_ids=[str(msg.id)], output_text="\n")
        rerun = AsyncMock(return_value=PreprocessingResult(status="skipped", output_text="", raw_response="NO_INGEST"))
        update, advance = AsyncMock(), AsyncMock()

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=stuck_row)),
            patch("langflow.services.memory_base.task.run_preprocessing", rerun),
            patch("langflow.services.memory_base.task._update_preproc_row_status", update),
            patch("langflow.services.memory_base.task._insert_preproc_row", AsyncMock()),
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", advance),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        rerun.assert_awaited_once()
        assert update.call_args.kwargs["status"] == "skipped"
        assert advance.call_args.kwargs["new_cursor_id"] == msg.id

    @pytest.mark.asyncio
    async def test_preprocessing_job_cancelled_before_chroma(self, tmp_path):
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        ok_result = PreprocessingResult(status="ingested", output_text="Summary.", raw_response="Summary.")
        preproc_row = self._make_preproc_row_mock()
        create_backend_mock = MagicMock()

        with (
            pytest.raises(asyncio.CancelledError, match="LANGFLOW_USER_CANCELLED"),
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task.run_preprocessing", AsyncMock(return_value=ok_result)),
            patch("langflow.services.memory_base.task._insert_preproc_row", AsyncMock(return_value=preproc_row)),
            patch("langflow.services.memory_base.task.build_preprocessed_document", return_value=[MagicMock()]),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.is_job_cancelled",
                AsyncMock(return_value=True),
            ),
            patch(
                "langflow.services.memory_base.task.backend_for_name",
                create_backend_mock,
            ),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        create_backend_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_preprocessing_chroma_write_failure_raises_and_cleans_up(self, tmp_path):
        from langflow.services.memory_base.preprocessing import PreprocessingResult
        from langflow.services.memory_base.task import ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id)
        ok_result = PreprocessingResult(status="ingested", output_text="Summary.", raw_response="Summary.")
        preproc_row = self._make_preproc_row_mock()
        cleanup_mock = AsyncMock()

        with (
            patch("langflow.services.memory_base.task.resolve_local_store_path", return_value=tmp_path),
            patch("langflow.services.memory_base.task._acquire_session_lock", AsyncMock(return_value=asyncio.Lock())),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task._fetch_pending_messages", AsyncMock(return_value=[msg])),
            patch("langflow.services.memory_base.task._get_pending_preproc_row", AsyncMock(return_value=None)),
            patch("langflow.services.memory_base.task.run_preprocessing", AsyncMock(return_value=ok_result)),
            patch("langflow.services.memory_base.task._insert_preproc_row", AsyncMock(return_value=preproc_row)),
            patch("langflow.services.memory_base.task.build_preprocessed_document", return_value=[MagicMock()]),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.is_job_cancelled",
                AsyncMock(return_value=False),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.build_embeddings",
                AsyncMock(return_value=MagicMock()),
            ),
            patch(
                "langflow.services.memory_base.task.resolve_backend_selection",
                AsyncMock(return_value=("chroma", {})),
            ),
            patch(
                "langflow.services.memory_base.task.backend_for_name",
                return_value=AsyncMock(),
            ),
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.write_documents_to_backend",
                AsyncMock(side_effect=RuntimeError("Chroma write failed")),
            ),
            patch("langflow.services.memory_base.task.KBIngestionHelper.cleanup_chroma_chunks_by_job", cleanup_mock),
            pytest.raises(RuntimeError, match="Chroma write failed"),
        ):
            await ingest_memory_task(request=self._make_request(flow_id))

        cleanup_mock.assert_awaited_once()


# ------------------------------------------------------------------ #
#  Preprocessing DB helpers                                           #
# ------------------------------------------------------------------ #


class TestPreprocessingHelpers:
    """Tests for _get_pending_preproc_row, _insert_preproc_row, _update_preproc_row_status."""

    def _make_preproc_row(
        self,
        *,
        status: str = "processed",
        output_text: str | None = "some text",
        source_ids: list | None = None,
    ):
        from langflow.services.database.models.memory_base.model import MemoryBasePreprocessingOutput

        return MemoryBasePreprocessingOutput(
            memory_base_id=uuid.uuid4(),
            session_id="sess-1",
            status=status,
            output_text=output_text,
            source_message_ids=source_ids or [],
            model_used="gpt-4o-mini",
        )

    # ---- _get_pending_preproc_row ----

    @pytest.mark.asyncio
    async def test_get_pending_preproc_row_returns_none_when_no_rows(self):
        from langflow.services.memory_base.task import _get_pending_preproc_row

        mock_result = MagicMock()
        mock_result.first = MagicMock(return_value=None)
        mock_db = AsyncMock()
        mock_db.exec = AsyncMock(return_value=mock_result)

        result = await _get_pending_preproc_row(mock_db, uuid.uuid4(), "sess-1")
        assert result is None

    @pytest.mark.asyncio
    async def test_get_pending_preproc_row_returns_row_when_present(self):
        from langflow.services.memory_base.task import _get_pending_preproc_row

        row = self._make_preproc_row()
        mock_result = MagicMock()
        mock_result.first = MagicMock(return_value=row)
        mock_db = AsyncMock()
        mock_db.exec = AsyncMock(return_value=mock_result)

        result = await _get_pending_preproc_row(mock_db, row.memory_base_id, "sess-1")
        assert result is row
        assert result.status == "processed"

    # ---- _insert_preproc_row ----

    @pytest.mark.asyncio
    async def test_insert_preproc_row_calls_add_commit_refresh(self):
        from langflow.services.memory_base.task import _insert_preproc_row

        mock_db = AsyncMock()
        await _insert_preproc_row(
            mock_db,
            memory_base_id=uuid.uuid4(),
            session_id="s1",
            job_id=uuid.uuid4(),
            status="processed",
            output_text="Summary",
            source_message_ids=["id1", "id2"],
            model_used="gpt-4o-mini",
        )

        mock_db.add.assert_called_once()
        mock_db.commit.assert_awaited_once()
        mock_db.refresh.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_insert_preproc_row_returns_row_with_correct_status_and_memory_base_id(self):
        from langflow.services.database.models.memory_base.model import MemoryBasePreprocessingOutput
        from langflow.services.memory_base.task import _insert_preproc_row

        mock_db = AsyncMock()
        mb_id = uuid.uuid4()
        result = await _insert_preproc_row(
            mock_db,
            memory_base_id=mb_id,
            session_id="s1",
            job_id=uuid.uuid4(),
            status="skipped",
            output_text=None,
            source_message_ids=["id1"],
            model_used="gpt-4",
        )

        assert isinstance(result, MemoryBasePreprocessingOutput)
        assert result.status == "skipped"
        assert result.memory_base_id == mb_id
        assert result.output_text is None

    @pytest.mark.asyncio
    async def test_insert_preproc_row_stores_source_message_ids(self):
        from langflow.services.memory_base.task import _insert_preproc_row

        mock_db = AsyncMock()
        ids = ["aaa", "bbb", "ccc"]
        result = await _insert_preproc_row(
            mock_db,
            memory_base_id=uuid.uuid4(),
            session_id="s1",
            job_id=uuid.uuid4(),
            status="processed",
            output_text="ok",
            source_message_ids=ids,
            model_used="gpt-4",
        )

        assert result.source_message_ids == ids

    # ---- _update_preproc_row_status ----

    @pytest.mark.asyncio
    async def test_update_preproc_row_status_sets_status(self):
        from langflow.services.memory_base.task import _update_preproc_row_status

        row = self._make_preproc_row(status="processed")
        mock_db = MagicMock()
        await _update_preproc_row_status(mock_db, row, status="ingested", task_job_id=uuid.uuid4())
        assert row.status == "ingested"

    @pytest.mark.asyncio
    async def test_update_preproc_row_status_updates_job_id(self):
        from langflow.services.memory_base.task import _update_preproc_row_status

        row = self._make_preproc_row()
        new_job_id = uuid.uuid4()
        mock_db = MagicMock()
        await _update_preproc_row_status(mock_db, row, status="ingested", task_job_id=new_job_id)
        assert row.job_id == new_job_id

    @pytest.mark.asyncio
    async def test_update_preproc_row_status_clear_output_false_preserves_text(self):
        from langflow.services.memory_base.task import _update_preproc_row_status

        row = self._make_preproc_row(output_text="important text")
        mock_db = MagicMock()
        await _update_preproc_row_status(mock_db, row, status="ingested", task_job_id=uuid.uuid4(), clear_output=False)
        assert row.output_text == "important text"

    @pytest.mark.asyncio
    async def test_update_preproc_row_status_clear_output_true_nullifies_text(self):
        from langflow.services.memory_base.task import _update_preproc_row_status

        row = self._make_preproc_row(output_text="some text")
        mock_db = MagicMock()
        await _update_preproc_row_status(mock_db, row, status="skipped", task_job_id=uuid.uuid4(), clear_output=True)
        assert row.output_text is None

    @pytest.mark.asyncio
    async def test_update_preproc_row_status_calls_db_add(self):
        from langflow.services.memory_base.task import _update_preproc_row_status

        row = self._make_preproc_row()
        mock_db = MagicMock()
        await _update_preproc_row_status(mock_db, row, status="ingested", task_job_id=uuid.uuid4())
        mock_db.add.assert_called_once_with(row)

    @pytest.mark.asyncio
    async def test_update_preproc_row_status_updates_updated_at_timestamp(self):
        from datetime import datetime, timezone

        from langflow.services.memory_base.task import _update_preproc_row_status

        old_time = datetime(2020, 1, 1, tzinfo=timezone.utc)
        row = self._make_preproc_row()
        row.updated_at = old_time
        mock_db = MagicMock()
        await _update_preproc_row_status(mock_db, row, status="ingested", task_job_id=uuid.uuid4())
        assert row.updated_at > old_time


# ------------------------------------------------------------------ #
#  _fetch_pending_messages — error-message filtering                  #
# ------------------------------------------------------------------ #


class TestFetchPendingMessagesFiltersErrors:
    """Regression: component error/exception messages must never be ingested.

    See bug report: "[Memory Base] Error messages from components are indexed as
    valid chunks in Chroma".  The fetch must skip messages where ``error=True``
    or ``category='error'`` so failure output (e.g. an embedder API error) is
    never embedded as legitimate conversation context.
    """

    @staticmethod
    def _engine():
        from sqlalchemy.ext.asyncio import create_async_engine
        from sqlmodel.pool import StaticPool

        return create_async_engine(
            "sqlite+aiosqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

    @pytest.mark.asyncio
    async def test_excludes_messages_with_error_flag_or_error_category(self):
        from langflow.services.database.models.message.model import MessageTable
        from langflow.services.memory_base.task import _fetch_pending_messages
        from sqlmodel import SQLModel
        from sqlmodel.ext.asyncio.session import AsyncSession

        engine = self._engine()
        try:
            async with engine.begin() as conn:
                await conn.run_sync(SQLModel.metadata.create_all)

            flow_id = uuid.uuid4()
            session_id = "sess-error-filter"
            base_ts = datetime.now(timezone.utc)

            good_user = MessageTable(
                id=uuid.uuid4(),
                sender="User",
                sender_name="User",
                session_id=session_id,
                text="What is the weather?",
                flow_id=flow_id,
                timestamp=base_ts,
                error=False,
                category="message",
            )
            error_flag_only = MessageTable(
                id=uuid.uuid4(),
                sender="Knowledge Base",
                sender_name="Knowledge Base",
                session_id=session_id,
                text="[Knowledge Base] Error embedding content (INVALID_ARGUMENT): 400.",
                flow_id=flow_id,
                timestamp=base_ts.replace(microsecond=base_ts.microsecond + 1),
                error=True,
                category="message",  # category may not always be "error"
            )
            error_category = MessageTable(
                id=uuid.uuid4(),
                sender="Knowledge Base",
                sender_name="Knowledge Base",
                session_id=session_id,
                text="EmbedContentRequest.content contains an empty Part.",
                flow_id=flow_id,
                timestamp=base_ts.replace(microsecond=base_ts.microsecond + 2),
                error=False,  # legacy rows may have error=False but category="error"
                category="error",
            )
            good_ai = MessageTable(
                id=uuid.uuid4(),
                sender="Machine",
                sender_name="AI",
                session_id=session_id,
                text="The weather is sunny.",
                flow_id=flow_id,
                timestamp=base_ts.replace(microsecond=base_ts.microsecond + 3),
                error=False,
                category="message",
            )

            async with AsyncSession(engine, expire_on_commit=False) as db:
                db.add_all([good_user, error_flag_only, error_category, good_ai])
                await db.commit()

                fetched = await _fetch_pending_messages(
                    db,
                    flow_id=flow_id,
                    session_id=session_id,
                    cursor_id=None,
                )

            fetched_ids = {m.id for m in fetched}
            assert good_user.id in fetched_ids
            assert good_ai.id in fetched_ids
            assert error_flag_only.id not in fetched_ids, "error=True message must be filtered"
            assert error_category.id not in fetched_ids, "category='error' message must be filtered"
        finally:
            await engine.dispose()

    @pytest.mark.asyncio
    async def test_other_session_or_flow_messages_still_excluded_even_when_error(self):
        """Sanity check: error filter does not accidentally pull in cross-session rows."""
        from langflow.services.database.models.message.model import MessageTable
        from langflow.services.memory_base.task import _fetch_pending_messages
        from sqlmodel import SQLModel
        from sqlmodel.ext.asyncio.session import AsyncSession

        engine = self._engine()
        try:
            async with engine.begin() as conn:
                await conn.run_sync(SQLModel.metadata.create_all)

            flow_id = uuid.uuid4()
            other_flow_id = uuid.uuid4()
            session_id = "sess-A"
            other_session_id = "sess-B"
            ts = datetime.now(timezone.utc)

            # Good message in *another* session — must not be returned.
            other_session_msg = MessageTable(
                id=uuid.uuid4(),
                sender="User",
                sender_name="User",
                session_id=other_session_id,
                text="cross-session leak attempt",
                flow_id=flow_id,
                timestamp=ts,
                error=False,
                category="message",
            )
            # Good message in another flow — must not be returned either.
            other_flow_msg = MessageTable(
                id=uuid.uuid4(),
                sender="User",
                sender_name="User",
                session_id=session_id,
                text="cross-flow leak attempt",
                flow_id=other_flow_id,
                timestamp=ts,
                error=False,
                category="message",
            )
            good = MessageTable(
                id=uuid.uuid4(),
                sender="User",
                sender_name="User",
                session_id=session_id,
                text="kept",
                flow_id=flow_id,
                timestamp=ts.replace(microsecond=ts.microsecond + 1),
                error=False,
                category="message",
            )

            async with AsyncSession(engine, expire_on_commit=False) as db:
                db.add_all([other_session_msg, other_flow_msg, good])
                await db.commit()

                fetched = await _fetch_pending_messages(
                    db,
                    flow_id=flow_id,
                    session_id=session_id,
                    cursor_id=None,
                )

            fetched_ids = {m.id for m in fetched}
            assert fetched_ids == {good.id}
        finally:
            await engine.dispose()
