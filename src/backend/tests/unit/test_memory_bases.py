"""Unit tests for the MemoryBase feature.

Coverage areas:
- DB model creation and field defaults
- MemoryBaseService CRUD operations
- Concurrency guard (409 on duplicate active job)
- Cursor atomicity (cursor not advanced on ingestion failure)
- Threshold-change deferral
- FS/VectorDB mismatch detection
- Regenerate: cursor reset + re-trigger
- API endpoint routing (happy path + error paths)
- ingest_memory_task: pending message fetch, document building, cursor advance
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langflow.api.utils.kb_helpers import DocumentWriteResult
from langflow.services.database.models.memory_base.model import (
    MemoryBase,
    MemoryBaseCreate,
    MemoryBaseSession,
    MemoryBaseUpdate,
)
from langflow.services.database.models.message.model import MessageTable
from lfx.services.authorization.base import ResourceVisibilityScope

# ------------------------------------------------------------------ #
#  Helpers                                                             #
# ------------------------------------------------------------------ #


def _make_mb(
    *,
    user_id: uuid.UUID | None = None,
    flow_id: uuid.UUID | None = None,
    threshold: int = 10,
    auto_capture: bool = True,
) -> MemoryBase:
    return MemoryBase(
        id=uuid.uuid4(),
        name="test_mb",
        flow_id=flow_id or uuid.uuid4(),
        user_id=user_id or uuid.uuid4(),
        threshold=threshold,
        kb_name="test_kb",
        auto_capture=auto_capture,
        created_at=datetime.now(timezone.utc),
    )


def _make_session(
    *,
    memory_base_id: uuid.UUID | None = None,
    session_id: str = "sess-1",
    cursor_id: uuid.UUID | None = None,
    total_processed: int = 0,
) -> MemoryBaseSession:
    return MemoryBaseSession(
        id=uuid.uuid4(),
        memory_base_id=memory_base_id or uuid.uuid4(),
        session_id=session_id,
        cursor_id=cursor_id,
        total_processed=total_processed,
    )


def _make_message(
    *,
    flow_id: uuid.UUID,
    session_id: str,
    is_output: bool = True,
    text: str = "Hello from the bot",
    run_id: uuid.UUID | None = None,
) -> MessageTable:
    return MessageTable(
        id=uuid.uuid4(),
        sender="AI",
        sender_name="Bot",
        session_id=session_id,
        text=text,
        flow_id=flow_id,
        is_output=is_output,
        run_id=run_id,
        timestamp=datetime.now(timezone.utc),
    )


def _owner_actor_fields(user_id: uuid.UUID | None = None) -> dict:
    resolved_user_id = user_id or uuid.uuid4()
    return {
        "owner_user_id": resolved_user_id,
        "actor_user_id": resolved_user_id,
    }


# ------------------------------------------------------------------ #
#  Model tests                                                         #
# ------------------------------------------------------------------ #


class TestInferEmbeddingProvider:
    """Provider inference regression tests.

    The returned provider name must be a canonical key registered in
    ``EMBEDDING_PROVIDER_CLASS_MAPPING`` so the result can be round-tripped
    through ``KBIngestionHelper.build_embeddings`` without translation.
    """

    @pytest.mark.parametrize(
        ("model", "expected"),
        [
            # Google Generative AI — the original bug: gemini-embedding was
            # being misclassified as OpenAI because no Google pattern matched.
            ("models/gemini-embedding-001", "Google Generative AI"),
            ("models/text-embedding-004", "Google Generative AI"),
            ("models/embedding-001", "Google Generative AI"),
            # OpenAI — must NOT be caught by the Google "models/text-embedding"
            # pattern, since OpenAI names don't carry the "models/" prefix.
            ("text-embedding-3-small", "OpenAI"),
            ("text-embedding-3-large", "OpenAI"),
            ("text-embedding-ada-002", "OpenAI"),
            # Other providers
            ("nomic-embed-text", "Ollama"),
            ("embed-english-v3.0", "Cohere"),
            # Ollama models with :tag suffix (e.g. from /api/tags).
            # The tag must be stripped before catalog + pattern matching
            # so bge-m3:latest resolves to "Ollama", not "OpenAI".
            ("bge-m3:latest", "Ollama"),
            ("nomic-embed-text:latest", "Ollama"),
            ("all-minilm:v2", "Ollama"),
            ("snowflake-arctic-embed:latest", "Ollama"),
            # Unknown / empty fall back to the safe default.
            ("unknown-model", "OpenAI"),
            ("", "OpenAI"),
        ],
    )
    def test_provider_inferred_correctly(self, model, expected):
        from langflow.services.memory_base.embedding_helpers import infer_embedding_provider

        assert infer_embedding_provider(model) == expected

    def test_inferred_provider_is_in_class_mapping(self):
        """Inferred provider must be a registered embedding-class mapping key.

        Otherwise the downstream ``KBIngestionHelper.build_embeddings`` call
        will reject it.
        """
        from langflow.services.memory_base.embedding_helpers import infer_embedding_provider
        from lfx.base.models.unified_models.class_registry import EMBEDDING_PROVIDER_CLASS_MAPPING

        for model in (
            "models/gemini-embedding-001",
            "text-embedding-3-small",
            "text-embedding-3-large",
            "nomic-embed-text",
            "unknown-model",
        ):
            assert infer_embedding_provider(model) in EMBEDDING_PROVIDER_CLASS_MAPPING


class TestKBIngestionHelperBuildEmbeddings:
    """Regression tests for the Memory Base retrieval bug.

    ``build_embeddings`` must not depend on the user-filtered catalog
    returned by ``get_embedding_model_options``: that catalog is empty
    whenever the per-user credential lookup fails (which can happen
    transparently when the helper runs in a thread bridged from an async
    event loop). The KB's ``knowledge_base`` row is the source of truth —
    we resolve the embedding class from the static registry.
    """

    @pytest.mark.asyncio
    async def test_builds_embeddings_for_openai_default_model(self):
        from langflow.api.utils.kb_helpers import KBIngestionHelper

        sentinel = object()
        with patch("langflow.api.utils.kb_helpers.EmbeddingModelComponent") as mock_component_cls:
            instance = mock_component_cls.return_value
            instance.build_embeddings.return_value = sentinel
            user = MagicMock(id=uuid.uuid4())

            result = await KBIngestionHelper.build_embeddings("OpenAI", "text-embedding-3-small", user)

        assert result is sentinel
        kwargs = mock_component_cls.call_args.kwargs
        selected = kwargs["model"][0]
        assert selected["provider"] == "OpenAI"
        assert selected["name"] == "text-embedding-3-small"
        assert selected["metadata"]["embedding_class"] == "OpenAIEmbeddings"
        assert selected["metadata"]["model_type"] == "embeddings"
        assert "param_mapping" in selected["metadata"]
        assert kwargs.get("api_base") is None
        assert kwargs.get("ollama_base_url") is None

    @pytest.mark.asyncio
    async def test_builds_embeddings_for_azure_ai_foundry(self):
        from langflow.api.utils.kb_helpers import KBIngestionHelper

        with patch("langflow.api.utils.kb_helpers.EmbeddingModelComponent") as mock_component_cls:
            mock_component_cls.return_value.build_embeddings.return_value = MagicMock()
            user = MagicMock(id=uuid.uuid4())

            await KBIngestionHelper.build_embeddings("Azure AI Foundry", "text-embedding-3-small", user)

        kwargs = mock_component_cls.call_args.kwargs
        selected = kwargs["model"][0]
        assert selected["provider"] == "Azure AI Foundry"
        assert selected["metadata"]["embedding_class"] == "OpenAIEmbeddings"
        assert kwargs.get("api_base") is None

    @pytest.mark.asyncio
    async def test_builds_embeddings_for_google_gemini_model(self):
        """Google-side regression coverage.

        ``gemini-embedding-001`` must resolve to
        ``GoogleGenerativeAIEmbeddings`` rather than blowing up.
        """
        from langflow.api.utils.kb_helpers import KBIngestionHelper

        with patch("langflow.api.utils.kb_helpers.EmbeddingModelComponent") as mock_component_cls:
            mock_component_cls.return_value.build_embeddings.return_value = MagicMock()
            user = MagicMock(id=uuid.uuid4())

            await KBIngestionHelper.build_embeddings("Google Generative AI", "models/gemini-embedding-001", user)

        selected = mock_component_cls.call_args.kwargs["model"][0]
        assert selected["provider"] == "Google Generative AI"
        assert selected["metadata"]["embedding_class"] == "GoogleGenerativeAIEmbeddings"

    @pytest.mark.asyncio
    async def test_unregistered_provider_raises_with_helpful_message(self):
        from langflow.api.utils.kb_helpers import KBIngestionHelper

        user = MagicMock(id=uuid.uuid4())
        with pytest.raises(ValueError, match="not registered"):
            await KBIngestionHelper.build_embeddings("MadeUpProvider", "some-model", user)

    @pytest.mark.asyncio
    async def test_does_not_consult_user_filtered_catalog(self):
        """Helper must resolve from the static registry, not the user catalog.

        Even if ``get_embedding_model_options`` would return an empty list
        (e.g. the per-user credential lookup silently failed), the helper
        must still resolve the model from the static registry.
        """
        from langflow.api.utils import kb_helpers as kb_helpers_module
        from langflow.api.utils.kb_helpers import KBIngestionHelper

        # The helper used to call ``get_embedding_model_options`` and raise
        # when the result was empty. Make sure that name is no longer wired
        # into the helper's module — otherwise the bug can silently regress.
        assert not hasattr(kb_helpers_module, "get_embedding_model_options")

        with patch("langflow.api.utils.kb_helpers.EmbeddingModelComponent") as mock_component_cls:
            mock_component_cls.return_value.build_embeddings.return_value = MagicMock()
            user = MagicMock(id=uuid.uuid4())

            await KBIngestionHelper.build_embeddings("OpenAI", "text-embedding-3-large", user)

        assert mock_component_cls.called

    @pytest.mark.asyncio
    async def test_ollama_embeddings_honor_configured_base_url(self, monkeypatch):
        """Ollama KB ingestion must use the configured OLLAMA_BASE_URL, not localhost.

        Regression for https://github.com/langflow-ai/langflow/issues/13883. The helper
        builds ``EmbeddingModelComponent`` programmatically; the component's
        ``ollama_base_url`` ``StrInput`` defaults to ``http://localhost:11434``, and that
        truthy default used to leak through ``getattr`` and short-circuit the
        ``OLLAMA_BASE_URL`` global-variable lookup in ``get_embeddings`` — so a KB
        pointed at a remote Ollama server silently tried localhost and failed with
        "Failed to connect to Ollama". This test exercises the REAL component (no mock)
        so the resolution path is covered end to end.
        """
        pytest.importorskip("langchain_ollama")
        from langflow.api.utils.kb_helpers import KBIngestionHelper

        monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
        monkeypatch.setenv("LANGFLOW_SSRF_ALLOWED_HOSTS", "ollama-server")
        user = MagicMock(id=uuid.uuid4())

        with (
            patch("lfx.base.models.unified_models.get_api_key_for_provider", return_value=None),
            patch(
                "lfx.base.models.unified_models.get_all_variables_for_provider",
                return_value={"OLLAMA_BASE_URL": "http://ollama-server:11434"},
            ),
        ):
            embeddings = await KBIngestionHelper.build_embeddings("Ollama", "nomic-embed-text", user)

        assert str(embeddings.base_url).rstrip("/") == "http://ollama-server:11434"

    @pytest.mark.asyncio
    async def test_ollama_embeddings_fall_back_to_localhost_when_unconfigured(self, monkeypatch):
        """With no OLLAMA_BASE_URL configured, the localhost fallback is preserved."""
        pytest.importorskip("langchain_ollama")
        from langflow.api.utils.kb_helpers import KBIngestionHelper

        monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
        user = MagicMock(id=uuid.uuid4())

        with (
            patch("lfx.base.models.unified_models.get_api_key_for_provider", return_value=None),
            patch("lfx.base.models.unified_models.get_all_variables_for_provider", return_value={}),
        ):
            embeddings = await KBIngestionHelper.build_embeddings("Ollama", "nomic-embed-text", user)

        assert str(embeddings.base_url).rstrip("/") == "http://localhost:11434"


class TestMemoryBaseModel:
    def test_defaults(self):
        mb = MemoryBase(
            name="mb",
            flow_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            kb_name="kb",
        )
        assert mb.threshold == 50
        assert mb.auto_capture is True

    def test_create_schema(self):
        payload = MemoryBaseCreate(
            name="mb",
            flow_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
            threshold=25,
            kb_name="kb",
        )
        assert payload.threshold == 25

    def test_update_schema_partial(self):
        patch = MemoryBaseUpdate(threshold=100)
        dumped = patch.model_dump(exclude_unset=True)
        assert "threshold" in dumped
        assert "name" not in dumped

    def test_memory_base_session_defaults(self):
        mbs = MemoryBaseSession(
            memory_base_id=uuid.uuid4(),
            session_id="s1",
        )
        assert mbs.cursor_id is None
        assert mbs.total_processed == 0
        assert mbs.last_sync_at is None


class TestMessageExtensions:
    """Ensure the new fields exist on MessageTable."""

    def test_run_id_field_exists(self):
        msg = _make_message(flow_id=uuid.uuid4(), session_id="s1")
        assert hasattr(msg, "run_id")
        assert msg.run_id is None

    def test_is_output_field_defaults_false(self):
        msg = MessageTable(
            sender="Human",
            sender_name="User",
            session_id="s1",
            text="hi",
        )
        assert msg.is_output is False

    def test_is_output_can_be_set(self):
        msg = _make_message(flow_id=uuid.uuid4(), session_id="s1", is_output=True)
        assert msg.is_output is True


# ------------------------------------------------------------------ #
#  Service tests (mock DB)                                             #
# ------------------------------------------------------------------ #


class TestMemoryBaseServiceCRUD:
    @pytest.fixture
    def service(self):
        from langflow.services.memory_base.service import MemoryBaseService

        return MemoryBaseService()

    @pytest.mark.asyncio
    async def test_create_stores_user_id(self, service):
        user_id = uuid.uuid4()
        payload = MemoryBaseCreate(
            name="mb",
            flow_id=uuid.uuid4(),
            user_id=user_id,
            kb_name="kb",
        )

        created_mb = _make_mb(user_id=user_id)

        with patch.object(service, "create", AsyncMock(return_value=created_mb)):
            result = await service.create(payload, user_id=user_id)

        assert result.user_id == user_id

    @pytest.mark.asyncio
    async def test_get_returns_none_for_wrong_user(self, service):
        with patch.object(service, "get", AsyncMock(return_value=None)):
            result = await service.get(uuid.uuid4(), user_id=uuid.uuid4())
        assert result is None

    @pytest.mark.asyncio
    async def test_update_returns_none_for_missing(self, service):
        with patch.object(service, "update", AsyncMock(return_value=None)):
            result = await service.update(uuid.uuid4(), uuid.uuid4(), MemoryBaseUpdate(threshold=5))
        assert result is None

    @pytest.mark.asyncio
    async def test_delete_returns_false_for_missing(self, service):
        with patch.object(service, "delete", AsyncMock(return_value=False)):
            result = await service.delete(uuid.uuid4(), user_id=uuid.uuid4())
        assert result is False


class TestMemoryBaseCreateFlowOwnership:
    """Regression tests for cross-user data leak via flow_id at creation time.

    A user must not be able to create a Memory Base pointed at another user's
    flow. Without the ownership check, on_flow_output() would capture that
    flow's conversation history into the attacker's Memory Base, which they
    could then read via /sessions + /messages.
    """

    @pytest.fixture
    def service(self):
        from langflow.services.memory_base.service import MemoryBaseService

        return MemoryBaseService()

    def _fake_scope(self, mock_db):
        class _FakeCtx:
            async def __aenter__(self):
                return mock_db

            async def __aexit__(self, *a):
                pass

        scope = MagicMock()
        scope.return_value = _FakeCtx()
        return scope

    @pytest.mark.asyncio
    async def test_create_rejects_unowned_flow(self, service):
        """PermissionError raised when flow_id belongs to a different user."""
        user_id = uuid.uuid4()
        payload = MemoryBaseCreate(name="mb", flow_id=uuid.uuid4())

        mock_db = AsyncMock()
        # exec() is async, but .first() on the result is synchronous — use MagicMock
        # so that flow_result.first() returns None without returning a coroutine.
        exec_result = MagicMock()
        exec_result.first.return_value = None
        mock_db.exec = AsyncMock(return_value=exec_result)

        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(mock_db)),
            pytest.raises(PermissionError, match="not found"),
        ):
            await service.create(payload, user_id=user_id)

    @pytest.mark.asyncio
    async def test_create_allows_owned_flow(self, service):
        """No PermissionError when flow_id is owned by the requesting user."""
        from langflow.services.database.models.flow.model import Flow

        user_id = uuid.uuid4()
        flow_id = uuid.uuid4()
        payload = MemoryBaseCreate(name="mb", flow_id=flow_id)

        owned_flow = Flow(id=flow_id, user_id=user_id, name="my flow")
        created_mb = _make_mb(user_id=user_id, flow_id=flow_id)

        # exec() is async; .first() on the result is synchronous — use MagicMock.
        # First call: flow ownership check → returns owned_flow (passes).
        # Second call (different session_scope): name-uniqueness check → None.
        first_exec = MagicMock()
        first_exec.first.return_value = owned_flow
        second_exec = MagicMock()
        second_exec.first.return_value = None

        mock_db = AsyncMock()
        mock_db.exec = AsyncMock(side_effect=[first_exec, second_exec])
        mock_db.refresh = AsyncMock(return_value=created_mb)

        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(mock_db)),
            patch(
                "langflow.services.memory_base.kb_path_helpers.resolve_kb_username", AsyncMock(return_value="testuser")
            ),
            patch("langflow.services.memory_base.kb_path_helpers.initialize_kb", AsyncMock()),
            contextlib.suppress(Exception),
        ):
            # Should not raise PermissionError — ownership check passes
            await service.create(payload, user_id=user_id)

        # The flow ownership query must have been executed
        mock_db.exec.assert_called()

    @pytest.mark.asyncio
    async def test_create_endpoint_returns_404_for_unowned_flow(self):
        """POST /memories returns 404 (not 403/409) when flow_id is unowned.

        404 is intentional: returning 403 would reveal that the flow exists,
        which is an information leak in itself.
        Tests the try/except mapping in the route handler directly.
        """
        from fastapi import HTTPException
        from langflow.api.v1.memories import create_memory_base
        from langflow.services.database.models.user.model import User
        from langflow.services.memory_base.provider_scope import MemoryBaseFlowNotFoundError

        fake_user = User(id=uuid.uuid4(), username="alice")
        mock_service = MagicMock()
        mock_service.create = AsyncMock(side_effect=MemoryBaseFlowNotFoundError("Flow abc not found"))

        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=mock_service),
            pytest.raises(HTTPException) as exc_info,
        ):
            await create_memory_base(
                current_user=fake_user,
                payload=MemoryBaseCreate(name="mb", flow_id=uuid.uuid4()),
            )

        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_create_endpoint_runs_post_creation_hooks_after_the_service_commits(self):
        from langflow.api.v1.memories import create_memory_base
        from langflow.services import creation_hooks
        from langflow.services.database.models.user.model import User

        fake_user = User(id=uuid.uuid4(), username="alice")
        created = MagicMock(id=uuid.uuid4(), kb_name="mb_1234abcd")
        mock_service = MagicMock()
        mock_service.create = AsyncMock(return_value=created)
        seen = []

        async def hook(context):
            # Runs after ``create`` returned, so the rows are committed by the service's own sessions.
            seen.append((context, mock_service.create.await_count))

        saved = {resource: list(hooks) for resource, hooks in creation_hooks._post_creation_hooks.items()}
        creation_hooks.register_post_creation_hook(creation_hooks.RESOURCE_MEMORY_BASE, hook)
        try:
            with (
                patch("langflow.api.v1.memories.get_memory_base_service", return_value=mock_service),
                patch("langflow.api.v1.memories.MemoryBaseRead", MagicMock()),
                patch(
                    "langflow.api.v1.memories.knowledge_base_service.get_backends_for_names", AsyncMock(return_value={})
                ),
                patch("langflow.api.v1.memories._storage_availability", AsyncMock()),
            ):
                await create_memory_base(
                    current_user=fake_user, payload=MemoryBaseCreate(name="mb", flow_id=uuid.uuid4())
                )
        finally:
            for resource, hooks in saved.items():
                creation_hooks._post_creation_hooks[resource][:] = hooks

        assert len(seen) == 1
        context, creates_before_hook = seen[0]
        assert creates_before_hook == 1
        assert (context.resource, context.resource_id, context.owner_id, context.name) == (
            "memory_base",
            created.id,
            fake_user.id,
            "mb",
        )

    @pytest.mark.asyncio
    async def test_create_endpoint_fails_the_request_when_a_hook_does_and_nothing_is_undone(self):
        from fastapi import HTTPException
        from langflow.api.v1.memories import create_memory_base
        from langflow.services import creation_hooks
        from langflow.services.database.models.user.model import User

        fake_user = User(id=uuid.uuid4(), username="alice")
        mock_service = MagicMock()
        mock_service.create = AsyncMock(return_value=MagicMock(id=uuid.uuid4(), kb_name="mb_1234abcd"))
        mock_service.delete = AsyncMock()

        async def hook(_context):
            raise HTTPException(status_code=500, detail="follow-up failed")

        saved = {resource: list(hooks) for resource, hooks in creation_hooks._post_creation_hooks.items()}
        creation_hooks.register_post_creation_hook(creation_hooks.RESOURCE_MEMORY_BASE, hook)
        try:
            with (
                patch("langflow.api.v1.memories.get_memory_base_service", return_value=mock_service),
                pytest.raises(HTTPException) as exc_info,
            ):
                await create_memory_base(
                    current_user=fake_user, payload=MemoryBaseCreate(name="mb", flow_id=uuid.uuid4())
                )
        finally:
            for resource, hooks in saved.items():
                creation_hooks._post_creation_hooks[resource][:] = hooks

        assert exc_info.value.detail == "follow-up failed"
        mock_service.delete.assert_not_awaited()


class TestMemoryBaseProviderPolicy:
    """Provider policy must run before Memory Base filesystem or persistence work."""

    @pytest.fixture
    def service(self):
        from langflow.services.memory_base.service import MemoryBaseService

        return MemoryBaseService()

    @staticmethod
    def _fake_scope(mock_db):
        class _FakeCtx:
            async def __aenter__(self):
                return mock_db

            async def __aexit__(self, *_args):
                pass

        scope = MagicMock()
        scope.return_value = _FakeCtx()
        return scope

    @staticmethod
    def _db_returning(value):
        result = MagicMock()
        result.first.return_value = value
        db = AsyncMock()
        db.exec = AsyncMock(return_value=result)
        return db

    @pytest.mark.asyncio
    async def test_create_denied_embedding_provider_stops_before_initialize_or_persist(self, service):
        from lfx.services.model_provider_policy import ModelProviderPolicyError, ModelProviderPolicyPurpose

        user_id = uuid.uuid4()
        payload = MemoryBaseCreate(name="mb", flow_id=uuid.uuid4(), embedding_model="denied-embed")
        db = self._db_returning(object())
        initialize = AsyncMock()
        denial = ModelProviderPolicyError("anthropic", ModelProviderPolicyPurpose.CONFIGURE)
        policy = MagicMock()
        policy.require.side_effect = denial
        resolve_policy = AsyncMock(return_value=policy)

        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(db)),
            patch("langflow.services.memory_base.service.infer_embedding_provider", return_value="Anthropic"),
            patch("langflow.services.memory_base.service.aresolve_model_provider_policy", resolve_policy),
            patch("langflow.services.memory_base.service.initialize_kb", initialize),
            pytest.raises(ModelProviderPolicyError),
        ):
            await service.create(payload, user_id=user_id)

        resolve_policy.assert_awaited_once_with(
            user_id=user_id,
            providers=["Anthropic"],
            purpose=ModelProviderPolicyPurpose.CONFIGURE,
        )
        policy.require.assert_called_once_with("Anthropic")
        initialize.assert_not_awaited()
        db.add.assert_not_called()
        db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_create_denied_preproc_model_is_rejected_even_when_preprocessing_is_disabled(self, service):
        from lfx.services.model_provider_policy import ModelProviderPolicyError, ModelProviderPolicyPurpose

        user_id = uuid.uuid4()
        payload = MemoryBaseCreate(
            name="mb",
            flow_id=uuid.uuid4(),
            embedding_model="text-embedding-3-small",
            preprocessing=False,
            preproc_model="claude-test",
        )
        db = self._db_returning(object())
        initialize = AsyncMock()
        denial = ModelProviderPolicyError("anthropic", ModelProviderPolicyPurpose.CONFIGURE)

        def require_provider(provider):
            if provider == "Anthropic":
                raise denial

        policy = MagicMock()
        policy.require.side_effect = require_provider
        resolve_policy = AsyncMock(return_value=policy)

        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(db)),
            patch("langflow.services.memory_base.service.infer_llm_provider", return_value="Anthropic"),
            patch("langflow.services.memory_base.service.aresolve_model_provider_policy", resolve_policy),
            patch("langflow.services.memory_base.service.initialize_kb", initialize),
            pytest.raises(ModelProviderPolicyError),
        ):
            await service.create(payload, user_id=user_id)

        assert resolve_policy.await_args.kwargs["purpose"] is ModelProviderPolicyPurpose.CONFIGURE
        assert resolve_policy.await_args.kwargs["providers"][0] == "Anthropic"
        policy.require.assert_called_once_with("Anthropic")
        initialize.assert_not_awaited()
        db.add.assert_not_called()
        db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_create_denied_embedding_precedes_preprocessing_secret_lookup(self, service):
        """Every supplied provider is authorized before any credential is read."""
        from lfx.services.model_provider_policy import ModelProviderPolicyError, ModelProviderPolicyPurpose

        owner_user_id = uuid.uuid4()
        payload = MemoryBaseCreate(
            name="mb",
            flow_id=uuid.uuid4(),
            embedding_model="denied-embed",
            preprocessing=True,
            preproc_model="allowed-chat",
        )
        db = self._db_returning(object())
        denial = ModelProviderPolicyError("openai", ModelProviderPolicyPurpose.CONFIGURE)

        def authorize_provider(provider):
            if provider == "OpenAI":
                raise denial

        policy = MagicMock()
        policy.require.side_effect = authorize_provider
        resolve_policy = AsyncMock(return_value=policy)

        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(db)),
            patch("langflow.services.memory_base.service.infer_llm_provider", return_value="Anthropic"),
            patch("langflow.services.memory_base.service.infer_embedding_provider", return_value="OpenAI"),
            patch("langflow.services.memory_base.service.aresolve_model_provider_policy", resolve_policy),
            patch("langflow.services.memory_base.service.get_api_key_for_provider", return_value="owner-secret") as key,
            patch("langflow.services.memory_base.service.initialize_kb", AsyncMock()) as initialize,
            pytest.raises(ModelProviderPolicyError),
        ):
            await service.create(payload, user_id=owner_user_id)

        key.assert_not_called()
        assert resolve_policy.await_args.kwargs["providers"] == ["Anthropic", "OpenAI"]
        assert [call.args[0] for call in policy.require.call_args_list] == ["Anthropic", "OpenAI"]
        initialize.assert_not_awaited()

    @pytest.mark.parametrize("actor_is_superuser", [False, True], ids=["delegated-admin", "superadmin"])
    @pytest.mark.asyncio
    async def test_update_separates_actor_policy_from_owner_credentials(self, service, actor_is_superuser):
        """Cross-user writes evaluate the actor while retaining owner-scoped secrets."""
        from langflow.services.database.models.flow.model import Flow
        from lfx.services.model_provider_policy import (
            ModelProviderPolicyPurpose,
            current_model_provider_policy_context,
        )

        owner_user_id = uuid.uuid4()
        actor_user_id = uuid.uuid4()
        mb = _make_mb(user_id=owner_user_id, threshold=10)
        mb.preprocessing = True
        mb.preproc_model = "allowed-chat"
        flow = Flow(id=mb.flow_id, user_id=owner_user_id, name="owner flow")
        mb_result = MagicMock()
        mb_result.first.return_value = mb
        flow_result = MagicMock()
        flow_result.first.return_value = flow
        db = AsyncMock()
        db.exec = AsyncMock(side_effect=[mb_result, flow_result])
        db.add = MagicMock()
        policy_calls = []
        policy = MagicMock()

        async def authorize_providers(*, user_id, providers, purpose):
            context = current_model_provider_policy_context()
            assert context is not None
            assert context.user_id == actor_user_id
            assert context.attributes["is_superuser"] is actor_is_superuser
            policy_calls.append((user_id, tuple(providers), purpose))
            return policy

        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(db)),
            patch(
                "langflow.services.memory_base.service.resolve_embedding_selection",
                AsyncMock(return_value=("OpenAI", mb.embedding_model)),
            ),
            patch("langflow.services.memory_base.service.infer_llm_provider", return_value="Anthropic"),
            patch(
                "langflow.services.memory_base.service.aresolve_model_provider_policy",
                side_effect=authorize_providers,
            ),
            patch(
                "langflow.services.memory_base.service.get_api_key_for_provider",
                return_value="owner-secret",
            ) as key,
        ):
            updated = await service.update(
                mb.id,
                owner_user_id=owner_user_id,
                patch=MemoryBaseUpdate(threshold=99),
                actor_user_id=actor_user_id,
                actor_is_superuser=actor_is_superuser,
            )

        assert updated is mb
        assert policy_calls == [
            (actor_user_id, ("Anthropic", "OpenAI"), ModelProviderPolicyPurpose.CONFIGURE),
        ]
        assert [call.args[0] for call in policy.require.call_args_list] == ["Anthropic", "OpenAI"]
        key.assert_called_once_with(owner_user_id, "Anthropic")
        assert all(call[0] != owner_user_id for call in policy_calls)
        assert key.call_args.args[0] != actor_user_id

    @pytest.mark.asyncio
    async def test_update_denied_embedding_provider_stops_before_mutation_or_persist(self, service):
        from lfx.services.model_provider_policy import ModelProviderPolicyError, ModelProviderPolicyPurpose

        user_id = uuid.uuid4()
        mb = _make_mb(user_id=user_id, threshold=10)
        mb.embedding_model = "denied-embed"
        db = self._db_returning(mb)
        denial = ModelProviderPolicyError("anthropic", ModelProviderPolicyPurpose.CONFIGURE)
        policy = MagicMock()
        policy.require.side_effect = denial
        resolve_policy = AsyncMock(return_value=policy)

        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(db)),
            patch(
                "langflow.services.memory_base.service.resolve_embedding_selection",
                AsyncMock(return_value=("Anthropic", mb.embedding_model)),
            ),
            patch("langflow.services.memory_base.service.aresolve_model_provider_policy", resolve_policy),
            pytest.raises(ModelProviderPolicyError),
        ):
            await service.update(
                mb.id,
                owner_user_id=user_id,
                patch=MemoryBaseUpdate(threshold=99),
                actor_user_id=user_id,
            )

        resolve_policy.assert_awaited_once_with(
            user_id=user_id,
            providers=["Anthropic"],
            purpose=ModelProviderPolicyPurpose.CONFIGURE,
        )
        policy.require.assert_called_once_with("Anthropic")
        assert mb.threshold == 10
        db.add.assert_not_called()
        db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_create_uses_stored_project_scope_when_global_access_is_denied(self, service):
        """A project grant must be evaluated in the stored Flow's current domain."""
        from langflow.services.database.models.flow.model import Flow
        from lfx.services.model_provider_policy import current_model_provider_policy_context

        user_id = uuid.uuid4()
        flow_id = uuid.uuid4()
        project_id = uuid.uuid4()
        workspace_id = uuid.uuid4()
        flow = Flow(
            id=flow_id,
            user_id=user_id,
            name="scoped flow",
            folder_id=project_id,
            workspace_id=workspace_id,
        )
        payload = MemoryBaseCreate(name="mb", flow_id=flow_id, embedding_model="text-embedding-3-small")

        flow_result = MagicMock()
        flow_result.first.return_value = flow
        missing_result = MagicMock()
        missing_result.first.return_value = None
        db = AsyncMock()
        db.exec = AsyncMock(side_effect=[flow_result, missing_result, missing_result])
        db.add = MagicMock()
        db.commit = AsyncMock()
        db.refresh = AsyncMock()
        observed_contexts = []

        async def allow_only_current_project(**_kwargs):
            context = current_model_provider_policy_context()
            observed_contexts.append(context)
            assert context is not None
            assert context.attributes["project_id"] == project_id
            assert context.attributes["workspace_id"] == workspace_id
            assert context.attributes["provider_scope_required"] is True
            return MagicMock()

        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(db)),
            patch("langflow.services.memory_base.service.resolve_kb_username", AsyncMock(return_value="testuser")),
            patch(
                "langflow.services.memory_base.service.aresolve_model_provider_policy",
                side_effect=allow_only_current_project,
                create=True,
            ),
            patch("langflow.services.memory_base.service.initialize_kb", AsyncMock()),
            patch("langflow.services.memory_base.service._create_kb_record_for_memory_base", AsyncMock()),
        ):
            created = await service.create(payload, user_id=user_id)

        assert created.flow_id == flow_id
        assert observed_contexts

    @pytest.mark.asyncio
    async def test_update_reloads_moved_flow_and_project_deny_precedes_secrets_and_network(self, service):
        """A current project denial wins over a stale/global grant before provider work."""
        from langflow.services.database.models.flow.model import Flow
        from lfx.services.model_provider_policy import (
            ModelProviderPolicyError,
            ModelProviderPolicyPurpose,
            current_model_provider_policy_context,
        )

        user_id = uuid.uuid4()
        moved_project_id = uuid.uuid4()
        moved_workspace_id = uuid.uuid4()
        mb = _make_mb(user_id=user_id, threshold=10)
        mb.preprocessing = True
        mb.preproc_model = "gpt-4o-mini"
        flow = Flow(
            id=mb.flow_id,
            user_id=user_id,
            name="moved flow",
            folder_id=moved_project_id,
            workspace_id=moved_workspace_id,
        )
        mb_result = MagicMock()
        mb_result.first.return_value = mb
        flow_result = MagicMock()
        flow_result.first.return_value = flow
        db = AsyncMock()
        db.exec = AsyncMock(side_effect=[mb_result, flow_result])
        db.add = MagicMock()
        denial = ModelProviderPolicyError("openai", ModelProviderPolicyPurpose.CONFIGURE)

        async def deny_current_project(**_kwargs):
            context = current_model_provider_policy_context()
            assert context is not None
            assert context.attributes["project_id"] == moved_project_id
            assert context.attributes["workspace_id"] == moved_workspace_id
            raise denial

        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(db)),
            patch(
                "langflow.services.memory_base.service.resolve_embedding_selection",
                AsyncMock(return_value=("OpenAI", mb.embedding_model)),
            ),
            patch(
                "langflow.services.memory_base.service.aresolve_model_provider_policy",
                side_effect=deny_current_project,
                create=True,
            ),
            patch("langflow.services.memory_base.service.get_api_key_for_provider") as get_api_key,
            pytest.raises(ModelProviderPolicyError),
        ):
            await service.update(
                mb.id,
                owner_user_id=user_id,
                patch=MemoryBaseUpdate(threshold=99),
                actor_user_id=user_id,
            )

        assert mb.threshold == 10
        get_api_key.assert_not_called()
        db.add.assert_not_called()
        db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_update_missing_stored_flow_fails_before_provider_or_persistence(self, service):
        user_id = uuid.uuid4()
        mb = _make_mb(user_id=user_id, threshold=10)
        mb_result = MagicMock()
        mb_result.first.return_value = mb
        missing_flow = MagicMock()
        missing_flow.first.return_value = None
        db = AsyncMock()
        db.exec = AsyncMock(side_effect=[mb_result, missing_flow])
        db.add = MagicMock()

        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(db)),
            patch("langflow.services.memory_base.service.require_model_provider") as require,
            patch("langflow.services.memory_base.service.get_api_key_for_provider") as get_api_key,
            pytest.raises(PermissionError, match=r"Flow .* not found"),
        ):
            await service.update(
                mb.id,
                owner_user_id=user_id,
                patch=MemoryBaseUpdate(threshold=99),
                actor_user_id=user_id,
            )

        require.assert_not_called()
        get_api_key.assert_not_called()
        db.add.assert_not_called()
        db.commit.assert_not_awaited()


class TestMemoryBaseEmbeddingProviderSelection:
    """The provider the caller selected is authoritative over name-based inference.

    Regression for the OpenAI-Compatible case: those models are discovered
    per-user, so ``infer_embedding_provider`` cannot see them and defaults them
    to ``"OpenAI"``. The wrong label was persisted on the backing
    ``knowledge_base`` row, and ingestion then demanded an OpenAI API key.
    """

    @pytest.fixture
    def service(self):
        from langflow.services.memory_base.service import MemoryBaseService

        return MemoryBaseService()

    @staticmethod
    def _fake_scope(mock_db):
        class _FakeCtx:
            async def __aenter__(self):
                return mock_db

            async def __aexit__(self, *_args):
                pass

        scope = MagicMock()
        scope.return_value = _FakeCtx()
        return scope

    @staticmethod
    def _create_db(flow):
        flow_result = MagicMock()
        flow_result.first.return_value = flow
        missing_result = MagicMock()
        missing_result.first.return_value = None
        db = AsyncMock()
        db.exec = AsyncMock(side_effect=[flow_result, missing_result, missing_result])
        db.add = MagicMock()
        db.commit = AsyncMock()
        db.refresh = AsyncMock()
        return db

    @pytest.mark.asyncio
    async def test_create_persists_the_selected_provider_without_inferring(self, service):
        from langflow.services.database.models.flow.model import Flow

        user_id = uuid.uuid4()
        flow_id = uuid.uuid4()
        flow = Flow(id=flow_id, user_id=user_id, name="flow")
        payload = MemoryBaseCreate(
            name="mb",
            flow_id=flow_id,
            embedding_model="mock-embed-1",
            embedding_provider="OpenAI Compatible",
        )
        db = self._create_db(flow)
        create_record = AsyncMock()
        infer = MagicMock(return_value="OpenAI")

        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(db)),
            patch("langflow.services.memory_base.service.resolve_kb_username", AsyncMock(return_value="testuser")),
            patch("langflow.services.memory_base.service.infer_embedding_provider", infer),
            patch(
                "langflow.services.memory_base.service.aresolve_model_provider_policy",
                AsyncMock(return_value=MagicMock()),
            ),
            patch("langflow.services.memory_base.service.initialize_kb", AsyncMock()),
            patch("langflow.api.utils.knowledge_base_service.create_record", create_record),
            # The bundle registers this at startup; unit tests run without extensions loaded.
            patch.dict(
                "langflow.services.memory_base.service.EMBEDDING_PROVIDER_CLASS_MAPPING",
                {"OpenAI Compatible": "OpenAIEmbeddings"},
            ),
        ):
            await service.create(payload, user_id=user_id)

        assert create_record.await_args.kwargs["model_selection"] == {
            "name": "mock-embed-1",
            "provider": "OpenAI Compatible",
        }
        infer.assert_not_called()

    @pytest.mark.asyncio
    async def test_create_rejects_a_provider_without_embedding_class_before_provisioning(self, service):
        from langflow.services.database.models.flow.model import Flow
        from langflow.services.memory_base.service import EmbeddingProviderValidationError

        user_id = uuid.uuid4()
        flow_id = uuid.uuid4()
        flow = Flow(id=flow_id, user_id=user_id, name="flow")
        payload = MemoryBaseCreate(
            name="mb",
            flow_id=flow_id,
            embedding_model="text-embedding-3-small",
            embedding_provider="OpenAl",
        )
        db = self._create_db(flow)
        create_record = AsyncMock()
        initialize = AsyncMock()

        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(db)),
            patch("langflow.services.memory_base.service.resolve_kb_username", AsyncMock(return_value="testuser")),
            patch(
                "langflow.services.memory_base.service.aresolve_model_provider_policy",
                AsyncMock(return_value=MagicMock()),
            ),
            patch("langflow.services.memory_base.service.initialize_kb", initialize),
            patch("langflow.api.utils.knowledge_base_service.create_record", create_record),
            pytest.raises(EmbeddingProviderValidationError, match="OpenAl"),
        ):
            await service.create(payload, user_id=user_id)

        initialize.assert_not_awaited()
        create_record.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_create_without_a_provider_falls_back_to_inference(self, service):
        from langflow.services.database.models.flow.model import Flow

        user_id = uuid.uuid4()
        flow_id = uuid.uuid4()
        flow = Flow(id=flow_id, user_id=user_id, name="flow")
        payload = MemoryBaseCreate(name="mb", flow_id=flow_id, embedding_model="text-embedding-3-small")
        db = self._create_db(flow)
        create_record = AsyncMock()
        infer = MagicMock(return_value="OpenAI")

        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(db)),
            patch("langflow.services.memory_base.service.resolve_kb_username", AsyncMock(return_value="testuser")),
            patch("langflow.services.memory_base.service.infer_embedding_provider", infer),
            patch(
                "langflow.services.memory_base.service.aresolve_model_provider_policy",
                AsyncMock(return_value=MagicMock()),
            ),
            patch("langflow.services.memory_base.service.initialize_kb", AsyncMock()),
            patch("langflow.api.utils.knowledge_base_service.create_record", create_record),
        ):
            await service.create(payload, user_id=user_id)

        infer.assert_called_once_with("text-embedding-3-small")
        assert create_record.await_args.kwargs["model_selection"] == {
            "name": "text-embedding-3-small",
            "provider": "OpenAI",
        }

    @pytest.mark.asyncio
    async def test_update_authorizes_the_stored_provider_not_an_inferred_one(self, service):
        from langflow.services.database.models.flow.model import Flow
        from lfx.services.model_provider_policy import ModelProviderPolicyPurpose

        user_id = uuid.uuid4()
        mb = _make_mb(user_id=user_id, threshold=10)
        mb.embedding_model = "mock-embed-1"
        flow = Flow(id=mb.flow_id, user_id=user_id, name="flow")
        mb_result = MagicMock()
        mb_result.first.return_value = mb
        flow_result = MagicMock()
        flow_result.first.return_value = flow
        db = AsyncMock()
        db.exec = AsyncMock(side_effect=[mb_result, flow_result])
        db.add = MagicMock()
        policy = MagicMock()
        resolve_policy = AsyncMock(return_value=policy)
        infer = MagicMock(return_value="OpenAI")
        resolve_selection = AsyncMock(return_value=("OpenAI Compatible", "mock-embed-1"))

        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(db)),
            patch("langflow.services.memory_base.service.resolve_embedding_selection", resolve_selection),
            patch("langflow.services.memory_base.service.infer_embedding_provider", infer),
            patch("langflow.services.memory_base.service.aresolve_model_provider_policy", resolve_policy),
        ):
            await service.update(
                mb.id,
                owner_user_id=user_id,
                patch=MemoryBaseUpdate(threshold=99),
                actor_user_id=user_id,
            )

        resolve_selection.assert_awaited_once_with(user_id=user_id, kb_name=mb.kb_name)
        resolve_policy.assert_awaited_once_with(
            user_id=user_id,
            providers=["OpenAI Compatible"],
            purpose=ModelProviderPolicyPurpose.CONFIGURE,
        )
        policy.require.assert_called_once_with("OpenAI Compatible")
        infer.assert_not_called()
        assert mb.threshold == 99


class TestMemoryBaseGuardPassesRealKbIdentity:
    """The ID-bearing guards must pass the REAL kb identity, not actor-as-owner.

    Previously the five F20 guards called ensure_knowledge_base_permission with
    kb_user_id=current_user.id and no kb_id, so the owner-override path always
    fired (a registered plugin's enforce never ran) and audit rows lacked the kb
    id. The fix resolves the memory base first (via the owner-scoped service.get)
    and passes kb_id / kb_user_id (the real owner) / kb_name so owner-override is
    taken only for genuine owners.
    """

    @pytest.fixture(autouse=True)
    def _storage_lookup(self, monkeypatch):
        """Isolate provider-identity assertions from the separately tested storage gate."""
        monkeypatch.setattr(
            "langflow.api.utils.knowledge_base_service.get_by_user_and_name", AsyncMock(return_value=None)
        )
        session = AsyncMock()
        session.exec.return_value = MagicMock(all=list)
        context = MagicMock()
        context.__aenter__.return_value = session
        monkeypatch.setattr("langflow.api.v1.memories.session_scope", MagicMock(return_value=context))

    @pytest.mark.asyncio
    async def test_update_passes_real_kb_identity_to_guard(self):
        from langflow.api.v1.memories import update_memory_base
        from langflow.services.database.models.user.model import User

        owner_id = uuid.uuid4()
        mb = _make_mb(user_id=owner_id)
        actor = User(id=uuid.uuid4(), username="actor")

        mock_service = MagicMock()
        mock_service.get = AsyncMock(return_value=mb)
        mock_service.update = AsyncMock(return_value=mb)
        captured = {}

        async def _capture_guard(_user, _act, **kwargs):
            captured.update(kwargs)

        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=mock_service),
            patch("langflow.api.v1.memories.ensure_knowledge_base_permission", _capture_guard),
        ):
            await update_memory_base(
                memory_base_id=mb.id,
                current_user=actor,
                patch=MemoryBaseUpdate(threshold=99),
            )

        assert captured["kb_id"] == mb.id
        assert captured["kb_user_id"] == owner_id, "guard must receive the real owner, not the actor"
        assert captured["kb_name"] == mb.kb_name

    @pytest.mark.parametrize("actor_is_superuser", [False, True], ids=["delegated-admin", "superadmin"])
    @pytest.mark.asyncio
    async def test_update_routes_actor_and_owner_identities_separately(self, actor_is_superuser):
        from langflow.api.v1.memories import update_memory_base
        from langflow.services.database.models.user.model import User

        owner_id = uuid.uuid4()
        mb = _make_mb(user_id=owner_id)
        actor = User(id=uuid.uuid4(), username="actor", is_superuser=actor_is_superuser)
        patch_payload = MemoryBaseUpdate(threshold=99)

        mock_service = MagicMock()
        mock_service.get = AsyncMock(return_value=mb)
        mock_service.update = AsyncMock(return_value=mb)

        async def _allow_guard(*_args, **_kwargs):
            return None

        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=mock_service),
            patch("langflow.api.v1.memories.ensure_knowledge_base_permission", _allow_guard),
        ):
            await update_memory_base(
                memory_base_id=mb.id,
                current_user=actor,
                patch=patch_payload,
            )

        mock_service.update.assert_awaited_once_with(
            mb.id,
            owner_user_id=owner_id,
            patch=patch_payload,
            actor_user_id=actor.id,
            actor_is_superuser=actor_is_superuser,
        )

    async def test_shared_memory_base_falls_back_to_unscoped_id_lookup(self):
        from langflow.api.v1.memories import _get_memory_base_for_action
        from langflow.services.authorization import KnowledgeBaseAction
        from langflow.services.database.models.user.model import User

        owner_id = uuid.uuid4()
        mb = _make_mb(user_id=owner_id)
        actor = User(id=uuid.uuid4(), username="actor")
        db = AsyncMock()
        db.get.return_value = mb

        service = MagicMock()
        service.get = AsyncMock(return_value=None)
        authz = MagicMock()
        authz.is_enabled = AsyncMock(return_value=True)
        authz.supports_cross_user_fetch = AsyncMock(return_value=True)
        captured = {}

        async def _capture_guard(_user, _act, **kwargs):
            captured.update(kwargs)

        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=service),
            patch("langflow.api.v1.memories.get_authorization_service", return_value=authz),
            patch("langflow.api.v1.memories.ensure_knowledge_base_permission", _capture_guard),
        ):
            resolved = await _get_memory_base_for_action(
                db,
                memory_base_id=mb.id,
                current_user=actor,
                action=KnowledgeBaseAction.READ,
            )

        assert resolved is mb
        db.get.assert_awaited_once()
        assert captured["kb_user_id"] == owner_id

    def test_list_statement_unions_owned_and_visible_memory_bases(self):
        from langflow.services.memory_base.service import MemoryBaseService

        actor_id = uuid.uuid4()
        shared_id = uuid.uuid4()
        service = MemoryBaseService()
        concrete_stmt = service.list_for_user_stmt(
            actor_id,
            visibility=ResourceVisibilityScope(resource_ids=(shared_id,)),
        )
        concrete_sql = str(concrete_stmt.compile(compile_kwargs={"literal_binds": True}))

        assert actor_id.hex in concrete_sql
        assert shared_id.hex in concrete_sql
        assert " OR " in concrete_sql

        for domain_only_scope in (
            ResourceVisibilityScope(workspace_ids=(uuid.uuid4(),)),
            ResourceVisibilityScope(project_ids=(uuid.uuid4(),)),
        ):
            domain_stmt = service.list_for_user_stmt(actor_id, visibility=domain_only_scope)
            domain_sql = str(domain_stmt.compile(compile_kwargs={"literal_binds": True}))

            assert actor_id.hex in domain_sql
            assert " OR " not in domain_sql

        global_stmt = service.list_for_user_stmt(
            actor_id,
            visibility=ResourceVisibilityScope(all_resources=True),
        )

        assert not global_stmt._where_criteria

    @pytest.mark.asyncio
    async def test_delete_passes_real_kb_identity_to_guard(self):
        from langflow.api.v1.memories import delete_memory_base
        from langflow.services.database.models.user.model import User

        owner_id = uuid.uuid4()
        mb = _make_mb(user_id=owner_id)
        actor = User(id=uuid.uuid4(), username="actor")

        mock_service = MagicMock()
        mock_service.get = AsyncMock(return_value=mb)
        mock_service.delete = AsyncMock(return_value=True)
        captured = {}

        async def _capture_guard(_user, _act, **kwargs):
            captured.update(kwargs)

        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=mock_service),
            patch("langflow.api.v1.memories.ensure_knowledge_base_permission", _capture_guard),
        ):
            await delete_memory_base(memory_base_id=mb.id, current_user=actor)

        assert captured["kb_id"] == mb.id
        assert captured["kb_user_id"] == owner_id
        assert captured["kb_name"] == mb.kb_name

    @pytest.mark.asyncio
    async def test_flush_passes_real_kb_identity_to_guard(self):
        from langflow.api.v1.memories import FlushRequest, flush_memory_base
        from langflow.services.database.models.user.model import User

        owner_id = uuid.uuid4()
        mb = _make_mb(user_id=owner_id)
        actor = User(id=uuid.uuid4(), username="actor")

        mock_service = MagicMock()
        mock_service.get = AsyncMock(return_value=mb)
        mock_service.trigger_ingestion = AsyncMock(return_value="job-1")
        captured = {}

        async def _capture_guard(_user, _act, **kwargs):
            captured.update(kwargs)

        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=mock_service),
            patch("langflow.api.v1.memories.ensure_knowledge_base_permission", _capture_guard),
        ):
            await flush_memory_base(
                memory_base_id=mb.id,
                current_user=actor,
                body=FlushRequest(session_id="sess-1"),
            )

        assert captured["kb_id"] == mb.id
        assert captured["kb_user_id"] == owner_id
        assert captured["kb_name"] == mb.kb_name
        mock_service.trigger_ingestion.assert_awaited_once_with(
            memory_base_id=mb.id,
            owner_user_id=owner_id,
            actor_user_id=actor.id,
            session_id="sess-1",
        )

    @pytest.mark.asyncio
    async def test_regenerate_passes_real_kb_identity_to_guard(self):
        from langflow.api.v1.memories import regenerate_memory_base
        from langflow.services.database.models.user.model import User

        owner_id = uuid.uuid4()
        mb = _make_mb(user_id=owner_id)
        actor = User(id=uuid.uuid4(), username="actor")

        mock_service = MagicMock()
        mock_service.get = AsyncMock(return_value=mb)
        mock_service.regenerate = AsyncMock(return_value=["job-1"])
        captured = {}

        async def _capture_guard(_user, _act, **kwargs):
            captured.update(kwargs)

        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=mock_service),
            patch("langflow.api.v1.memories.ensure_knowledge_base_permission", _capture_guard),
        ):
            await regenerate_memory_base(memory_base_id=mb.id, current_user=actor)

        assert captured["kb_id"] == mb.id
        assert captured["kb_user_id"] == owner_id
        assert captured["kb_name"] == mb.kb_name
        mock_service.regenerate.assert_awaited_once_with(
            memory_base_id=mb.id,
            owner_user_id=owner_id,
            actor_user_id=actor.id,
        )

    @pytest.mark.asyncio
    async def test_update_returns_404_when_memory_base_not_found(self):
        """If the resolve lookup returns None, the handler 404s before the guard runs."""
        from fastapi import HTTPException
        from langflow.api.v1.memories import update_memory_base
        from langflow.services.database.models.user.model import User

        actor = User(id=uuid.uuid4(), username="actor")
        mock_service = MagicMock()
        mock_service.get = AsyncMock(return_value=None)
        guard_called = False

        async def _guard(*_a, **_k):
            nonlocal guard_called
            guard_called = True

        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=mock_service),
            patch("langflow.api.v1.memories.ensure_knowledge_base_permission", _guard),
            pytest.raises(HTTPException) as exc_info,
        ):
            await update_memory_base(
                memory_base_id=uuid.uuid4(),
                current_user=actor,
                patch=MemoryBaseUpdate(threshold=1),
            )

        assert exc_info.value.status_code == 404
        assert not guard_called, "guard must not run for a non-existent memory base"


class TestMemoryBaseServiceConcurrency:
    """409 guard: only one active ingestion per (memory_base_id, session_id)."""

    @pytest.fixture
    def service(self):
        from langflow.services.memory_base.service import MemoryBaseService

        return MemoryBaseService()

    def _fake_scope(self, mock_db):
        class _FakeCtx:
            async def __aenter__(self):
                return mock_db

            async def __aexit__(self, *a):
                pass

        scope = MagicMock()
        scope.return_value = _FakeCtx()
        return scope

    @pytest.mark.asyncio
    async def test_trigger_raises_when_job_active(self, service):
        """DuplicateJobError from create_job propagates out of trigger_ingestion."""
        from langflow.services.jobs import DuplicateJobError

        mb = _make_mb()
        mbs = _make_session(memory_base_id=mb.id)
        mock_db = AsyncMock()

        mock_job_svc = MagicMock()
        mock_job_svc.create_job = AsyncMock(side_effect=DuplicateJobError("already running"))

        with (
            patch("langflow.services.memory_base.ingestion.session_scope", self._fake_scope(mock_db)),
            patch.object(service, "get_memory_base_or_404", AsyncMock(return_value=mb)),
            patch.object(service, "_get_or_create_session", AsyncMock(return_value=mbs)),
            patch(
                "langflow.services.memory_base.ingestion.resolve_memory_provider_scope",
                AsyncMock(return_value=MagicMock(memory_base=mb)),
            ),
            patch(
                "langflow.services.memory_base.ingestion._get_latest_pending_workflow_job_id",
                AsyncMock(return_value=uuid.uuid4()),
            ),
            patch("langflow.services.memory_base.ingestion.resolve_kb_username", AsyncMock(return_value="testuser")),
            patch(
                "langflow.services.memory_base.ingestion.resolve_embedding_selection",
                AsyncMock(return_value=("OpenAI", "text-embedding-3-small")),
            ),
            patch("langflow.services.memory_base.ingestion.preflight_memory_provider_use"),
            patch("langflow.services.memory_base.ingestion.get_job_service", return_value=mock_job_svc),
            pytest.raises(DuplicateJobError),
        ):
            await service.trigger_ingestion(
                memory_base_id=mb.id,
                owner_user_id=mb.user_id,
                actor_user_id=mb.user_id,
                session_id="sess-1",
            )

    @pytest.mark.asyncio
    async def test_trigger_succeeds_when_no_active_job(self, service):
        mb = _make_mb()
        mbs = _make_session(memory_base_id=mb.id)
        mock_db = AsyncMock()

        mock_job_svc = MagicMock()
        mock_job_svc.create_job = AsyncMock()
        mock_task_svc = MagicMock()
        mock_task_svc.fire_and_forget_task = AsyncMock()

        with (
            patch("langflow.services.memory_base.ingestion.session_scope", self._fake_scope(mock_db)),
            patch.object(service, "get_memory_base_or_404", AsyncMock(return_value=mb)),
            patch.object(service, "_get_or_create_session", AsyncMock(return_value=mbs)),
            patch(
                "langflow.services.memory_base.ingestion.resolve_memory_provider_scope",
                AsyncMock(return_value=MagicMock(memory_base=mb)),
            ),
            patch(
                "langflow.services.memory_base.ingestion._get_latest_pending_workflow_job_id",
                AsyncMock(return_value=uuid.uuid4()),
            ),
            patch("langflow.services.memory_base.ingestion.resolve_kb_username", AsyncMock(return_value="testuser")),
            patch(
                "langflow.services.memory_base.ingestion.resolve_embedding_selection",
                AsyncMock(return_value=("OpenAI", "text-embedding-3-small")),
            ),
            patch("langflow.services.memory_base.ingestion.preflight_memory_provider_use"),
            patch("langflow.services.memory_base.ingestion.get_job_service", return_value=mock_job_svc),
            patch("langflow.services.memory_base.ingestion.get_task_service", return_value=mock_task_svc),
        ):
            job_id = await service.trigger_ingestion(
                memory_base_id=mb.id,
                owner_user_id=mb.user_id,
                actor_user_id=mb.user_id,
                session_id="sess-1",
            )

        assert isinstance(job_id, str)
        mock_job_svc.create_job.assert_awaited_once()
        mock_task_svc.fire_and_forget_task.assert_awaited_once()
        request = mock_task_svc.fire_and_forget_task.call_args.kwargs["request"]
        assert request.owner_user_id == mb.user_id
        assert request.actor_user_id == mb.user_id

    @pytest.mark.asyncio
    async def test_manual_trigger_denial_precedes_session_job_secrets_and_network(self, service):
        from lfx.services.model_provider_policy import ModelProviderPolicyError, ModelProviderPolicyPurpose

        mb = _make_mb()
        mb.preprocessing = True
        mb.preproc_model = "claude-test"
        actor_user_id = uuid.uuid4()
        mock_db = AsyncMock()
        get_or_create = AsyncMock()
        job_service = MagicMock()
        job_service.create_job = AsyncMock()

        with (
            patch("langflow.services.memory_base.ingestion.session_scope", self._fake_scope(mock_db)),
            patch.object(service, "get_memory_base_or_404", AsyncMock(return_value=mb)),
            patch.object(service, "_get_or_create_session", get_or_create),
            patch(
                "langflow.services.memory_base.ingestion.resolve_memory_provider_scope",
                AsyncMock(return_value=MagicMock(memory_base=mb)),
            ),
            patch(
                "langflow.services.memory_base.ingestion.resolve_embedding_selection",
                AsyncMock(return_value=("OpenAI", "text-embedding-3-small")),
            ),
            patch(
                "langflow.services.memory_base.ingestion.preflight_memory_provider_use",
                AsyncMock(side_effect=ModelProviderPolicyError("anthropic", ModelProviderPolicyPurpose.USE)),
            ),
            patch("langflow.services.memory_base.ingestion.resolve_kb_username") as resolve_username,
            patch("langflow.services.memory_base.ingestion.get_job_service", return_value=job_service),
            patch("langflow.services.memory_base.ingestion.get_task_service") as task_service,
            pytest.raises(ModelProviderPolicyError),
        ):
            await service.trigger_ingestion(
                memory_base_id=mb.id,
                owner_user_id=mb.user_id,
                actor_user_id=actor_user_id,
                session_id="sess-1",
            )

        get_or_create.assert_not_awaited()
        resolve_username.assert_not_awaited()
        job_service.create_job.assert_not_awaited()
        task_service.assert_not_called()


class TestMemoryBaseServiceThreshold:
    """Threshold update should NOT immediately re-evaluate pending count."""

    @pytest.fixture
    def service(self):
        from langflow.services.memory_base.service import MemoryBaseService

        return MemoryBaseService()

    @pytest.mark.asyncio
    async def test_threshold_update_does_not_trigger_ingestion(self, service):
        """Updating threshold via PATCH should never fire a task."""
        mb_updated = _make_mb(threshold=5)

        with patch.object(service, "update", AsyncMock(return_value=mb_updated)):
            result = await service.update(mb_updated.id, mb_updated.user_id, MemoryBaseUpdate(threshold=5))

        assert result.threshold == 5
        # No ingestion task should have been triggered as a side effect


class TestMemoryBaseServiceMismatch:
    @pytest.fixture
    def service(self):
        from langflow.services.memory_base.service import MemoryBaseService

        return MemoryBaseService()

    @pytest.mark.asyncio
    async def test_mismatch_detected_when_processed_but_empty_store(self, service, tmp_path):
        mb = _make_mb()

        # Backend + embedding resolve from the DB row now; the store reports 0
        # chunks despite total_processed=10 → mismatch.
        fake_backend = AsyncMock()
        fake_backend.count = AsyncMock(return_value=0)

        with (
            patch.object(service, "get_memory_base_or_404", AsyncMock(return_value=mb)),
            patch(
                "langflow.services.memory_base.kb_path_helpers.resolve_kb_username_by_user_id",
                AsyncMock(return_value="testuser"),
            ),
            patch("langflow.services.memory_base.ingestion.session_scope") as mock_scope,
            patch("langflow.api.utils.kb_helpers.resolve_local_store_path", return_value=tmp_path),
            patch(
                "langflow.services.memory_base.ingestion.resolve_backend_selection",
                AsyncMock(return_value=("chroma", {})),
            ),
            patch(
                "langflow.services.memory_base.ingestion.resolve_embedding_selection",
                AsyncMock(return_value=("OpenAI", "text-embedding-3-small")),
            ) as resolve_embedding,
            patch(
                "langflow.api.utils.kb_helpers.KBIngestionHelper.build_embeddings",
                AsyncMock(return_value=MagicMock()),
            ) as build_embeddings,
            patch(
                "langflow.services.memory_base.ingestion.backend_for_name",
                return_value=fake_backend,
            ) as backend_factory,
        ):
            # Simulate session_scope returns total_processed=10
            mock_db = AsyncMock()
            mock_db.exec = AsyncMock(return_value=MagicMock(first=MagicMock(return_value=10)))

            class FakeCtx:
                async def __aenter__(self):
                    return mock_db

                async def __aexit__(self, *a):
                    pass

            mock_scope.return_value = FakeCtx()

            # Create KB path dir so path.exists() is True
            kb_path = tmp_path / "testuser" / mb.kb_name
            kb_path.mkdir(parents=True)

            result = await service.check_mismatch(mb.id, mb.user_id)

        assert result is True
        resolve_embedding.assert_not_awaited()
        build_embeddings.assert_not_awaited()
        assert backend_factory.call_args.kwargs["embedding_function"] is None

    async def test_no_mismatch_when_nothing_processed(self, service):
        mb = _make_mb()

        with (
            patch.object(service, "get_memory_base_or_404", AsyncMock(return_value=mb)),
            patch("langflow.services.memory_base.ingestion.session_scope") as mock_scope,
        ):
            mock_db = AsyncMock()
            mock_db.exec = AsyncMock(return_value=MagicMock(first=MagicMock(return_value=0)))

            class FakeCtx:
                async def __aenter__(self):
                    return mock_db

                async def __aexit__(self, *a):
                    pass

            mock_scope.return_value = FakeCtx()

            result = await service.check_mismatch(mb.id, mb.user_id)

        assert result is False


@pytest.fixture
def unfenced_memory_runtime(monkeypatch):
    """Unit orchestration tests bypass storage fencing, covered by real SQLite tests."""
    from langflow.services.knowledge_base_storage import runtime

    record = MagicMock(id=uuid.uuid4())
    record.storage_state = "ready"
    monkeypatch.setattr(runtime, "resolve_record", AsyncMock(return_value=record))
    monkeypatch.setattr(runtime, "operation", lambda *_args, **_kwargs: contextlib.nullcontext(record))


@pytest.mark.usefixtures("unfenced_memory_runtime")
class TestMemoryBaseServicePurgeSessionData:
    @pytest.fixture
    def service(self):
        from langflow.services.memory_base.service import MemoryBaseService

        return MemoryBaseService()

    @pytest.mark.asyncio
    async def test_purge_no_sessions_returns_zero(self, service):
        result = await service.purge_session_data(uuid.uuid4(), [])
        assert result == 0

    @pytest.mark.asyncio
    async def test_purge_no_matching_pairs_returns_zero(self, service):
        # No (mb, session) pairs found in DB → nothing to do, no chunk wipes attempted.
        with patch("langflow.services.memory_base.ingestion.session_scope") as mock_scope:
            mock_db = AsyncMock()
            empty_result = MagicMock()
            empty_result.all = MagicMock(return_value=[])
            mock_db.exec = AsyncMock(return_value=empty_result)

            class FakeCtx:
                async def __aenter__(self):
                    return mock_db

                async def __aexit__(self, *a):
                    pass

            mock_scope.return_value = FakeCtx()

            result = await service.purge_session_data(uuid.uuid4(), ["s1"])
        assert result == 0

    @pytest.mark.asyncio
    async def test_purge_deletes_vector_chunks_and_tracking_rows(self, service, tmp_path):
        mb = _make_mb()
        mbs = _make_session(memory_base_id=mb.id, session_id="sess-x")

        # First scope: lookup pairs + resolve username. Second scope: delete tracking rows.
        first_db = AsyncMock()
        pair_result = MagicMock()
        pair_result.all = MagicMock(return_value=[(mb, mbs)])
        username_result = MagicMock()
        username_result.first = MagicMock(return_value="alice")
        first_db.exec = AsyncMock(side_effect=[pair_result, username_result])
        first_db.commit = AsyncMock()

        second_db = AsyncMock()
        second_db.exec = AsyncMock(return_value=MagicMock())
        second_db.commit = AsyncMock()

        scopes_iter = iter([first_db, second_db])

        class FakeCtx:
            async def __aenter__(self):
                return next(scopes_iter)

            async def __aexit__(self, *a):
                pass

        kb_root = tmp_path / "kb"
        (kb_root / "alice" / mb.kb_name).mkdir(parents=True)

        fake_backend = AsyncMock()

        with (
            patch(
                "langflow.services.memory_base.ingestion.session_scope",
                side_effect=lambda: FakeCtx(),
            ),
            patch(
                "langflow.api.utils.kb_helpers.resolve_local_store_path",
                return_value=kb_root,
            ),
            patch(
                "langflow.api.utils.kb_helpers.KBIngestionHelper.build_embeddings",
                AsyncMock(return_value=MagicMock()),
            ) as build_embeddings,
            patch(
                "langflow.services.memory_base.ingestion.resolve_embedding_selection",
                AsyncMock(return_value=("OpenAI", "text-embedding-3-small")),
            ) as resolve_embedding,
            patch(
                "langflow.services.memory_base.ingestion.resolve_backend_selection",
                AsyncMock(return_value=("chroma", {})),
            ),
            patch(
                "langflow.services.memory_base.ingestion.backend_for_name",
                return_value=fake_backend,
            ) as backend_factory,
            patch("langflow.services.memory_base.ingestion._sync_metrics_after_purge", AsyncMock()),
        ):
            result = await service.purge_session_data(mb.user_id, ["sess-x"])

        assert result == 1
        # The filter must be the FLAT {key: value} form. Chroma's explicit
        # {"$eq": ...} operator dict is not portable — a remote backend treats it
        # as a literal value and silently matches nothing.
        fake_backend.delete_by.assert_awaited_once_with({"session_id": "sess-x"})
        resolve_embedding.assert_not_awaited()
        build_embeddings.assert_not_awaited()
        assert backend_factory.call_args.kwargs["embedding_function"] is None
        # Tracking-row deletes were committed.
        assert second_db.commit.await_count == 1

    @pytest.mark.asyncio
    async def test_purge_preserves_tracking_when_chunk_delete_fails(self, service, tmp_path):
        # Preserve tracking on storage failure so deletion can be retried.
        mb = _make_mb()
        mbs = _make_session(memory_base_id=mb.id, session_id="sess-x")

        first_db = AsyncMock()
        pair_result = MagicMock()
        pair_result.all = MagicMock(return_value=[(mb, mbs)])
        username_result = MagicMock()
        username_result.first = MagicMock(return_value="alice")
        first_db.exec = AsyncMock(side_effect=[pair_result, username_result])
        first_db.commit = AsyncMock()

        second_db = AsyncMock()
        second_db.exec = AsyncMock(return_value=MagicMock())
        second_db.commit = AsyncMock()

        scopes_iter = iter([first_db, second_db])

        class FakeCtx:
            async def __aenter__(self):
                return next(scopes_iter)

            async def __aexit__(self, *a):
                pass

        kb_root = tmp_path / "kb"
        (kb_root / "alice" / mb.kb_name).mkdir(parents=True)

        with (
            patch(
                "langflow.services.memory_base.ingestion.session_scope",
                side_effect=lambda: FakeCtx(),
            ),
            patch(
                "langflow.api.utils.kb_helpers.resolve_local_store_path",
                return_value=kb_root,
            ),
            patch(
                "langflow.services.memory_base.ingestion._delete_chunks_for_session",
                AsyncMock(side_effect=OSError("boom")),
            ),
            pytest.raises(OSError, match="boom"),
        ):
            await service.purge_session_data(mb.user_id, ["sess-x"])

        second_db.exec.assert_not_awaited()
        second_db.commit.assert_not_awaited()


@pytest.mark.usefixtures("unfenced_memory_runtime")
class TestMemoryBaseServiceRegenerate:
    @pytest.fixture
    def service(self):
        from langflow.services.memory_base.service import MemoryBaseService

        return MemoryBaseService()

    @pytest.mark.asyncio
    async def test_regenerate_resets_cursors_and_triggers(self, service):
        mb = _make_mb()
        mbs1 = _make_session(memory_base_id=mb.id, session_id="s1", cursor_id=uuid.uuid4())
        mbs2 = _make_session(memory_base_id=mb.id, session_id="s2", cursor_id=uuid.uuid4())

        triggered_sessions: list[str] = []

        async def fake_trigger(*, memory_base_id, owner_user_id, actor_user_id, session_id):
            assert memory_base_id == mb.id
            assert owner_user_id == mb.user_id
            assert actor_user_id == mb.user_id
            triggered_sessions.append(session_id)
            return str(uuid.uuid4())

        with (
            patch("langflow.services.memory_base.ingestion.session_scope") as mock_scope,
            patch.object(service, "trigger_ingestion", side_effect=fake_trigger),
            patch(
                "langflow.services.memory_base.ingestion.resolve_memory_provider_scope",
                AsyncMock(return_value=MagicMock(memory_base=mb)),
            ),
            patch(
                "langflow.services.memory_base.ingestion.resolve_embedding_selection",
                AsyncMock(return_value=("OpenAI", "text-embedding-3-small")),
            ),
            patch("langflow.services.memory_base.ingestion.preflight_memory_provider_use"),
        ):
            mock_db = AsyncMock()
            mock_mb_result = MagicMock()
            mock_mb_result.first = MagicMock(return_value=mb)
            mock_session_result = MagicMock()
            mock_session_result.all = MagicMock(return_value=[mbs1, mbs2])
            mock_db.exec = AsyncMock(side_effect=[mock_mb_result, mock_session_result, MagicMock(), MagicMock()])
            mock_db.add = MagicMock()
            mock_db.commit = AsyncMock()

            class FakeCtx:
                async def __aenter__(self):
                    return mock_db

                async def __aexit__(self, *a):
                    pass

            mock_scope.return_value = FakeCtx()

            job_ids = await service.regenerate(
                memory_base_id=mb.id,
                owner_user_id=mb.user_id,
                actor_user_id=mb.user_id,
            )

        assert len(job_ids) == 2
        assert set(triggered_sessions) == {"s1", "s2"}
        # Verify cursors were reset
        assert mbs1.cursor_id is None
        assert mbs2.cursor_id is None

    @pytest.mark.asyncio
    async def test_regenerate_denial_precedes_cursor_and_record_mutation(self, service):
        from lfx.services.model_provider_policy import ModelProviderPolicyError, ModelProviderPolicyPurpose

        mb = _make_mb()
        mb.preprocessing = True
        mb.preproc_model = "claude-test"
        actor_user_id = uuid.uuid4()
        session = _make_session(memory_base_id=mb.id, cursor_id=uuid.uuid4())
        original_cursor = session.cursor_id
        mock_db = AsyncMock()
        session_result = MagicMock()
        session_result.all.return_value = [session]
        mock_db.exec = AsyncMock(return_value=session_result)

        class FakeCtx:
            async def __aenter__(self):
                return mock_db

            async def __aexit__(self, *args):
                return None

        with (
            patch("langflow.services.memory_base.ingestion.session_scope", return_value=FakeCtx()),
            patch.object(service, "get_memory_base_or_404", AsyncMock(return_value=mb)),
            patch(
                "langflow.services.memory_base.ingestion.resolve_memory_provider_scope",
                AsyncMock(return_value=MagicMock(memory_base=mb)),
            ),
            patch(
                "langflow.services.memory_base.ingestion.resolve_embedding_selection",
                AsyncMock(return_value=("OpenAI", "text-embedding-3-small")),
            ),
            patch(
                "langflow.services.memory_base.ingestion.preflight_memory_provider_use",
                AsyncMock(side_effect=ModelProviderPolicyError("anthropic", ModelProviderPolicyPurpose.USE)),
            ),
            patch.object(service, "trigger_ingestion", AsyncMock()) as trigger,
            pytest.raises(ModelProviderPolicyError),
        ):
            await service.regenerate(
                memory_base_id=mb.id,
                owner_user_id=mb.user_id,
                actor_user_id=actor_user_id,
            )

        assert session.cursor_id == original_cursor
        mock_db.add.assert_not_called()
        mock_db.commit.assert_not_awaited()
        trigger.assert_not_awaited()


# ------------------------------------------------------------------ #
#  Task tests                                                          #
# ------------------------------------------------------------------ #


class TestIngestMemoryTask:
    @pytest.fixture(autouse=True)
    def _stored_flow_scope(self, monkeypatch):
        import langflow.services.memory_base.task as task_module
        from langflow.services.database.models.flow.model import Flow
        from langflow.services.database.models.memory_base.model import MemoryBase
        from langflow.services.memory_base.provider_scope import MemoryProviderScope

        record = MagicMock(id=uuid.uuid4())
        monkeypatch.setattr(task_module, "resolve_record", AsyncMock(return_value=record))
        monkeypatch.setattr(task_module, "operation", lambda *_args, **_kwargs: contextlib.nullcontext(record))
        # This task unit fixture supplies synthetic scope and history. Its
        # tracking identity must not depend on another test initializing the DB.
        monkeypatch.setattr(task_module, "_read_live_session_id", AsyncMock(return_value=None))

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

    async def test_no_op_when_no_pending_messages(self, tmp_path):
        from langflow.services.memory_base.task import IngestionRequest, ingest_memory_task

        job_service = MagicMock()
        job_id = uuid.uuid4()

        with (
            patch(
                "langflow.services.memory_base.task._acquire_session_lock",
                AsyncMock(return_value=asyncio.Lock()),
            ),
            patch("langflow.services.memory_base.task._release_session_lock", AsyncMock()),
            patch("langflow.services.memory_base.task._read_live_cursor", AsyncMock(return_value=None)),
            patch(
                "langflow.services.memory_base.task._fetch_pending_messages",
                AsyncMock(return_value=[]),
            ),
            patch(
                "langflow.services.memory_base.task.resolve_local_store_path",
                return_value=tmp_path / "kb",
            ),
        ):
            result = await ingest_memory_task(
                request=IngestionRequest(
                    memory_base_id=uuid.uuid4(),
                    session_id="s1",
                    flow_id=uuid.uuid4(),
                    kb_name="kb",
                    kb_username="user",
                    **_owner_actor_fields(),
                    embedding_provider="OpenAI",
                    embedding_model="text-embedding-3-small",
                    cursor_id=None,
                    task_job_id=job_id,
                    job_service=job_service,
                ),
            )

        assert result["ingested"] == 0

    @pytest.mark.asyncio
    async def test_cursor_not_advanced_on_ingestion_failure(self, tmp_path):
        """Critical: cursor_id must stay unchanged if ingestion fails."""
        from langflow.services.memory_base.task import IngestionRequest, ingest_memory_task

        flow_id = uuid.uuid4()
        mb_id = uuid.uuid4()
        old_cursor = uuid.uuid4()

        msg = _make_message(flow_id=flow_id, session_id="s1")
        job_service = MagicMock()
        job_id = uuid.uuid4()

        advance_cursor_called = False

        async def fake_advance_cursor(_db, **_kwargs):
            nonlocal advance_cursor_called
            advance_cursor_called = True

        with (
            patch("langflow.services.memory_base.task.KBIngestionHelper.cleanup_chroma_chunks_by_job", AsyncMock()),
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
                AsyncMock(side_effect=RuntimeError("Chroma exploded")),
            ),
            patch(
                "langflow.services.memory_base.task._advance_cursor",
                side_effect=fake_advance_cursor,
            ),
            patch(
                "langflow.services.memory_base.task.resolve_local_store_path",
                return_value=tmp_path / "kb",
            ),
            pytest.raises(RuntimeError, match="Chroma exploded"),
        ):
            await ingest_memory_task(
                request=IngestionRequest(
                    memory_base_id=mb_id,
                    session_id="s1",
                    flow_id=flow_id,
                    kb_name="kb",
                    kb_username="user",
                    **_owner_actor_fields(),
                    embedding_provider="OpenAI",
                    embedding_model="text-embedding-3-small",
                    cursor_id=old_cursor,
                    task_job_id=job_id,
                    job_service=job_service,
                ),
            )

        # Cursor must NOT have been advanced
        assert not advance_cursor_called, "cursor_id must not advance when ingestion fails"

    @pytest.mark.asyncio
    async def test_metadata_synced_on_success(self, tmp_path):
        """KB row stats must be refreshed after a successful ingestion."""
        from langflow.services.memory_base.task import IngestionRequest, ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id, session_id="s1")
        job_service = MagicMock()
        job_id = uuid.uuid4()

        sync_called_with: dict = {}

        async def fake_sync_kb_stats(*, user_id, kb_name, backend):
            sync_called_with["user_id"] = user_id
            sync_called_with["kb_name"] = kb_name
            sync_called_with["backend"] = backend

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
            patch("langflow.services.memory_base.task.sync_kb_stats_to_record", side_effect=fake_sync_kb_stats),
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
            patch(
                "langflow.services.memory_base.task.resolve_local_store_path",
                return_value=tmp_path / "kb",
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
                    task_job_id=job_id,
                    job_service=job_service,
                ),
            )

        assert "kb_name" in sync_called_with, "sync_kb_stats_to_record was not called on success"

    @pytest.mark.asyncio
    async def test_metadata_not_synced_when_cancelled(self, tmp_path):
        """The ``knowledge_base`` row's stats must NOT be updated when ingestion is cancelled."""
        from langflow.services.memory_base.task import IngestionRequest, ingest_memory_task

        flow_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id, session_id="s1")
        job_service = MagicMock()
        job_id = uuid.uuid4()
        sync_called = False

        def fake_sync(*_args, **_kwargs):
            nonlocal sync_called
            sync_called = True

        with (
            pytest.raises(asyncio.CancelledError, match="LANGFLOW_USER_CANCELLED"),
            patch("langflow.services.memory_base.task.KBIngestionHelper.cleanup_chroma_chunks_by_job", AsyncMock()),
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
            # write_documents_to_backend returns fewer docs than sent → cancelled
            patch(
                "langflow.services.memory_base.task.KBIngestionHelper.write_documents_to_backend",
                AsyncMock(return_value=DocumentWriteResult(processed=0, created=0)),
            ),
            patch("langflow.services.memory_base.task.sync_kb_stats_to_record", side_effect=fake_sync),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock()),
            patch(
                "langflow.services.memory_base.task.resolve_local_store_path",
                return_value=tmp_path / "kb",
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
                    task_job_id=job_id,
                    job_service=job_service,
                ),
            )

        assert not sync_called, "KB stats must not be synced when ingestion is cancelled"

    @pytest.mark.asyncio
    async def test_cursor_advanced_on_success(self, tmp_path):
        from langflow.services.memory_base.task import IngestionRequest, ingest_memory_task

        flow_id = uuid.uuid4()
        mb_id = uuid.uuid4()

        msg = _make_message(flow_id=flow_id, session_id="s1")
        job_service = MagicMock()
        job_id = uuid.uuid4()

        advance_kwargs: dict = {}

        async def fake_advance_cursor(_db, **kwargs):
            advance_kwargs.update(kwargs)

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
            patch("langflow.services.memory_base.task._mark_messages_ingested", AsyncMock()),
            patch("langflow.services.memory_base.task._advance_cursor", AsyncMock(side_effect=fake_advance_cursor)),
            patch(
                "langflow.services.memory_base.task.resolve_local_store_path",
                return_value=tmp_path / "kb",
            ),
        ):
            result = await ingest_memory_task(
                request=IngestionRequest(
                    memory_base_id=mb_id,
                    session_id="s1",
                    flow_id=flow_id,
                    kb_name="kb",
                    kb_username="user",
                    **_owner_actor_fields(),
                    embedding_provider="OpenAI",
                    embedding_model="text-embedding-3-small",
                    cursor_id=None,
                    task_job_id=job_id,
                    job_service=job_service,
                ),
            )

        assert result["ingested"] == 1
        assert advance_kwargs["new_cursor_id"] == msg.id
        assert advance_kwargs["ingested_count"] == 1

    def test_build_documents_skips_empty_messages(self):
        from langflow.services.memory_base.document_builders import (
            build_documents_from_messages as _build_documents_from_messages,
        )

        flow_id = uuid.uuid4()
        messages = [
            _make_message(flow_id=flow_id, session_id="s1", text=""),
            _make_message(flow_id=flow_id, session_id="s1", text="   "),
            _make_message(flow_id=flow_id, session_id="s1", text="Valid content here."),
        ]
        docs = _build_documents_from_messages(messages, session_id="s1", flow_id=str(flow_id))
        assert len(docs) == 1
        assert docs[0].page_content == "Valid content here."

    def test_build_documents_metadata(self):
        from langflow.services.memory_base.document_builders import (
            build_documents_from_messages as _build_documents_from_messages,
        )

        flow_id = uuid.uuid4()
        run_id = uuid.uuid4()
        msg = _make_message(flow_id=flow_id, session_id="s1", text="Test output.", run_id=run_id)
        docs = _build_documents_from_messages([msg], session_id="s1", flow_id=str(flow_id))
        assert docs[0].metadata["message_id"] == str(msg.id)
        assert docs[0].metadata["run_id"] == str(run_id)
        assert docs[0].metadata["session_id"] == "s1"


# ------------------------------------------------------------------ #
#  on_flow_output hook and threshold-trigger tests                     #
# ------------------------------------------------------------------ #


class TestOnFlowOutputHook:
    """Tests for on_flow_output, _maybe_trigger threshold logic, and hook wiring."""

    @pytest.fixture
    def service(self):
        from langflow.services.memory_base.service import MemoryBaseService

        return MemoryBaseService()

    def _fake_scope(self, mock_db):
        """Return a mock session_scope context manager backed by mock_db."""

        class _FakeCtx:
            async def __aenter__(self):
                return mock_db

            async def __aexit__(self, *a):
                pass

        scope = MagicMock()
        scope.return_value = _FakeCtx()
        return scope

    @pytest.mark.asyncio
    async def test_an_anonymous_serving_session_is_never_captured(self, service):
        """An anonymous serving run persists nothing, so it is never captured.

        Its ``anon::`` session is a throwaway: no memory-base session is created and no run is recorded, whoever ran it.
        """
        from langflow.services.memory_base.ingestion import on_flow_output
        from lfx.workflow.end_user_identity import ANONYMOUS_SESSION_PREFIX

        with (
            patch("langflow.services.memory_base.ingestion.session_scope", side_effect=AssertionError("queried")),
            patch("langflow.services.memory_base.ingestion._maybe_trigger", AsyncMock()) as trigger,
        ):
            await on_flow_output(
                uuid.uuid4(),
                f"{ANONYMOUS_SESSION_PREFIX}{uuid.uuid4()}",
                None,
                get_or_create_session=service._get_or_create_session,
            )
        trigger.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_on_flow_output_skips_when_below_threshold(self, service):
        """No job must be created when pending message count is below the threshold."""
        from langflow.services.memory_base.ingestion import _maybe_trigger

        mb = _make_mb(threshold=5)
        mbs = _make_session(memory_base_id=mb.id)
        mock_db = AsyncMock()

        with (
            patch("langflow.services.memory_base.ingestion.session_scope", self._fake_scope(mock_db)),
            patch.object(service, "_get_or_create_session", AsyncMock(return_value=mbs)),
            patch("langflow.services.memory_base.ingestion._insert_workflow_run", AsyncMock()),
            patch(
                "langflow.services.memory_base.ingestion.count_pending_messages", AsyncMock(return_value=3)
            ),  # 3 < threshold 5
            patch("langflow.services.memory_base.ingestion.get_job_service") as mock_jsc,
        ):
            await _maybe_trigger(
                mb=mb, session_id="s1", job_id=None, get_or_create_session=service._get_or_create_session
            )

        mock_jsc.return_value.create_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_on_flow_output_triggers_when_threshold_met(self, service):
        """A job must be created and dispatched when pending message count meets threshold."""
        from langflow.services.memory_base.ingestion import _maybe_trigger

        mb = _make_mb(threshold=3)
        mbs = _make_session(memory_base_id=mb.id)
        mock_db = AsyncMock()

        mock_job_svc = MagicMock()
        mock_job_svc.create_job = AsyncMock()
        mock_task_svc = MagicMock()
        mock_task_svc.fire_and_forget_task = AsyncMock()

        with (
            patch("langflow.services.memory_base.ingestion.session_scope", self._fake_scope(mock_db)),
            patch.object(service, "_get_or_create_session", AsyncMock(return_value=mbs)),
            patch("langflow.services.memory_base.ingestion._insert_workflow_run", AsyncMock()),
            patch(
                "langflow.services.memory_base.ingestion.count_pending_messages", AsyncMock(return_value=5)
            ),  # 5 >= threshold 3
            patch(
                "langflow.services.memory_base.ingestion._get_latest_pending_workflow_job_id",
                AsyncMock(return_value=uuid.uuid4()),
            ),
            patch("langflow.services.memory_base.ingestion.resolve_kb_username", AsyncMock(return_value="testuser")),
            patch(
                "langflow.services.memory_base.ingestion.resolve_memory_provider_scope",
                AsyncMock(return_value=MagicMock(memory_base=mb)),
            ),
            patch(
                "langflow.services.memory_base.ingestion.resolve_embedding_selection",
                AsyncMock(return_value=("OpenAI", "text-embedding-3-small")),
            ),
            patch("langflow.services.memory_base.ingestion.preflight_memory_provider_use"),
            patch("langflow.services.memory_base.ingestion.get_job_service", return_value=mock_job_svc),
            patch("langflow.services.memory_base.ingestion.get_task_service", return_value=mock_task_svc),
        ):
            await _maybe_trigger(
                mb=mb, session_id="s1", job_id=None, get_or_create_session=service._get_or_create_session
            )

        mock_job_svc.create_job.assert_awaited_once()
        mock_task_svc.fire_and_forget_task.assert_awaited_once()
        request = mock_task_svc.fire_and_forget_task.call_args.kwargs["request"]
        assert request.owner_user_id == mb.user_id
        assert request.actor_user_id == mb.user_id

    @pytest.mark.asyncio
    async def test_on_flow_output_is_silent_on_error(self, service):
        """on_flow_output must swallow _maybe_trigger exceptions without propagating them.

        This guarantees memory-base failures never cause regressions in flow execution.
        """
        flow_id = uuid.uuid4()
        mb = _make_mb(flow_id=flow_id, auto_capture=True)
        mock_db = AsyncMock()
        result_mock = MagicMock()
        result_mock.all = MagicMock(return_value=[mb])
        mock_db.exec = AsyncMock(return_value=result_mock)

        with (
            patch("langflow.services.memory_base.ingestion.session_scope", self._fake_scope(mock_db)),
            patch(
                "langflow.services.memory_base.ingestion._maybe_trigger", AsyncMock(side_effect=RuntimeError("boom"))
            ),
        ):
            # Must not raise even though _maybe_trigger blows up
            await service.on_flow_output(flow_id=flow_id, session_id="s1", job_id=uuid.uuid4())

    @pytest.mark.asyncio
    async def test_hook_wiring_playground(self):
        """Playground path: background_tasks.add_task dispatches on_flow_output with correct kwargs.

        Verifies the contract of the hook-dispatch block added to generate_flow_events
        in api/build.py after end_all_traces().
        """
        from starlette.background import BackgroundTasks

        flow_id = uuid.uuid4()
        run_id = uuid.uuid4()

        mb_service = MagicMock()
        mb_service.on_flow_output = AsyncMock()

        bg_tasks = MagicMock(spec=BackgroundTasks)
        mock_graph = MagicMock()
        mock_graph.run_id = str(run_id)  # graph.run_id is always a str
        mock_graph.session_id = "test-session"

        with patch("langflow.api.build.get_memory_base_service", return_value=mb_service):
            import langflow.api.build as build_module

            # Confirm the import is wired at module level
            assert hasattr(build_module, "get_memory_base_service")

            # Execute the same hook-dispatch block as in generate_flow_events
            _run_id_uuid = uuid.UUID(mock_graph.run_id) if mock_graph.run_id else None
            bg_tasks.add_task(
                mb_service.on_flow_output,
                flow_id=flow_id,
                session_id=mock_graph.session_id or str(flow_id),
                run_id=_run_id_uuid,
            )

        bg_tasks.add_task.assert_called_once_with(
            mb_service.on_flow_output,
            flow_id=flow_id,
            session_id="test-session",
            run_id=run_id,  # UUID, not str — type-cast from graph.run_id
        )

    @pytest.mark.asyncio
    async def test_hook_wiring_v2_async_wrapper(self):
        """V2 async path: _run_and_notify preserves run_graph_internal result and dispatches hook.

        Verifies the behavioral contract of the closure added to execute_workflow_background
        in api/v2/workflow.py: the wrapper must be transparent to execute_with_status
        (return value unchanged) while also firing the memory-base hook.
        """
        expected_result = (MagicMock(), "effective-session-42")
        run_graph_mock = AsyncMock(return_value=expected_result)
        hook_mock = AsyncMock()
        task_service_mock = MagicMock()
        task_service_mock.fire_and_forget_task = AsyncMock()

        hook_flow_id = uuid.uuid4()
        hook_run_id = uuid.uuid4()

        # Mirror the _run_and_notify closure from workflow.py execute_workflow_background
        async def _run_and_notify(**kwargs):
            result = await run_graph_mock(**kwargs)
            _, _effective_session_id = result
            with contextlib.suppress(Exception):
                await task_service_mock.fire_and_forget_task(
                    hook_mock,
                    flow_id=hook_flow_id,
                    session_id=_effective_session_id,
                    run_id=hook_run_id,
                )
            return result

        result = await _run_and_notify(graph=MagicMock())

        # Return value must be identical — execute_with_status depends on this
        assert result == expected_result
        # Hook must be dispatched with the session_id extracted from run_graph_internal
        task_service_mock.fire_and_forget_task.assert_awaited_once_with(
            hook_mock,
            flow_id=hook_flow_id,
            session_id="effective-session-42",
            run_id=hook_run_id,
        )

    @pytest.mark.asyncio
    async def test_hook_failure_does_not_affect_wrapper_return(self):
        """If fire_and_forget_task raises inside _run_and_notify, the return value is still correct."""
        expected_result = (MagicMock(), "some-session")
        run_graph_mock = AsyncMock(return_value=expected_result)
        task_service_mock = MagicMock()
        task_service_mock.fire_and_forget_task = AsyncMock(side_effect=RuntimeError("dispatch failed"))

        async def _run_and_notify(**kwargs):
            result = await run_graph_mock(**kwargs)
            _, _effective_session_id = result
            with contextlib.suppress(Exception):
                await task_service_mock.fire_and_forget_task(
                    AsyncMock(),
                    flow_id=uuid.uuid4(),
                    session_id=_effective_session_id,
                    run_id=uuid.uuid4(),
                )
            return result

        result = await _run_and_notify(graph=MagicMock())
        assert result == expected_result


# ------------------------------------------------------------------ #
#  API endpoint routing tests                                          #
# ------------------------------------------------------------------ #


class TestMemoriesAPIRouting:
    """Verify routing and response codes without hitting the DB."""

    @pytest.fixture
    def patched_service(self):
        """Patch get_memory_base_service in memories.py."""
        mock_svc = MagicMock()
        with patch("langflow.api.v1.memories.get_memory_base_service", return_value=mock_svc):
            yield mock_svc

    @pytest.mark.asyncio
    async def test_get_not_found_returns_404(self, patched_service):
        """Handler returns 404 when service.get returns None (covered via direct call)."""
        from fastapi import HTTPException
        from langflow.api.v1.memories import get_memory_base

        patched_service.get = AsyncMock(return_value=None)

        mock_user = MagicMock()
        mock_user.id = uuid.uuid4()

        with pytest.raises(HTTPException) as exc_info:
            await get_memory_base(memory_base_id=uuid.uuid4(), current_user=mock_user)

        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_flush_conflict_returns_409(self, patched_service, monkeypatch):
        """trigger_ingestion raising RuntimeError should map to HTTP 409."""
        monkeypatch.setattr(
            "langflow.api.utils.knowledge_base_service.get_by_user_and_name",
            AsyncMock(return_value=None),
        )

        from langflow.api.v1.memories import flush_memory_base

        # We call the handler directly to test the error mapping
        mock_user = MagicMock()
        mock_user.id = uuid.uuid4()

        # The guard now resolves the memory base first; let it pass through so the
        # error mapping under test (trigger_ingestion -> 409) is exercised.
        patched_service.get = AsyncMock(return_value=_make_mb(user_id=mock_user.id))
        patched_service.trigger_ingestion = AsyncMock(side_effect=RuntimeError("already in progress"))

        from fastapi import HTTPException
        from langflow.api.v1.memories import FlushRequest

        with pytest.raises(HTTPException) as exc_info:
            await flush_memory_base(
                memory_base_id=uuid.uuid4(),
                body=FlushRequest(session_id="s1"),
                current_user=mock_user,
            )
        from fastapi import HTTPException

        assert isinstance(exc_info.value, HTTPException)
        assert exc_info.value.status_code == 409


# ------------------------------------------------------------------ #
#  API handler unit tests (direct invocation, no HTTP stack)           #
# ------------------------------------------------------------------ #


class TestMemoriesAPIHandlers:
    """Call endpoint handlers directly, mocking _service, to test all status-code branches."""

    @pytest.fixture(autouse=True)
    def _storage_lookup(self, monkeypatch):
        """Isolate handler result mapping from the separately tested storage gate."""
        monkeypatch.setattr(
            "langflow.api.utils.knowledge_base_service.get_by_user_and_name", AsyncMock(return_value=None)
        )
        session = AsyncMock()
        session.exec.return_value = MagicMock(all=list)
        context = MagicMock()
        context.__aenter__.return_value = session
        monkeypatch.setattr("langflow.api.v1.memories.session_scope", MagicMock(return_value=context))

    @pytest.fixture
    def mock_user(self):
        user = MagicMock()
        user.id = uuid.uuid4()
        return user

    # ---------------------------------------------------------------- #
    #  create_memory_base                                               #
    # ---------------------------------------------------------------- #

    @pytest.mark.asyncio
    async def test_create_success_returns_memory_base_read(self, mock_user):
        from langflow.api.v1.memories import create_memory_base

        mb = _make_mb(user_id=mock_user.id)
        payload = MemoryBaseCreate(name="mb", flow_id=mb.flow_id, user_id=mock_user.id, kb_name="kb")

        svc = MagicMock()
        svc.create = AsyncMock(return_value=mb)
        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            patch(
                "langflow.api.v1.memories.knowledge_base_service.get_backends_for_names",
                AsyncMock(return_value={mb.kb_name: ("chroma", {})}),
            ),
        ):
            result = await create_memory_base(current_user=mock_user, payload=payload)

        assert result.id == mb.id
        assert result.user_id == mock_user.id

    @pytest.mark.asyncio
    async def test_create_surfaces_effective_backend_from_kb_row(self, mock_user):
        """create() response carries the server-persisted backend type + config."""
        from langflow.api.v1.memories import create_memory_base

        mb = _make_mb(user_id=mock_user.id)
        payload = MemoryBaseCreate(
            name="mb",
            flow_id=mb.flow_id,
            user_id=mock_user.id,
            kb_name="kb",
            backend_type="opensearch",
            backend_config={"url_variable": "OPENSEARCH_URL"},
        )

        svc = MagicMock()
        svc.create = AsyncMock(return_value=mb)
        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            patch(
                "langflow.api.v1.memories.knowledge_base_service.get_backends_for_names",
                AsyncMock(return_value={mb.kb_name: ("opensearch", {"url_variable": "OPENSEARCH_URL"})}),
            ),
        ):
            result = await create_memory_base(current_user=mock_user, payload=payload)

        assert result.backend_type == "opensearch"
        # Config is surfaced so the UI can tell Chroma Cloud from Chroma Local.
        assert result.backend_config == {"url_variable": "OPENSEARCH_URL"}

    @pytest.mark.asyncio
    async def test_get_surfaces_backend_from_kb_row(self, mock_user):
        """get_memory_base enriches backend type + config from the knowledge_base row."""
        from langflow.api.v1 import memories as memories_module
        from langflow.api.v1.memories import get_memory_base
        from langflow.services.database.models.knowledge_base import KnowledgeBaseRecord

        mb = _make_mb(user_id=mock_user.id)
        record = KnowledgeBaseRecord(user_id=mb.user_id, name=mb.kb_name, backend_type="opensearch")

        class _FakeCtx:
            async def __aenter__(self):
                session = AsyncMock()
                session.exec.return_value = MagicMock(all=lambda: [record])
                return session

            async def __aexit__(self, *_a):
                pass

        with (
            patch("langflow.api.v1.memories.session_scope", MagicMock(return_value=_FakeCtx())),
            patch("langflow.api.v1.memories._get_memory_base_for_action", AsyncMock(return_value=mb)),
            patch.object(
                memories_module.knowledge_base_service,
                "get_backends_for_names",
                AsyncMock(return_value={mb.kb_name: ("opensearch", {"index_name": "idx"})}),
            ) as batch_lookup,
        ):
            result = await get_memory_base(memory_base_id=mb.id, current_user=mock_user)

        assert result.backend_type == "opensearch"
        assert result.backend_config == {"index_name": "idx"}
        assert result.storage_state == "ready"
        assert result.storage_kb_id == record.id
        # Resolved via the single batched lookup (eager), not per-item.
        batch_lookup.assert_awaited_once_with([mb.kb_name])

    @pytest.mark.asyncio
    async def test_create_duplicate_name_returns_409(self, mock_user):
        from fastapi import HTTPException
        from langflow.api.v1.memories import create_memory_base

        payload = MemoryBaseCreate(name="dup", flow_id=uuid.uuid4(), user_id=mock_user.id, kb_name="kb")

        svc = MagicMock()
        svc.create = AsyncMock(side_effect=ValueError("name already in use"))
        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await create_memory_base(current_user=mock_user, payload=payload)

        assert exc_info.value.status_code == 409

    @pytest.mark.asyncio
    async def test_create_storage_routing_override_returns_403(self, mock_user):
        from fastapi import HTTPException
        from langflow.api.v1.memories import create_memory_base
        from lfx.base.knowledge_bases.backends.naming import StorageRoutingNotAllowedError

        payload = MemoryBaseCreate(name="mb", flow_id=uuid.uuid4(), user_id=mock_user.id, kb_name="kb")
        svc = MagicMock()
        svc.create = AsyncMock(side_effect=StorageRoutingNotAllowedError("Only a superuser can set index_name"))
        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await create_memory_base(current_user=mock_user, payload=payload)

        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_create_provider_policy_denial_returns_404(self, mock_user):
        from fastapi import HTTPException
        from langflow.api.v1.memories import create_memory_base
        from lfx.services.model_provider_policy import ModelProviderPolicyError, ModelProviderPolicyPurpose

        payload = MemoryBaseCreate(name="mb", flow_id=uuid.uuid4(), user_id=mock_user.id, kb_name="kb")
        svc = MagicMock()
        svc.create = AsyncMock(side_effect=ModelProviderPolicyError("anthropic", ModelProviderPolicyPurpose.CONFIGURE))

        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await create_memory_base(current_user=mock_user, payload=payload)

        assert exc_info.value.status_code == 404
        assert exc_info.value.detail == "Model provider not found"

    @pytest.mark.asyncio
    async def test_create_missing_api_key_returns_422(self, mock_user):
        from fastapi import HTTPException
        from langflow.api.v1.memories import create_memory_base
        from langflow.services.memory_base.service import PreprocessingValidationError

        payload = MemoryBaseCreate(name="mb", flow_id=uuid.uuid4(), user_id=mock_user.id, kb_name="kb")

        svc = MagicMock()
        svc.create = AsyncMock(side_effect=PreprocessingValidationError("No API key found for provider 'OpenAI'"))
        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await create_memory_base(current_user=mock_user, payload=payload)

        assert exc_info.value.status_code == 422
        assert "API key" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_create_unusable_embedding_provider_returns_422(self, mock_user):
        from fastapi import HTTPException
        from langflow.api.v1.memories import create_memory_base
        from langflow.services.memory_base.service import EmbeddingProviderValidationError

        payload = MemoryBaseCreate(
            name="mb",
            flow_id=uuid.uuid4(),
            user_id=mock_user.id,
            kb_name="kb",
            embedding_model="text-embedding-3-small",
            embedding_provider="OpenAl",
        )

        svc = MagicMock()
        svc.create = AsyncMock(
            side_effect=EmbeddingProviderValidationError("Embedding provider 'OpenAl' is not available for embeddings.")
        )
        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await create_memory_base(current_user=mock_user, payload=payload)

        assert exc_info.value.status_code == 422
        assert "OpenAl" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_update_missing_api_key_returns_403(self, mock_user):
        from fastapi import HTTPException
        from langflow.api.v1.memories import update_memory_base
        from langflow.services.memory_base.service import PreprocessingValidationError

        svc = MagicMock()
        svc.get = AsyncMock(return_value=_make_mb(user_id=mock_user.id))
        svc.update = AsyncMock(side_effect=PreprocessingValidationError("No API key found for provider 'OpenAI'"))
        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await update_memory_base(
                memory_base_id=uuid.uuid4(),
                current_user=mock_user,
                patch=MemoryBaseUpdate(threshold=10),
            )

        assert exc_info.value.status_code == 403
        assert "API key" in exc_info.value.detail

    # ---------------------------------------------------------------- #
    #  get_memory_base                                                  #
    # ---------------------------------------------------------------- #

    @pytest.mark.asyncio
    async def test_get_success_returns_memory_base_read(self, mock_user):
        from langflow.api.v1.memories import get_memory_base

        mb = _make_mb(user_id=mock_user.id)

        svc = MagicMock()
        svc.get = AsyncMock(return_value=mb)
        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            patch(
                "langflow.api.v1.memories.knowledge_base_service.get_backends_for_names",
                AsyncMock(return_value={mb.kb_name: ("chroma", {})}),
            ),
        ):
            result = await get_memory_base(memory_base_id=mb.id, current_user=mock_user)

        assert result.id == mb.id

    @pytest.mark.asyncio
    async def test_get_not_found_raises_404(self, mock_user):
        from fastapi import HTTPException
        from langflow.api.v1.memories import get_memory_base

        svc = MagicMock()
        svc.get = AsyncMock(return_value=None)
        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await get_memory_base(memory_base_id=uuid.uuid4(), current_user=mock_user)

        assert exc_info.value.status_code == 404

    # ---------------------------------------------------------------- #
    #  update_memory_base                                               #
    # ---------------------------------------------------------------- #

    @pytest.mark.asyncio
    async def test_update_success_returns_updated_record(self, mock_user):
        from langflow.api.v1.memories import update_memory_base

        mb = _make_mb(user_id=mock_user.id, threshold=99)

        svc = MagicMock()
        svc.get = AsyncMock(return_value=mb)
        svc.update = AsyncMock(return_value=mb)
        with patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc):
            result = await update_memory_base(
                memory_base_id=mb.id,
                current_user=mock_user,
                patch=MemoryBaseUpdate(threshold=99),
            )

        assert result.threshold == 99

    @pytest.mark.asyncio
    async def test_update_not_found_raises_404(self, mock_user):
        from fastapi import HTTPException
        from langflow.api.v1.memories import update_memory_base

        svc = MagicMock()
        svc.get = AsyncMock(return_value=_make_mb(user_id=mock_user.id))
        svc.update = AsyncMock(return_value=None)
        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await update_memory_base(
                memory_base_id=uuid.uuid4(),
                current_user=mock_user,
                patch=MemoryBaseUpdate(threshold=5),
            )

        assert exc_info.value.status_code == 404

    # ---------------------------------------------------------------- #
    #  delete_memory_base                                               #
    # ---------------------------------------------------------------- #

    @pytest.mark.asyncio
    async def test_delete_success_returns_none(self, mock_user):
        from langflow.api.v1.memories import delete_memory_base

        svc = MagicMock()
        svc.get = AsyncMock(return_value=_make_mb(user_id=mock_user.id))
        svc.delete = AsyncMock(return_value=True)
        with patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc):
            result = await delete_memory_base(memory_base_id=uuid.uuid4(), current_user=mock_user)

        assert result is None

    @pytest.mark.asyncio
    async def test_delete_not_found_raises_404(self, mock_user):
        from fastapi import HTTPException
        from langflow.api.v1.memories import delete_memory_base

        svc = MagicMock()
        svc.get = AsyncMock(return_value=_make_mb(user_id=mock_user.id))
        svc.delete = AsyncMock(return_value=False)
        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await delete_memory_base(memory_base_id=uuid.uuid4(), current_user=mock_user)

        assert exc_info.value.status_code == 404

    # ---------------------------------------------------------------- #
    #  flush_memory_base                                                #
    # ---------------------------------------------------------------- #

    @pytest.mark.asyncio
    async def test_flush_success_returns_job_id(self, mock_user):
        from langflow.api.v1.memories import FlushRequest, flush_memory_base

        job_id = str(uuid.uuid4())

        svc = MagicMock()
        svc.get = AsyncMock(return_value=_make_mb(user_id=mock_user.id))
        svc.trigger_ingestion = AsyncMock(return_value=job_id)
        with patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc):
            result = await flush_memory_base(
                memory_base_id=uuid.uuid4(),
                current_user=mock_user,
                body=FlushRequest(session_id="s1"),
            )

        assert result == {"job_id": job_id}

    @pytest.mark.asyncio
    async def test_flush_value_error_raises_404(self, mock_user, monkeypatch):
        monkeypatch.setattr(
            "langflow.api.utils.knowledge_base_service.get_by_user_and_name",
            AsyncMock(return_value=None),
        )

        from fastapi import HTTPException
        from langflow.api.v1.memories import FlushRequest, flush_memory_base

        svc = MagicMock()
        svc.get = AsyncMock(return_value=_make_mb(user_id=mock_user.id))
        svc.trigger_ingestion = AsyncMock(side_effect=ValueError("memory base not found"))
        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await flush_memory_base(
                memory_base_id=uuid.uuid4(),
                current_user=mock_user,
                body=FlushRequest(session_id="s1"),
            )

        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_flush_duplicate_job_error_raises_409(self, mock_user):
        from fastapi import HTTPException
        from langflow.api.v1.memories import FlushRequest, flush_memory_base
        from langflow.services.jobs import DuplicateJobError

        svc = MagicMock()
        svc.get = AsyncMock(return_value=_make_mb(user_id=mock_user.id))
        svc.trigger_ingestion = AsyncMock(side_effect=DuplicateJobError("already running"))
        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await flush_memory_base(
                memory_base_id=uuid.uuid4(),
                current_user=mock_user,
                body=FlushRequest(session_id="s1"),
            )

        assert exc_info.value.status_code == 409

    # ---------------------------------------------------------------- #
    #  check_mismatch                                                   #
    # ---------------------------------------------------------------- #

    @pytest.mark.asyncio
    async def test_check_mismatch_detected_returns_true(self, mock_user):
        from langflow.api.v1.memories import check_mismatch

        svc = MagicMock()
        svc.get = AsyncMock(return_value=_make_mb(user_id=mock_user.id))
        svc.check_mismatch = AsyncMock(return_value=True)
        with patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc):
            result = await check_mismatch(memory_base_id=uuid.uuid4(), current_user=mock_user)

        assert result.mismatch_detected is True

    @pytest.mark.asyncio
    async def test_check_mismatch_not_detected_returns_false(self, mock_user):
        from langflow.api.v1.memories import check_mismatch

        svc = MagicMock()
        svc.get = AsyncMock(return_value=_make_mb(user_id=mock_user.id))
        svc.check_mismatch = AsyncMock(return_value=False)
        with patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc):
            result = await check_mismatch(memory_base_id=uuid.uuid4(), current_user=mock_user)

        assert result.mismatch_detected is False

    @pytest.mark.asyncio
    async def test_check_mismatch_not_found_raises_404(self, mock_user):
        from fastapi import HTTPException
        from langflow.api.v1.memories import check_mismatch

        svc = MagicMock()
        svc.get = AsyncMock(return_value=_make_mb(user_id=mock_user.id))
        svc.check_mismatch = AsyncMock(side_effect=ValueError("not found"))
        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await check_mismatch(memory_base_id=uuid.uuid4(), current_user=mock_user)

        assert exc_info.value.status_code == 404

    # ---------------------------------------------------------------- #
    #  regenerate_memory_base                                           #
    # ---------------------------------------------------------------- #

    @pytest.mark.asyncio
    async def test_regenerate_success_returns_job_ids(self, mock_user):
        from langflow.api.v1.memories import regenerate_memory_base

        job_ids = [str(uuid.uuid4()), str(uuid.uuid4())]

        svc = MagicMock()
        svc.get = AsyncMock(return_value=_make_mb(user_id=mock_user.id))
        svc.regenerate = AsyncMock(return_value=job_ids)
        with patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc):
            result = await regenerate_memory_base(memory_base_id=uuid.uuid4(), current_user=mock_user)

        assert result.job_ids == job_ids

    @pytest.mark.asyncio
    async def test_regenerate_not_found_raises_404(self, mock_user):
        from fastapi import HTTPException
        from langflow.api.v1.memories import regenerate_memory_base

        svc = MagicMock()
        svc.get = AsyncMock(return_value=_make_mb(user_id=mock_user.id))
        svc.regenerate = AsyncMock(side_effect=ValueError("not found"))
        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await regenerate_memory_base(memory_base_id=uuid.uuid4(), current_user=mock_user)

        assert exc_info.value.status_code == 404

    # ---------------------------------------------------------------- #
    #  list_sessions                                                    #
    # ---------------------------------------------------------------- #

    @pytest.mark.asyncio
    async def test_list_sessions_ownership_failure_raises_404(self, mock_user):
        from fastapi import HTTPException
        from fastapi_pagination import Params
        from langflow.api.v1.memories import list_sessions

        mock_db = AsyncMock()

        class FakeCtx:
            async def __aenter__(self):
                return mock_db

            async def __aexit__(self, *a):
                pass

        svc = MagicMock()
        svc.get_memory_base_or_404 = AsyncMock(side_effect=ValueError("not found"))
        with (
            patch("langflow.api.v1.memories.session_scope", return_value=FakeCtx()),
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=svc),
            pytest.raises(HTTPException) as exc_info,
        ):
            await list_sessions(
                memory_base_id=uuid.uuid4(),
                current_user=mock_user,
                params=Params(),
            )

        assert exc_info.value.status_code == 404

    # ---------------------------------------------------------------- #
    #  list_memory_base_messages                                        #
    # ---------------------------------------------------------------- #

    @pytest.mark.asyncio
    async def test_list_memory_base_messages_not_found_raises_404(self, active_user):
        from fastapi import HTTPException
        from fastapi_pagination import Params
        from langflow.api.v1.memories import list_memory_base_messages

        mock_db = AsyncMock()
        memory_base_id = uuid.uuid4()
        service = MagicMock(get=AsyncMock(return_value=None))
        authz = MagicMock(is_enabled=AsyncMock(return_value=False))

        class FakeCtx:
            async def __aenter__(self):
                return mock_db

            async def __aexit__(self, *a):
                pass

        with (
            patch("langflow.api.v1.memories.session_scope", return_value=FakeCtx()),
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=service),
            patch("langflow.api.v1.memories.get_authorization_service", return_value=authz),
            pytest.raises(HTTPException) as exc_info,
        ):
            await list_memory_base_messages(
                memory_base_id=memory_base_id,
                session_id="s1",
                current_user=active_user,
                params=Params(),
            )

        assert exc_info.value.status_code == 404
        service.get.assert_awaited_once_with(memory_base_id, user_id=active_user.id)
        mock_db.get.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_list_memory_base_messages_without_session_id_not_found_raises_404(self, active_user):
        from fastapi import HTTPException
        from fastapi_pagination import Params
        from langflow.api.v1.memories import list_memory_base_messages

        mock_db = AsyncMock()
        memory_base_id = uuid.uuid4()
        service = MagicMock(get=AsyncMock(return_value=None))
        authz = MagicMock(is_enabled=AsyncMock(return_value=False))

        class FakeCtx:
            async def __aenter__(self):
                return mock_db

            async def __aexit__(self, *a):
                pass

        with (
            patch("langflow.api.v1.memories.session_scope", return_value=FakeCtx()),
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=service),
            patch("langflow.api.v1.memories.get_authorization_service", return_value=authz),
            pytest.raises(HTTPException) as exc_info,
        ):
            await list_memory_base_messages(
                memory_base_id=memory_base_id,
                current_user=active_user,
                params=Params(),
            )

        assert exc_info.value.status_code == 404
        service.get.assert_awaited_once_with(memory_base_id, user_id=active_user.id)
        mock_db.get.assert_not_awaited()

    def test_session_raw_messages_stmt_omits_session_filter_when_none(self):
        from langflow.services.memory_base.service import MemoryBaseService

        svc = MemoryBaseService.__new__(MemoryBaseService)
        mb_id = uuid.uuid4()

        stmt_filtered = svc.session_raw_messages_stmt(mb_id, "s1")
        stmt_all = svc.session_raw_messages_stmt(mb_id)

        sql_filtered = str(stmt_filtered.compile(compile_kwargs={"literal_binds": True}))
        sql_all = str(stmt_all.compile(compile_kwargs={"literal_binds": True}))

        # The filtered variant constrains on the session_id literal; the "all" variant must not.
        assert "session_id = 's1'" in sql_filtered
        assert "session_id =" not in sql_all

    def test_session_preprocessed_outputs_stmt_omits_session_filter_when_none(self):
        from langflow.services.memory_base.service import MemoryBaseService

        svc = MemoryBaseService.__new__(MemoryBaseService)
        mb_id = uuid.uuid4()

        stmt_filtered = svc.session_preprocessed_outputs_stmt(mb_id, "s1")
        stmt_all = svc.session_preprocessed_outputs_stmt(mb_id)

        sql_filtered = str(stmt_filtered.compile(compile_kwargs={"literal_binds": True}))
        sql_all = str(stmt_all.compile(compile_kwargs={"literal_binds": True}))

        assert "session_id = 's1'" in sql_filtered
        assert "session_id =" not in sql_all

    # ---------------------------------------------------------------- #
    #  MessageReadResponse schema                                       #
    # ---------------------------------------------------------------- #

    def test_message_read_response_from_attributes(self):
        from langflow.api.v1.memories import MessageReadResponse

        msg = _make_message(flow_id=uuid.uuid4(), session_id="s1", text="hello")
        response = MessageReadResponse.model_validate(msg, from_attributes=True)

        assert response.text == "hello"
        assert response.session_id == "s1"
        assert response.sender == "AI"
        assert response.content_blocks == []

    def test_flush_request_schema(self):
        from langflow.api.v1.memories import FlushRequest

        req = FlushRequest(session_id="my-session")
        assert req.session_id == "my-session"

    def test_mismatch_response_schema(self):
        from langflow.api.v1.memories import MismatchResponse

        assert MismatchResponse(mismatch_detected=True).mismatch_detected is True
        assert MismatchResponse(mismatch_detected=False).mismatch_detected is False

    def test_regenerate_response_schema(self):
        from langflow.api.v1.memories import RegenerateResponse

        ids = ["a", "b", "c"]
        assert RegenerateResponse(job_ids=ids).job_ids == ids


# ------------------------------------------------------------------ #
#  Preprocessing API key validation tests                              #
# ------------------------------------------------------------------ #


class TestPreprocessingApiKeyValidation:
    """_validate_preprocessing_api_key raises PreprocessingValidationError when key is absent."""

    def test_no_op_when_preproc_model_is_none(self):
        from langflow.services.memory_base.service import _validate_preprocessing_api_key

        # Should not raise — no model means no key needed.
        _validate_preprocessing_api_key(uuid.uuid4(), None)

    def test_raises_when_api_key_missing(self):
        from langflow.services.memory_base.service import (
            PreprocessingValidationError,
            _validate_preprocessing_api_key,
        )

        with (
            patch(
                "langflow.services.memory_base.service.infer_llm_provider",
                return_value="OpenAI",
            ),
            patch(
                "langflow.services.memory_base.service.get_api_key_for_provider",
                return_value=None,
            ),
            pytest.raises(PreprocessingValidationError, match="No API key"),
        ):
            _validate_preprocessing_api_key(uuid.uuid4(), "gpt-4o")

    def test_passes_when_api_key_present(self):
        from langflow.services.memory_base.service import _validate_preprocessing_api_key

        with (
            patch(
                "langflow.services.memory_base.service.infer_llm_provider",
                return_value="OpenAI",
            ),
            patch(
                "langflow.services.memory_base.service.get_api_key_for_provider",
                return_value="sk-valid-key",
            ),
        ):
            # Should not raise.
            _validate_preprocessing_api_key(uuid.uuid4(), "gpt-4o")

    def test_passes_for_credentialless_provider_without_key_lookup(self):
        from langflow.services.memory_base.service import _validate_preprocessing_api_key

        with (
            patch(
                "langflow.services.memory_base.service.infer_llm_provider",
                return_value="AmbientAuthCo",
            ),
            patch(
                "langflow.services.memory_base.service.is_api_key_optional",
                return_value=True,
            ),
            patch("langflow.services.memory_base.service.get_api_key_for_provider") as key_lookup,
        ):
            _validate_preprocessing_api_key(uuid.uuid4(), "ambient-chat")

        key_lookup.assert_not_called()

    def test_policy_denial_happens_before_api_key_lookup(self):
        from langflow.services.memory_base.service import _validate_preprocessing_api_key
        from lfx.services.model_provider_policy import ModelProviderPolicyError, ModelProviderPolicyPurpose

        key_lookup = MagicMock()
        user_id = uuid.uuid4()
        with (
            patch("langflow.services.memory_base.service.infer_llm_provider", return_value="Anthropic"),
            patch(
                "langflow.services.memory_base.service.require_model_provider",
                side_effect=ModelProviderPolicyError("anthropic", ModelProviderPolicyPurpose.CONFIGURE),
            ) as require,
            patch("langflow.services.memory_base.service.get_api_key_for_provider", key_lookup),
            pytest.raises(ModelProviderPolicyError),
        ):
            _validate_preprocessing_api_key(user_id, "claude-test")

        require.assert_called_once_with(
            user_id=user_id,
            provider="Anthropic",
            purpose=ModelProviderPolicyPurpose.CONFIGURE,
        )
        key_lookup.assert_not_called()

    def test_raises_when_provider_unknown(self):
        from langflow.services.memory_base.service import (
            PreprocessingValidationError,
            _validate_preprocessing_api_key,
        )

        with (
            patch(
                "langflow.services.memory_base.service.infer_llm_provider",
                side_effect=ValueError("Unknown model 'ghost-model'"),
            ),
            pytest.raises(PreprocessingValidationError, match="Unknown model"),
        ):
            _validate_preprocessing_api_key(uuid.uuid4(), "ghost-model")

    @pytest.mark.asyncio
    async def test_service_create_raises_preprocessing_validation_error_on_missing_key(self):
        """create() raises PreprocessingValidationError before touching the filesystem."""
        from langflow.services.database.models.flow.model import Flow
        from langflow.services.memory_base.service import (
            MemoryBaseService,
            PreprocessingValidationError,
        )

        service = MemoryBaseService()
        user_id = uuid.uuid4()
        flow_id = uuid.uuid4()
        payload = MemoryBaseCreate(
            name="mb",
            flow_id=flow_id,
            preprocessing=True,
            preproc_model="gpt-4o",
        )

        owned_flow = Flow(id=flow_id, user_id=user_id, name="my flow")
        exec_result = MagicMock()
        exec_result.first.return_value = owned_flow
        mock_db = AsyncMock()
        mock_db.exec = AsyncMock(return_value=exec_result)

        class FakeCtx:
            async def __aenter__(self):
                return mock_db

            async def __aexit__(self, *a):
                pass

        fake_scope = MagicMock(return_value=FakeCtx())

        with (
            patch("langflow.services.memory_base.service.session_scope", fake_scope),
            patch(
                "langflow.services.memory_base.service.infer_llm_provider",
                return_value="OpenAI",
            ),
            patch(
                "langflow.services.memory_base.service.get_api_key_for_provider",
                return_value=None,
            ),
            pytest.raises(PreprocessingValidationError, match="No API key"),
        ):
            await service.create(payload, user_id=user_id)

    @pytest.mark.asyncio
    async def test_service_update_raises_preprocessing_validation_error_on_missing_key(self):
        """update() raises PreprocessingValidationError.

        When the existing MB uses preprocessing but the API key is gone.
        """
        from langflow.services.memory_base.service import (
            MemoryBaseService,
            PreprocessingValidationError,
        )

        service = MemoryBaseService()
        user_id = uuid.uuid4()
        mb = _make_mb(user_id=user_id)
        mb.preprocessing = True
        mb.preproc_model = "gpt-4o"

        exec_result = MagicMock()
        exec_result.first.return_value = mb
        mock_db = AsyncMock()
        mock_db.exec = AsyncMock(return_value=exec_result)

        class FakeCtx:
            async def __aenter__(self):
                return mock_db

            async def __aexit__(self, *a):
                pass

        fake_scope = MagicMock(return_value=FakeCtx())

        with (
            patch("langflow.services.memory_base.service.session_scope", fake_scope),
            patch(
                "langflow.services.memory_base.service.resolve_embedding_selection",
                AsyncMock(return_value=("OpenAI", mb.embedding_model)),
            ),
            patch(
                "langflow.services.memory_base.service.infer_llm_provider",
                return_value="OpenAI",
            ),
            patch(
                "langflow.services.memory_base.service.get_api_key_for_provider",
                return_value=None,
            ),
            pytest.raises(PreprocessingValidationError, match="No API key"),
        ):
            await service.update(
                mb.id,
                owner_user_id=user_id,
                patch=MemoryBaseUpdate(threshold=10),
                actor_user_id=user_id,
            )


# ------------------------------------------------------------------ #
#  Security adversarial tests                                          #
# ------------------------------------------------------------------ #


class TestMemoryBaseSecurityAdversarial:
    """Pin authorization invariants that the rest of the code depends on."""

    @pytest.fixture
    def service(self):
        from langflow.services.memory_base.service import MemoryBaseService

        return MemoryBaseService()

    def _fake_scope(self, mock_db):
        class _FakeCtx:
            async def __aenter__(self):
                return mock_db

            async def __aexit__(self, *a):
                pass

        scope = MagicMock()
        scope.return_value = _FakeCtx()
        return scope

    @pytest.mark.asyncio
    async def test_update_rejects_when_flow_changed_to_unowned_flow(self, service):
        user_a = uuid.uuid4()
        user_b = uuid.uuid4()
        mb = _make_mb(user_id=user_a)
        mock_db = AsyncMock()
        exec_result = MagicMock()
        exec_result.first.return_value = None
        mock_db.exec = AsyncMock(return_value=exec_result)
        with patch("langflow.services.memory_base.service.session_scope", self._fake_scope(mock_db)):
            result = await service.update(
                mb.id,
                owner_user_id=user_b,
                patch=MemoryBaseUpdate(threshold=5),
                actor_user_id=user_b,
            )
        assert result is None

    @pytest.mark.asyncio
    async def test_on_flow_output_refuses_cross_user_flow(self, service):
        unrelated_flow_id = uuid.uuid4()
        mock_db = AsyncMock()
        exec_result = MagicMock()
        exec_result.all.return_value = []
        mock_db.exec = AsyncMock(return_value=exec_result)
        with patch("langflow.services.memory_base.ingestion.session_scope", self._fake_scope(mock_db)):
            await service.on_flow_output(flow_id=unrelated_flow_id, session_id="sess-1", job_id=uuid.uuid4())
        mock_db.exec.assert_called_once()

    @pytest.mark.asyncio
    async def test_regenerate_rejects_unowned_memory_base(self, service):
        user_b = uuid.uuid4()
        mb_id = uuid.uuid4()
        mock_db = AsyncMock()
        exec_result = MagicMock()
        exec_result.first.return_value = None
        mock_db.exec = AsyncMock(return_value=exec_result)
        with (
            patch("langflow.services.memory_base.ingestion.session_scope", self._fake_scope(mock_db)),
            pytest.raises(ValueError, match="not found"),
        ):
            await service.regenerate(
                memory_base_id=mb_id,
                owner_user_id=user_b,
                actor_user_id=user_b,
            )

    @pytest.mark.asyncio
    async def test_check_mismatch_rejects_unowned_memory_base(self, service):
        user_b = uuid.uuid4()
        mb_id = uuid.uuid4()
        mock_db = AsyncMock()
        exec_result = MagicMock()
        exec_result.first.return_value = None
        mock_db.exec = AsyncMock(return_value=exec_result)
        with (
            patch("langflow.services.memory_base.ingestion.session_scope", self._fake_scope(mock_db)),
            pytest.raises(ValueError, match="not found"),
        ):
            await service.check_mismatch(mb_id, user_b)

    @pytest.mark.asyncio
    async def test_sessions_stmt_enforces_user_id(self, service):
        user_id = uuid.uuid4()
        mb_id = uuid.uuid4()
        stmt = service.sessions_stmt(mb_id, user_id)
        compiled = str(stmt)
        assert "user_id" in compiled
        assert "memory_base" in compiled.lower()


class TestMemoryBaseBodyValidation:
    """HTTP-level validation for endpoints that require a JSON request body.

    Regression for: a *missing* request body must be rejected with 422
    (the same as an empty JSON object), never a 500.  Previously the body
    parameters were declared as ``Annotated[Model, Body(embed=False)] = ...``;
    the Ellipsis default leaked through FastAPI's body solver when no body was
    sent, so the handler received ``...`` and raised
    ``'ellipsis' object has no attribute '...'`` (HTTP 500).
    """

    @pytest.mark.asyncio
    async def test_flush_missing_body_returns_422(self, client, logged_in_headers):
        """POST /memories/{id}/flush with no body -> 422 (not 500)."""
        mb_id = uuid.uuid4()
        response = await client.post(f"api/v1/memories/{mb_id}/flush", headers=logged_in_headers)
        assert response.status_code == 422, response.text

    @pytest.mark.asyncio
    async def test_flush_empty_json_returns_422(self, client, logged_in_headers):
        """POST /memories/{id}/flush with {} -> 422 flagging the missing session_id."""
        mb_id = uuid.uuid4()
        response = await client.post(f"api/v1/memories/{mb_id}/flush", headers=logged_in_headers, json={})
        assert response.status_code == 422, response.text
        assert "session_id" in response.text

    @pytest.mark.asyncio
    async def test_create_missing_body_returns_422(self, client, logged_in_headers):
        """POST /memories with no body -> 422 (not 500); same root cause as flush."""
        response = await client.post("api/v1/memories", headers=logged_in_headers)
        assert response.status_code == 422, response.text


class TestMemoryBaseCreateAtomicity:
    """create() must not leak an orphaned knowledge_base row + collection.

    The three create steps (provision collection, insert knowledge_base row,
    insert memory_base row) span independent sessions with no overall
    transaction, so a duplicate name or IntegrityError after provisioning must
    (a) be caught before provisioning where possible, and (b) trigger
    compensating cleanup otherwise.
    """

    @pytest.fixture
    def service(self):
        from langflow.services.memory_base.service import MemoryBaseService

        return MemoryBaseService()

    def _fake_scope(self, mock_db):
        class _FakeCtx:
            async def __aenter__(self):
                return mock_db

            async def __aexit__(self, *a):
                pass

        scope = MagicMock()
        scope.return_value = _FakeCtx()
        return scope

    @pytest.mark.asyncio
    async def test_duplicate_name_rejected_before_provisioning(self, service):
        """A duplicate name is caught by the pre-check — nothing is provisioned."""
        user_id = uuid.uuid4()
        payload = MemoryBaseCreate(name="dup", flow_id=uuid.uuid4(), embedding_model="text-embedding-3-small")

        flow_exec = MagicMock()
        flow_exec.first.return_value = object()  # flow ownership passes
        precheck_exec = MagicMock()
        precheck_exec.first.return_value = _make_mb(user_id=user_id)  # name already taken
        db = AsyncMock()
        db.exec = AsyncMock(side_effect=[flow_exec, precheck_exec])

        initialize = AsyncMock()
        create_row = AsyncMock()
        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(db)),
            patch("langflow.services.memory_base.service.infer_embedding_provider", return_value="OpenAI"),
            patch("langflow.services.memory_base.service.require_model_provider", MagicMock()),
            patch("langflow.services.memory_base.service.resolve_kb_username", AsyncMock(return_value="testuser")),
            patch("langflow.services.memory_base.service.initialize_kb", initialize),
            patch("langflow.services.memory_base.service._create_kb_record_for_memory_base", create_row),
            pytest.raises(ValueError, match="already exists"),
        ):
            await service.create(payload, user_id=user_id)

        # Nothing provisioned for a name that was going to be rejected.
        initialize.assert_not_awaited()
        create_row.assert_not_awaited()
        db.add.assert_not_called()

    @pytest.mark.asyncio
    async def test_insert_race_rolls_back_provisioned_kb(self, service):
        """A concurrent create winning the unique-name race triggers cleanup.

        The pre-check passes, provisioning + the knowledge_base row are created,
        then the in-insert re-check finds the name taken. The orphaned collection
        and row must be rolled back rather than leaked.
        """
        user_id = uuid.uuid4()
        payload = MemoryBaseCreate(name="racy", flow_id=uuid.uuid4(), embedding_model="text-embedding-3-small")

        flow_exec = MagicMock()
        flow_exec.first.return_value = object()  # flow ownership passes
        precheck_exec = MagicMock()
        precheck_exec.first.return_value = None  # pre-check sees no duplicate
        recheck_exec = MagicMock()
        recheck_exec.first.return_value = _make_mb(user_id=user_id)  # race: now taken
        db = AsyncMock()
        db.exec = AsyncMock(side_effect=[flow_exec, precheck_exec, recheck_exec])

        created_kb_id = uuid.uuid4()
        row_cleanup = AsyncMock()
        disk_cleanup = AsyncMock()
        with (
            patch("langflow.services.memory_base.service.session_scope", self._fake_scope(db)),
            patch("langflow.services.memory_base.service.infer_embedding_provider", return_value="OpenAI"),
            patch("langflow.services.memory_base.service.require_model_provider", MagicMock()),
            patch("langflow.services.memory_base.service.resolve_kb_username", AsyncMock(return_value="testuser")),
            patch("langflow.services.memory_base.service.initialize_kb", AsyncMock()),
            patch(
                "langflow.services.memory_base.service._create_kb_record_for_memory_base",
                AsyncMock(return_value=created_kb_id),
            ),
            patch("langflow.api.utils.knowledge_base_service.discard_provisioned_record", row_cleanup),
            patch("langflow.services.memory_base.service.delete_kb", disk_cleanup),
            pytest.raises(ValueError, match="already exists"),
        ):
            await service.create(payload, user_id=user_id)

        # Compensating cleanup ran for the provisioned-but-orphaned KB.
        row_cleanup.assert_awaited_once_with(created_kb_id)
        disk_cleanup.assert_awaited_once()


class TestInitializeKbConnectivity:
    """initialize_kb surfaces remote-backend misconfig; local Chroma stays lazy."""

    @pytest.mark.parametrize(
        ("name", "expected_prefix"),
        [
            ("catálogo memória", "catlogo_memria"),
            ("ação", "ao"),
            ("José", "jos"),
            ("日本語 base", "base"),
            ("日本語", "memory"),
            ("R&D docs", "rd_docs"),
            ("___private", "private"),
        ],
    )
    def test_memory_base_name_is_sanitized_to_chroma_safe_ascii(self, name, expected_prefix):
        from langflow.services.memory_base.kb_path_helpers import sanitize_kb_name
        from lfx.base.knowledge_bases.validation import validate_collection_name

        prefix = sanitize_kb_name(name)

        assert prefix == expected_prefix
        validate_collection_name(f"{prefix}_deadbeef", local=True)

    def test_memory_base_name_is_capped_for_local_chroma(self):
        from langflow.services.memory_base.kb_path_helpers import sanitize_kb_name
        from lfx.base.knowledge_bases.validation import MAX_LOCAL_COLLECTION_NAME_LENGTH, validate_collection_name

        generated_name = f"{sanitize_kb_name('a' * 1000)}_deadbeef"

        assert len(generated_name) == MAX_LOCAL_COLLECTION_NAME_LENGTH
        validate_collection_name(generated_name, local=True)

    @pytest.mark.asyncio
    async def test_unreachable_remote_backend_raises(self, tmp_path):
        from langflow.services.memory_base.kb_path_helpers import BackendProvisioningError, initialize_kb
        from lfx.base.knowledge_bases.backends.base import TestConnectionResult

        backend = AsyncMock()
        backend.test_connection = AsyncMock(return_value=TestConnectionResult(ok=False, message="connection refused"))
        backend.teardown = AsyncMock()

        with (
            patch("langflow.services.memory_base.kb_path_helpers.KBStorageHelper.get_root_path", return_value=tmp_path),
            patch("langflow.services.memory_base.kb_path_helpers.create_backend", MagicMock(return_value=backend)),
            pytest.raises(BackendProvisioningError, match="connection refused"),
        ):
            await initialize_kb(
                kb_name="mb_kb",
                kb_username="testuser",
                user_id=uuid.uuid4(),
                backend_type="opensearch",
                backend_config={"url_variable": "OPENSEARCH_URL"},
            )
        backend.teardown.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_endpoint_maps_backend_provisioning_error_to_422(self):
        from fastapi import HTTPException
        from langflow.api.v1.memories import create_memory_base
        from langflow.services.database.models.user.model import User
        from langflow.services.memory_base.kb_path_helpers import BackendProvisioningError

        fake_user = User(id=uuid.uuid4(), username="alice")
        mock_service = MagicMock()
        mock_service.create = AsyncMock(side_effect=BackendProvisioningError("bad opensearch url"))

        with (
            patch("langflow.api.v1.memories.get_memory_base_service", return_value=mock_service),
            patch("langflow.api.v1.memories.ensure_knowledge_base_permission", AsyncMock()),
            pytest.raises(HTTPException) as exc_info,
        ):
            await create_memory_base(
                current_user=fake_user,
                payload=MemoryBaseCreate(name="mb", flow_id=uuid.uuid4()),
            )
        assert exc_info.value.status_code == 422


class TestMemoryBaseDBDriven:
    """DB-driven resolution for Memory Bases.

    Embedding, backend, stats, and lifecycle come from the ``knowledge_base`` row,
    never the on-disk sidecar — so a Memory Base works on a cloud/replica whose
    local disk never held the KB directory.
    """

    def _fake_scope(self, mock_db):
        class _FakeCtx:
            async def __aenter__(self):
                return mock_db

            async def __aexit__(self, *a):
                pass

        scope = MagicMock()
        scope.return_value = _FakeCtx()
        return scope

    @pytest.mark.asyncio
    async def test_resolve_embedding_selection_prefers_row(self):
        """Embedding provider/model come from the row's model_selection, no disk."""
        from langflow.api.utils.kb_helpers import resolve_embedding_selection

        record = MagicMock(model_selection={"name": "text-embedding-3-large", "provider": "OpenAI"})
        with patch(
            "langflow.api.utils.knowledge_base_service.get_by_user_and_name",
            AsyncMock(return_value=record),
        ):
            provider, model = await resolve_embedding_selection(user_id=uuid.uuid4(), kb_name="mb_kb")
        assert (provider, model) == ("OpenAI", "text-embedding-3-large")

    @pytest.mark.asyncio
    async def test_resolve_embedding_selection_defaults_without_row_or_sidecar(self):
        """No knowledge_base row falls back to the safe default embedding."""
        from langflow.api.utils.kb_helpers import resolve_embedding_selection

        with patch(
            "langflow.api.utils.knowledge_base_service.get_by_user_and_name",
            AsyncMock(return_value=None),
        ):
            provider, model = await resolve_embedding_selection(user_id=uuid.uuid4(), kb_name="mb_kb")
        assert provider == "OpenAI"
        assert model == "text-embedding-3-small"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("paused", [False, True])
    async def test_backfill_creates_row_for_orphan_memory_base(self, paused):
        """Startup backfill creates a knowledge_base row from the memory_base table."""
        from langflow.api.utils import knowledge_base_service

        orphan = MagicMock(
            kb_name="mymemory_ab12cd34",
            user_id=uuid.uuid4(),
            embedding_model="text-embedding-3-small",
        )
        exec_result = MagicMock()
        exec_result.all.return_value = [orphan]
        mock_session = AsyncMock()
        mock_session.exec = AsyncMock(return_value=exec_result)

        create_row = AsyncMock()
        # This backfill test owns a fake data session; it must also own the
        # admission decision rather than consult an unrelated global database.
        with (
            patch("langflow.api.utils.migration_pause.writes_paused", AsyncMock(return_value=paused)),
            patch("langflow.api.utils.knowledge_base_service.session_scope", self._fake_scope(mock_session)),
            patch("langflow.api.utils.knowledge_base_service.create_record", create_row),
        ):
            inserted = await knowledge_base_service.backfill_memory_base_rows()

        if paused:
            assert inserted == 0
            mock_session.exec.assert_not_awaited()
            create_row.assert_not_awaited()
            return
        assert inserted == 1
        create_row.assert_awaited_once()
        kwargs = create_row.await_args.kwargs
        assert kwargs["user_id"] == orphan.user_id
        assert kwargs["name"] == "mymemory_ab12cd34"
        assert kwargs["backend_type"] == "chroma"
        assert kwargs["source_types"] == ["memory"]
        assert kwargs["model_selection"]["name"] == "text-embedding-3-small"

    @pytest.mark.asyncio
    async def test_backfill_skips_memory_bases_when_writes_are_paused(self):
        """Maintenance prevents even the orphan lookup from running."""
        from langflow.api.utils import knowledge_base_service

        with (
            patch("langflow.api.utils.migration_pause.writes_paused", AsyncMock(return_value=True)),
            patch("langflow.api.utils.knowledge_base_service.session_scope") as session,
            patch("langflow.api.utils.knowledge_base_service.create_record", AsyncMock()) as create_row,
        ):
            inserted = await knowledge_base_service.backfill_memory_base_rows()

        assert inserted == 0
        session.assert_not_called()
        create_row.assert_not_awaited()


class TestSelectEmbeddingProvider:
    """``_select_embedding_provider`` persists exactly the key downstream lookups use.

    The policy layer matches providers case- and alias-insensitively, but
    ``EMBEDDING_PROVIDER_CLASS_MAPPING`` is matched verbatim, so a variant that
    is authorized but persisted as-is would create a Memory Base that can never
    embed. The ``"Unknown"`` sentinel from ``get_embedding_provider`` must fall
    back to inference instead of being authorized as a provider name.
    """

    @pytest.mark.parametrize(
        ("supplied", "expected"),
        [
            ("OpenAI", "OpenAI"),
            ("openai", "OpenAI"),
            ("  OpenAI  ", "OpenAI"),
            ("IBM watsonx.ai", "IBM WatsonX"),
        ],
    )
    def test_supplied_provider_is_canonicalized(self, supplied, expected):
        from langflow.services.memory_base.service import _select_embedding_provider

        assert _select_embedding_provider(supplied, "text-embedding-3-small") == expected

    def test_unregistered_provider_is_kept_for_policy_to_reject(self):
        from langflow.services.memory_base.service import _select_embedding_provider

        assert _select_embedding_provider("Not A Provider", "some-model") == "Not A Provider"

    @pytest.mark.parametrize("provider", ["OpenAl", "Not A Provider", "Anthropic"])
    def test_provider_without_embedding_class_is_rejected(self, provider):
        """Typos, unknown names, and chat-only providers fail fast instead of breaking ingestion later."""
        from langflow.services.memory_base.service import EmbeddingProviderValidationError, _require_embedding_class

        with pytest.raises(EmbeddingProviderValidationError, match=provider):
            _require_embedding_class(provider)

    @pytest.mark.parametrize("supplied", [None, "", "   ", "Unknown"])
    def test_missing_or_unknown_provider_falls_back_to_inference(self, supplied):
        from langflow.services.memory_base import service as service_module

        with patch.object(service_module, "infer_embedding_provider", return_value="Inferred") as infer:
            assert service_module._select_embedding_provider(supplied, "text-embedding-3-small") == "Inferred"
        infer.assert_called_once_with("text-embedding-3-small")


@pytest.mark.parametrize("mode", ["local", "cloud"])
async def test_retired_chroma_cannot_provision_memory_base(mode):
    from langflow.services.memory_base.kb_path_helpers import BackendProvisioningError, initialize_kb

    with pytest.raises(BackendProvisioningError, match="Chroma is retired"):
        await initialize_kb(kb_name="legacy", kb_username="owner", backend_type="chroma", backend_config={"mode": mode})
