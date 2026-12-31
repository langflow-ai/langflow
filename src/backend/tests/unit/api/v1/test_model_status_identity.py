from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langflow.api.v1 import models as models_api
from langflow.api.v1.models import (
    ModelStatusUpdate,
    _build_model_default_flags,
    _update_model_sets,
    build_model_providers_by_name,
    normalize_model_status_entries,
)
from langflow.api.v1.variable import _cleanup_model_list_variable
from lfx.base.models.model_utils import inject_custom_enabled_models
from lfx.base.models.unified_models.credentials import model_status_contains, model_status_key

pytestmark = pytest.mark.no_blockbuster


CATALOG_WITH_SHARED_ALIAS = [
    {
        "provider": "OpenAI",
        "models": [{"model_name": "gpt-4o-mini", "metadata": {"default": False}}],
    },
    {
        "provider": "Azure AI Foundry",
        "models": [{"model_name": "gpt-4o-mini", "metadata": {"default": True}}],
    },
]


def test_model_defaults_and_updates_are_provider_qualified():
    default_flags = _build_model_default_flags(CATALOG_WITH_SHARED_ALIAS)
    providers_by_name = build_model_providers_by_name(CATALOG_WITH_SHARED_ALIAS)

    assert default_flags == {
        "OpenAI::gpt-4o-mini": False,
        "OpenAI::llm::gpt-4o-mini": False,
        "Azure AI Foundry::gpt-4o-mini": True,
        "Azure AI Foundry::llm::gpt-4o-mini": True,
    }

    # A pre-upgrade bare entry applied to both providers. On the next write it
    # is expanded before changing only the provider the user toggled.
    disabled_models = normalize_model_status_entries({"gpt-4o-mini"}, providers_by_name)
    explicitly_enabled_models: set[str] = set()
    _update_model_sets(
        [ModelStatusUpdate(provider="OpenAI", model_id="gpt-4o-mini", enabled=True)],
        disabled_models,
        explicitly_enabled_models,
        default_flags,
    )

    assert disabled_models == {"Azure AI Foundry::gpt-4o-mini"}
    assert explicitly_enabled_models == {"OpenAI::gpt-4o-mini"}


def test_foundry_seed_default_stays_explicitly_enabled():
    disabled_models = {"Azure AI Foundry::gpt-4o-mini"}
    explicitly_enabled_models: set[str] = set()

    _update_model_sets(
        [ModelStatusUpdate(provider="Azure AI Foundry", model_id="gpt-4o-mini", enabled=True)],
        disabled_models,
        explicitly_enabled_models,
        {"Azure AI Foundry::gpt-4o-mini": True},
    )

    assert disabled_models == set()
    assert explicitly_enabled_models == {"Azure AI Foundry::gpt-4o-mini"}


def test_typed_default_flags_do_not_cross_model_types():
    provider = "OpenAI"
    model_name = "shared-name"
    flags = _build_model_default_flags(
        [
            {
                "provider": provider,
                "models": [
                    {
                        "model_name": model_name,
                        "metadata": {"default": True, "model_type": "llm"},
                    },
                    {
                        "model_name": model_name,
                        "metadata": {"default": False, "model_type": "embeddings"},
                    },
                ],
            }
        ]
    )

    assert flags[model_status_key(provider, model_name)] is True
    assert flags[model_status_key(provider, model_name, model_type="llm")] is True
    assert flags[model_status_key(provider, model_name, model_type="embeddings")] is False

    llm_enabled: set[str] = set()
    _update_model_sets(
        [ModelStatusUpdate(provider=provider, model_id=model_name, enabled=True, model_type="llm")],
        set(),
        llm_enabled,
        flags,
    )
    embedding_enabled: set[str] = set()
    _update_model_sets(
        [ModelStatusUpdate(provider=provider, model_id=model_name, enabled=True, model_type="embeddings")],
        set(),
        embedding_enabled,
        flags,
    )

    assert llm_enabled == set()
    assert embedding_enabled == {model_status_key(provider, model_name, model_type="embeddings")}


def test_typed_model_statuses_are_independent():
    llm_update = ModelStatusUpdate(
        provider="Azure AI Foundry",
        model_id="portal-deploy",
        enabled=True,
        model_type="llm",
    )
    embedding_update = ModelStatusUpdate(
        provider="Azure AI Foundry",
        model_id="portal-deploy",
        enabled=True,
        model_type="embeddings",
    )
    llm_status = model_status_key("Azure AI Foundry", "portal-deploy", model_type="llm")
    embedding_status = model_status_key("Azure AI Foundry", "portal-deploy", model_type="embeddings")

    assert llm_update.model_type == "llm"
    assert embedding_update.model_type == "embeddings"
    assert llm_status != embedding_status

    llm_enabled: set[str] = set()
    _update_model_sets(
        [llm_update],
        set(),
        llm_enabled,
        {"Azure AI Foundry::portal-deploy": False},
    )
    embedding_enabled: set[str] = set()
    _update_model_sets(
        [embedding_update],
        set(),
        embedding_enabled,
        {"Azure AI Foundry::portal-deploy": False},
    )

    assert llm_enabled == {llm_status}
    assert embedding_enabled == {embedding_status}
    assert model_status_contains(
        {llm_status},
        "Azure AI Foundry",
        "portal-deploy",
        model_type="llm",
    )
    assert not model_status_contains(
        {llm_status},
        "Azure AI Foundry",
        "portal-deploy",
        model_type="embeddings",
    )
    assert model_status_contains(
        {embedding_status},
        "Azure AI Foundry",
        "portal-deploy",
        model_type="embeddings",
    )
    assert not model_status_contains(
        {embedding_status},
        "Azure AI Foundry",
        "portal-deploy",
        model_type="llm",
    )


@pytest.mark.parametrize(
    ("update_enabled", "initial_disabled", "initial_enabled", "expected_disabled", "expected_enabled"),
    [
        (
            False,
            set(),
            {"Azure AI Foundry::shared-deploy"},
            {"Azure AI Foundry::llm::shared-deploy"},
            {"Azure AI Foundry::embeddings::shared-deploy"},
        ),
        (
            True,
            {"Azure AI Foundry::shared-deploy"},
            set(),
            {"Azure AI Foundry::embeddings::shared-deploy"},
            {"Azure AI Foundry::llm::shared-deploy"},
        ),
    ],
)
def test_typed_update_migrates_matching_legacy_state(
    update_enabled,
    initial_disabled,
    initial_enabled,
    expected_disabled,
    expected_enabled,
):
    identity = "Azure AI Foundry::shared-deploy"

    _update_model_sets(
        [
            ModelStatusUpdate(
                provider="Azure AI Foundry",
                model_id="shared-deploy",
                enabled=update_enabled,
                model_type="llm",
            )
        ],
        initial_disabled,
        initial_enabled,
        {identity: False},
        model_types_by_identity={identity: {"llm", "embeddings"}},
    )

    assert initial_disabled == expected_disabled
    assert initial_enabled == expected_enabled


async def test_get_enabled_models_returns_type_map_and_flat_union(monkeypatch):
    provider = "Azure AI Foundry"
    shared_name = "shared-deploy"
    catalog = [
        {
            "provider": provider,
            "models": [
                {
                    "model_name": shared_name,
                    "metadata": {"default": False, "model_type": "llm"},
                },
                {
                    "model_name": shared_name,
                    "metadata": {"default": False, "model_type": "embeddings"},
                },
                {
                    "model_name": "filtered-out",
                    "metadata": {"default": False, "model_type": "llm"},
                },
            ],
        }
    ]

    monkeypatch.setattr(models_api, "get_unified_models_detailed", lambda **_kwargs: catalog)
    monkeypatch.setattr(
        models_api,
        "_get_enabled_providers_result",
        AsyncMock(return_value={"provider_status": {provider: True}}),
    )
    monkeypatch.setattr(
        models_api, "_get_disabled_models", AsyncMock(return_value={f"{provider}::embeddings::{shared_name}"})
    )
    monkeypatch.setattr(models_api, "_get_enabled_models", AsyncMock(return_value={f"{provider}::llm::{shared_name}"}))
    monkeypatch.setattr(models_api, "replace_with_live_models", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(models_api, "inject_custom_enabled_models", lambda *_args, **_kwargs: None)

    result = await models_api.get_enabled_models(
        session=SimpleNamespace(),
        current_user=SimpleNamespace(id=uuid4()),
        provider_policy_attributes={"is_superuser": False},
        model_names=[shared_name],
    )

    assert result["enabled_models"] == {provider: {shared_name: True}}
    assert result["enabled_models_by_type"] == {
        provider: {
            "llm": {shared_name: True},
            "embeddings": {shared_name: False},
        }
    }
    # Only the switch the user turned off, not every model that is off.
    assert result["disabled_models_by_type"] == {provider: {"embeddings": {shared_name: True}}}


def test_inject_custom_enabled_models_appends_missing_deployments():
    provider_models = [
        {
            "provider": "Azure AI Foundry",
            "models": [
                {
                    "model_name": "gpt-4o",
                    "metadata": {"default": True, "model_type": "llm"},
                }
            ],
            "num_models": 1,
        }
    ]

    inject_custom_enabled_models(
        provider_models,
        {"Azure AI Foundry::gpt-5-mini", "Azure AI Foundry::gpt-4o", "OpenAI::ignored"},
        model_type="llm",
    )

    names = [model["model_name"] for model in provider_models[0]["models"]]
    assert names == ["gpt-4o", "gpt-5-mini"]
    assert provider_models[0]["num_models"] == 2
    custom = provider_models[0]["models"][1]
    assert custom["metadata"]["model_type"] == "llm"
    assert custom["metadata"]["tool_calling"] is True


def test_inject_custom_enabled_models_respects_filters_and_stable_order():
    provider_models = [
        {
            "provider": "Azure AI Foundry",
            "models": [],
            "num_models": 0,
        }
    ]
    enabled = {
        "Azure AI Foundry::zeta-deploy",
        "Azure AI Foundry::alpha-deploy",
        "Azure AI Foundry::beta-deploy",
    }

    inject_custom_enabled_models(
        provider_models,
        enabled,
        model_type="llm",
        metadata_filters={"tool_calling": True},
    )
    names = [model["model_name"] for model in provider_models[0]["models"]]
    assert names == ["alpha-deploy", "beta-deploy", "zeta-deploy"]

    # model_name filter keeps a single match
    provider_models[0]["models"] = []
    inject_custom_enabled_models(
        provider_models,
        enabled,
        model_name="beta-deploy",
        model_type="llm",
    )
    assert [m["model_name"] for m in provider_models[0]["models"]] == ["beta-deploy"]

    # embeddings type + tool_calling=True must not inject (custom embeddings are not tools)
    provider_models[0]["models"] = []
    inject_custom_enabled_models(
        provider_models,
        enabled,
        model_type="embeddings",
        metadata_filters={"tool_calling": True},
    )
    assert provider_models[0]["models"] == []

    provider_models[0]["models"] = []
    inject_custom_enabled_models(
        provider_models,
        {model_status_key("Azure AI Foundry", "text-embed", model_type="embeddings")},
        model_type="embeddings",
    )
    custom = provider_models[0]["models"][0]
    assert custom["model_name"] == "text-embed"
    assert custom["metadata"]["model_type"] == "embeddings"
    assert custom["metadata"]["tool_calling"] is False


def test_inject_custom_enabled_models_creates_provider_stub_for_embeddings():
    """Foundry has no seed embeddings; inject must still create a provider row."""
    provider_models: list[dict] = []
    inject_custom_enabled_models(
        provider_models,
        {model_status_key("Azure AI Foundry", "my-embed-deploy", model_type="embeddings")},
        model_type="embeddings",
    )

    assert len(provider_models) == 1
    assert provider_models[0]["provider"] == "Azure AI Foundry"
    models = provider_models[0]["models"]
    assert len(models) == 1
    assert models[0]["model_name"] == "my-embed-deploy"
    assert models[0]["metadata"]["model_type"] == "embeddings"


def test_inject_custom_enabled_models_uses_persisted_type():
    provider_models = [
        {
            "provider": "Azure AI Foundry",
            "models": [],
            "num_models": 0,
        }
    ]
    inject_custom_enabled_models(
        provider_models,
        {
            model_status_key("Azure AI Foundry", "team-chat", model_type="llm"),
            model_status_key("Azure AI Foundry", "vector-prod", model_type="embeddings"),
        },
    )

    models = provider_models[0]["models"]
    assert {(model["model_name"], model["metadata"]["model_type"]) for model in models} == {
        ("team-chat", "llm"),
        ("vector-prod", "embeddings"),
    }


def test_inject_legacy_custom_enabled_model_defaults_to_llm():
    provider_models = [
        {
            "provider": "Azure AI Foundry",
            "models": [],
            "num_models": 0,
        }
    ]

    inject_custom_enabled_models(
        provider_models,
        {"Azure AI Foundry::legacy-deploy"},
    )

    models = provider_models[0]["models"]
    assert [(model["model_name"], model["metadata"]["model_type"]) for model in models] == [("legacy-deploy", "llm")]


def test_inject_custom_enabled_models_does_not_synthesize_non_custom_provider():
    provider_models = [
        {
            "provider": "OpenAI",
            "models": [],
            "num_models": 0,
        }
    ]

    inject_custom_enabled_models(
        provider_models,
        {"OpenAI::gpt-5-chat-latest"},
        model_type="llm",
        metadata_filters={"tool_calling": True},
    )

    assert provider_models[0]["models"] == []


async def test_provider_cleanup_migrates_legacy_entries_before_removing_target_provider():
    variable_id = uuid4()
    variable_service = SimpleNamespace(
        get_variable_object=AsyncMock(
            return_value=SimpleNamespace(
                id=variable_id,
                value=json.dumps(
                    [
                        "gpt-4o-mini",
                        "OpenAI::custom-deployment",
                        "Azure AI Foundry::gpt-4o-mini",
                        "Anthropic::claude-3-5-sonnet-latest",
                        "unknown-legacy-model",
                    ]
                ),
            )
        ),
        update_variable_fields=AsyncMock(),
        delete_variable=AsyncMock(),
    )
    providers_by_name = build_model_providers_by_name(CATALOG_WITH_SHARED_ALIAS)

    await _cleanup_model_list_variable(
        variable_service,
        uuid4(),
        "__disabled_models__",
        "OpenAI",
        providers_by_name,
        session=SimpleNamespace(),
    )

    variable_service.delete_variable.assert_not_awaited()
    update = variable_service.update_variable_fields.await_args.kwargs["variable"]
    assert set(json.loads(update.value)) == {
        "Azure AI Foundry::gpt-4o-mini",
        "Anthropic::claude-3-5-sonnet-latest",
        "unknown-legacy-model",
    }


async def test_provider_cleanup_ignores_non_string_model_entries():
    variable_id = uuid4()
    variable_service = SimpleNamespace(
        get_variable_object=AsyncMock(
            return_value=SimpleNamespace(
                id=variable_id,
                value=json.dumps(
                    [
                        "OpenAI::custom-deployment",
                        7,
                        "Anthropic::claude-3-5-sonnet-latest",
                    ]
                ),
            )
        ),
        update_variable_fields=AsyncMock(),
        delete_variable=AsyncMock(),
    )

    await _cleanup_model_list_variable(
        variable_service,
        uuid4(),
        "__disabled_models__",
        "OpenAI",
        build_model_providers_by_name(CATALOG_WITH_SHARED_ALIAS),
        session=SimpleNamespace(),
    )

    variable_service.delete_variable.assert_not_awaited()
    update = variable_service.update_variable_fields.await_args.kwargs["variable"]
    assert json.loads(update.value) == ["Anthropic::claude-3-5-sonnet-latest"]


def test_decision_enablement_does_not_enable_same_named_chat():
    rows = [
        {
            "provider": "OpenAI",
            "models": [
                {"model_name": "shared", "metadata": {"model_type": "llm", "default": True}},
                {"model_name": "shared", "metadata": {"model_type": "decision", "default": False}},
            ],
        }
    ]
    flags = _build_model_default_flags(rows)
    disabled = {"OpenAI::shared"}
    enabled = set()
    _update_model_sets(
        [ModelStatusUpdate(provider="OpenAI", model_id="shared", model_type="decision", enabled=True)],
        disabled,
        enabled,
        flags,
        models_api._build_model_types_by_identity(rows),
    )
    assert disabled == {"OpenAI::llm::shared"}
    assert enabled == {"OpenAI::decision::shared"}


async def test_decision_validation_request_uses_decision_endpoint(monkeypatch):
    from unittest.mock import Mock

    from lfx.base.models import unified_models

    monkeypatch.setattr(models_api, "_require_provider", AsyncMock())
    # Saved and environment settings are merged in; none here, so the check sees exactly what was sent.
    monkeypatch.setattr(unified_models, "get_all_variables_for_provider", lambda *_, **__: {})
    validate = Mock()
    monkeypatch.setattr(unified_models, "validate_model_provider_key", validate)
    user = SimpleNamespace(id=uuid4())
    result = await models_api.validate_provider(
        models_api.ValidateProviderRequest(
            provider="OpenAI",
            variables={"OPENAI_API_KEY": "test-value"},
            model_type="decision",
            model_name="gpt-6-luna",
        ),
        current_user=user,
        provider_policy_attributes={},
    )
    assert result.valid
    validate.assert_called_once_with(
        "OpenAI",
        {"OPENAI_API_KEY": "test-value"},
        "gpt-6-luna",
        model_type="decision",
        user_id=user.id,
        policy_attributes={},
    )


@pytest.mark.parametrize(
    ("provider", "model_type", "model_name"),
    [
        ("OpenAI", "decision", "gpt-6-luna"),
        ("TypeSafe", None, None),
        ("Perplexity", None, None),
    ],
)
async def test_decision_credential_validation_never_invokes_denied_model(monkeypatch, provider, model_type, model_name):
    from unittest.mock import Mock

    from fastapi import HTTPException
    from lfx.base.models import unified_models
    from lfx.base.models.decision_constants import DECISION_MODELS_DETAILED
    from lfx.base.models.decisions import providers
    from lfx.services import model_provider_policy
    from lfx.services.model_provider_policy import (
        ModelProviderPolicyContext,
        ModelProviderPolicyPurpose,
        ModelProviderPolicySnapshot,
    )

    provider_id = provider.lower()
    # A named model is checked as named; with none, the check falls back to any
    # allowed decision model, so every one of them is blocked here.
    denied = [model_name] if model_name else [r["name"] for r in DECISION_MODELS_DETAILED if r["provider"] == provider]
    policy = ModelProviderPolicySnapshot(
        context=ModelProviderPolicyContext(user_id="caller"),
        purpose=ModelProviderPolicyPurpose.USE,
        candidate_provider_ids=frozenset({provider_id}),
        allowed_provider_ids=frozenset({provider_id}),
        blocked_model_keys=frozenset(f"{provider_id}::decision::{name}" for name in denied),
    )
    monkeypatch.setattr(models_api, "_require_provider", AsyncMock())
    monkeypatch.setattr(unified_models, "get_all_variables_for_provider", lambda *_, **__: {})
    resolver = Mock(return_value=policy)
    monkeypatch.setattr(model_provider_policy, "resolve_model_provider_policy", resolver)
    validate = Mock()
    monkeypatch.setattr(providers, "validate_decision_provider_key", validate)
    user = SimpleNamespace(id=uuid4())
    with pytest.raises(HTTPException) as error:
        await models_api.validate_provider(
            models_api.ValidateProviderRequest(
                provider=provider, variables={}, model_type=model_type, model_name=model_name
            ),
            current_user=user,
            provider_policy_attributes={"workspace_id": "workspace"},
        )
    assert error.value.status_code == 404
    validate.assert_not_called()
    assert resolver.call_args.kwargs["user_id"] == user.id
    assert resolver.call_args.kwargs["attributes"] == {"workspace_id": "workspace"}


async def test_narrowing_read_purpose_preserves_both_typed_model_denials(monkeypatch):
    from lfx.services.model_provider_policy import (
        ModelProviderPolicyContext,
        ModelProviderPolicyPurpose,
        ModelProviderPolicySnapshot,
    )

    def snapshot(purpose, model):
        return ModelProviderPolicySnapshot(
            context=ModelProviderPolicyContext(user_id="caller"),
            purpose=purpose,
            candidate_provider_ids=frozenset({"openai"}),
            allowed_provider_ids=frozenset({"openai"}),
            blocked_model_keys=frozenset({f"openai::decision::{model}"}),
        )

    monkeypatch.setattr(
        models_api,
        "_aresolve_policy_for_providers",
        AsyncMock(
            side_effect=[
                snapshot(ModelProviderPolicyPurpose.DISCOVER, "gpt-6-luna"),
                snapshot(ModelProviderPolicyPurpose.USE, "other-judge"),
            ]
        ),
    )
    policy = await models_api._aresolve_read_policy(
        SimpleNamespace(id=uuid4()),
        "use",
        default=ModelProviderPolicyPurpose.DISCOVER,
        attributes={},
        providers=["OpenAI"],
    )
    assert not policy.allows_model("OpenAI", "gpt-6-luna", model_type="decision")
    assert not policy.allows_model("OpenAI", "other-judge", model_type="decision")
    assert policy.allows_model("OpenAI", "gpt-6-luna", model_type="llm")


@pytest.mark.parametrize("reject_second", [False, True])
async def test_enable_decision_uses_typed_validation_despite_same_named_deprecated_chat(monkeypatch, reject_second):
    import threading
    from unittest.mock import MagicMock, Mock

    from fastapi import HTTPException
    from lfx.base.models import unified_models
    from lfx.services.model_provider_policy import (
        ModelProviderPolicyContext,
        ModelProviderPolicyPurpose,
        ModelProviderPolicySnapshot,
    )

    user = SimpleNamespace(id=uuid4())
    service = MagicMock(spec=models_api.DatabaseVariableService)
    policy = ModelProviderPolicySnapshot(
        context=ModelProviderPolicyContext(user_id=user.id),
        purpose=ModelProviderPolicyPurpose.CONFIGURE,
        candidate_provider_ids=frozenset({"openai"}),
        allowed_provider_ids=frozenset({"openai"}),
    )
    monkeypatch.setattr(models_api, "ensure_variable_permission", AsyncMock())
    monkeypatch.setattr(models_api, "get_variable_service", lambda: service)
    monkeypatch.setattr(models_api, "_aresolve_policy", AsyncMock(return_value=policy))
    monkeypatch.setattr(models_api, "_get_disabled_models", AsyncMock(return_value=set()))
    monkeypatch.setattr(models_api, "_get_enabled_models", AsyncMock(return_value=set()))
    save = AsyncMock()
    monkeypatch.setattr(models_api, "_save_model_list_variable", save)
    monkeypatch.setattr(
        models_api,
        "get_unified_models_detailed",
        lambda **_: [
            {
                "provider": "OpenAI",
                "models": [
                    {"model_name": "shared", "metadata": {"model_type": "llm", "deprecated": True}},
                    {"model_name": "shared", "metadata": {"model_type": "decision"}},
                    {"model_name": "second", "metadata": {"model_type": "decision"}},
                ],
            }
        ],
    )
    loop_thread = threading.get_ident()

    def load_settings(*_args, **_kwargs):
        assert threading.get_ident() != loop_thread
        return {}

    def validate_key(*_args, model_name, **_kwargs):
        assert threading.get_ident() != loop_thread
        save.assert_not_called()
        if reject_second and model_name == "second":
            msg = "Invalid second model key"
            raise ValueError(msg)

    settings = Mock(side_effect=load_settings)
    monkeypatch.setattr(unified_models, "get_all_variables_for_provider", settings)
    validate = Mock(side_effect=validate_key)
    monkeypatch.setattr(unified_models, "validate_model_provider_key", validate)
    kwargs = {
        "session": object(),
        "current_user": user,
        "provider_policy_attributes": {},
        "updates": [
            ModelStatusUpdate(provider="OpenAI", model_id=name, model_type="decision", enabled=True)
            for name in ("shared", "second")
        ],
    }
    if reject_second:
        with pytest.raises(HTTPException) as caught:
            await models_api.update_enabled_models(**kwargs)
        assert caught.value.status_code == 400
        assert caught.value.detail == "Invalid second model key"
        save.assert_not_called()
    else:
        result = await models_api.update_enabled_models(**kwargs)
        assert set(result["enabled_models"]) == {"OpenAI::decision::shared", "OpenAI::decision::second"}
        assert save.await_count == 2
    assert settings.call_count == 2
    assert validate.call_count == 2
    validate.assert_any_call(
        "OpenAI", {}, model_name="shared", model_type="decision", user_id=user.id, policy_attributes={}
    )


@pytest.mark.parametrize(
    ("model_type", "detail"),
    [
        # Decision messages already name the provider.
        ("decision", "Enter the OpenAI API key."),
        ("llm", "Validation failed for OpenAI: Enter the OpenAI API key."),
    ],
)
async def test_a_refused_key_names_the_provider_once(monkeypatch, model_type, detail):
    from unittest.mock import MagicMock, Mock

    from fastapi import HTTPException
    from lfx.base.models import unified_models
    from lfx.services.model_provider_policy import (
        ModelProviderPolicyContext,
        ModelProviderPolicyPurpose,
        ModelProviderPolicySnapshot,
    )

    user = SimpleNamespace(id=uuid4())
    policy = ModelProviderPolicySnapshot(
        context=ModelProviderPolicyContext(user_id=user.id),
        purpose=ModelProviderPolicyPurpose.CONFIGURE,
        candidate_provider_ids=frozenset({"openai"}),
        allowed_provider_ids=frozenset({"openai"}),
    )
    monkeypatch.setattr(models_api, "ensure_variable_permission", AsyncMock())
    monkeypatch.setattr(models_api, "get_variable_service", lambda: MagicMock(spec=models_api.DatabaseVariableService))
    monkeypatch.setattr(models_api, "_aresolve_policy", AsyncMock(return_value=policy))
    monkeypatch.setattr(models_api, "_get_disabled_models", AsyncMock(return_value=set()))
    monkeypatch.setattr(models_api, "_get_enabled_models", AsyncMock(return_value=set()))
    monkeypatch.setattr(
        models_api,
        "get_unified_models_detailed",
        lambda **_: [
            {"provider": "OpenAI", "models": [{"model_name": "shared", "metadata": {"model_type": model_type}}]}
        ],
    )
    monkeypatch.setattr(unified_models, "get_all_variables_for_provider", lambda *_, **__: {})
    monkeypatch.setattr(
        unified_models, "validate_model_provider_key", Mock(side_effect=ValueError("Enter the OpenAI API key."))
    )
    with pytest.raises(HTTPException) as caught:
        await models_api.update_enabled_models(
            session=object(),
            current_user=user,
            provider_policy_attributes={},
            updates=[ModelStatusUpdate(provider="OpenAI", model_id="shared", model_type=model_type, enabled=True)],
        )
    assert caught.value.detail == detail


@pytest.mark.parametrize("operation", ["create", "update"])
async def test_a_key_saved_after_a_decision_check_needs_only_configure_permission(monkeypatch, operation):
    """The save runs no model, so model policy is not its check.

    /models/validate-provider, which does run one, checks it first:
    see test_decision_credential_validation_never_invokes_denied_model.
    """
    from unittest.mock import MagicMock, Mock

    from langflow.api.v1 import variable as variable_api
    from lfx.services.model_provider_policy import ModelProviderPolicyPurpose

    user = SimpleNamespace(id=uuid4())
    variable = variable_api.VariableCreate(name="OPENAI_API_KEY", value="test-value", default_fields=[])
    stored = variable_api.Variable(name=variable.name, value=variable.value, default_fields=[], user_id=user.id)
    service = MagicMock(spec=variable_api.DatabaseVariableService)
    service.list_variables = AsyncMock(return_value=[])
    service.create_variable = AsyncMock(return_value=stored)
    service.update_variable_fields = AsyncMock(return_value=stored)
    monkeypatch.setattr(variable_api, "authorized_or_owner_scoped", AsyncMock(return_value=stored))
    monkeypatch.setattr(variable_api, "get_variable_service", lambda: service)
    monkeypatch.setattr(variable_api, "ensure_variable_permission", AsyncMock())
    require = AsyncMock()
    monkeypatch.setattr(variable_api, "_require_provider", require)
    validate = Mock()
    monkeypatch.setattr(variable_api, "validate_model_provider_key", validate)
    args = {
        "session": object(),
        "variable": variable,
        "current_user": user,
        "provider_policy_attributes": {"workspace_id": "workspace"},
        "checked_model_type": "decision",
    }
    save = variable_api.create_variable
    persistence = service.create_variable
    if operation == "update":
        args["variable"] = variable_api.VariableUpdate(id=stored.id, value="test-value")
        args["variable_id"] = stored.id
        save = variable_api.update_variable
        persistence = service.update_variable_fields
    result = await save(**args)
    assert result.id == stored.id
    persistence.assert_awaited_once()
    validate.assert_not_called()
    assert require.await_args.args[1:] == (
        "OpenAI",
        ModelProviderPolicyPurpose.CONFIGURE,
        {"workspace_id": "workspace"},
    )


DECISION_CATALOG = {
    ("TypeSafe", "jev-latest"),
    ("Perplexity", "pplx-decider-latest"),
    ("Perplexity", "pplx-decider-flash-latest"),
    ("OpenAI", "gpt-6-luna"),
}


def _decision_rows(response):
    return {
        (provider["provider"], model["model_name"]): model["metadata"]
        for provider in response.json()
        for model in provider["models"]
    }


@pytest.mark.usefixtures("active_user")
async def test_list_decision_models_returns_only_typed_decision_rows(client, logged_in_headers, monkeypatch):
    # Keys from a local .env would otherwise turn on live OpenRouter/TypeSafe discovery here.
    monkeypatch.setattr(
        models_api,
        "_get_enabled_providers_result",
        AsyncMock(return_value={"enabled_providers": [], "provider_status": {}}),
    )
    response = await client.get("api/v1/models", params={"model_type": "decision"}, headers=logged_in_headers)
    assert response.status_code == 200
    rows = _decision_rows(response)
    assert set(rows) == DECISION_CATALOG
    assert all(meta["model_type"] == "decision" for meta in rows.values())
    assert all(meta["capabilities"] == ["choice", "boolean", "score"] for meta in rows.values())


@pytest.mark.usefixtures("active_user")
@pytest.mark.parametrize("params", [{"model_type": "decision"}, {}])
async def test_list_decision_models_hides_policy_denied_model(client, logged_in_headers, monkeypatch, params):
    from lfx.services.model_provider_policy import (
        ModelProviderPolicyContext,
        ModelProviderPolicyPurpose,
        ModelProviderPolicySnapshot,
    )

    providers = frozenset({"openai", "typesafe", "perplexity"})
    snapshot = ModelProviderPolicySnapshot(
        context=ModelProviderPolicyContext(user_id="caller"),
        purpose=ModelProviderPolicyPurpose.DISCOVER,
        candidate_provider_ids=providers,
        allowed_provider_ids=providers,
        blocked_model_keys=frozenset({"openai::decision::gpt-6-luna"}),
    )
    monkeypatch.setattr(models_api, "_aresolve_read_policy", AsyncMock(return_value=snapshot))
    response = await client.get("api/v1/models", params=params, headers=logged_in_headers)
    assert response.status_code == 200
    rows = {
        (provider["provider"], model["model_name"], model["metadata"].get("model_type"))
        for provider in response.json()
        for model in provider["models"]
    }
    assert {(p, m) for p, m, kind in rows if kind == "decision"} == DECISION_CATALOG - {("OpenAI", "gpt-6-luna")}
    if not params:
        # Only decision rows are filtered; OpenAI's chat models stay listed.
        assert any(provider == "OpenAI" and kind == "llm" for provider, _, kind in rows)


@pytest.mark.parametrize(
    ("name", "checked_model_type", "chat_checked"),
    [
        ("PERPLEXITY_API_KEY", None, False),
        ("PERPLEXITY_API_KEY", "decision", False),
        ("OPENAI_API_KEY", None, True),
        ("OPENAI_API_KEY", "decision", False),
        # A provider with no decision models has no decision check to stand in for its own.
        ("ANTHROPIC_API_KEY", "decision", True),
    ],
)
async def test_a_key_save_never_repeats_a_decision_check(monkeypatch, name, checked_model_type, chat_checked):
    """A decision check is billed, so a decision-only key, or one just checked for decisions, isn't checked again."""
    from unittest.mock import MagicMock, Mock

    from langflow.api.v1 import variable as variable_api

    user = SimpleNamespace(id=uuid4())
    variable = variable_api.VariableCreate(name=name, value="test-value", default_fields=[])
    stored = variable_api.Variable(name=variable.name, value=variable.value, default_fields=[], user_id=user.id)
    service = MagicMock(spec=variable_api.DatabaseVariableService)
    service.list_variables = AsyncMock(return_value=[])
    service.create_variable = AsyncMock(return_value=stored)
    monkeypatch.setattr(variable_api, "get_variable_service", lambda: service)
    monkeypatch.setattr(variable_api, "ensure_variable_permission", AsyncMock())
    monkeypatch.setattr(variable_api, "_require_provider", AsyncMock())
    monkeypatch.setattr(variable_api, "get_all_variables_for_provider", lambda *_: {})
    validate = Mock()
    monkeypatch.setattr(variable_api, "validate_model_provider_key", validate)
    await variable_api.create_variable(
        session=object(),
        variable=variable,
        current_user=user,
        provider_policy_attributes={},
        checked_model_type=checked_model_type,
    )
    assert validate.called is chat_checked
    service.create_variable.assert_awaited_once()


@pytest.mark.usefixtures("active_user")
@pytest.mark.parametrize(("checked_model_type", "status_code"), [("decision", 201), (None, 400)])
async def test_a_decision_picker_saves_a_decisions_only_openai_key_with_one_check(
    client, logged_in_headers, monkeypatch, checked_model_type, status_code
):
    """Model Providers' decision check is the only one: the save neither repeats it nor needs chat access.

    Only the two outbound calls are replaced, so a second check anywhere in the backend is counted.
    """
    import sys
    import types

    from lfx.base.models.decisions import providers as decision_providers

    decision_checks, chat_calls = [], []
    monkeypatch.setattr(
        decision_providers, "validate_decision_provider_key", lambda *args: decision_checks.append(args)
    )

    class NoChatAccess:
        def __init__(self, **_kwargs):
            pass

        def invoke(self, prompt):
            chat_calls.append(prompt)
            # How OpenAI refuses a key restricted to other endpoints.
            msg = "Error code: 401 - You have insufficient permissions for this operation."
            raise RuntimeError(msg)

    monkeypatch.setitem(sys.modules, "langchain_openai", types.SimpleNamespace(ChatOpenAI=NoChatAccess))
    # The checks under count, not endpoints: an environment base URL would stop the chat check early.
    for name in ("OPENAI_BASE_URL", "OPENAI_API_BASE", "LANGFLOW_OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    # Login imports CI's environment credentials before the test body runs.
    variables = await client.get("api/v1/variables/", headers=logged_in_headers)
    assert variables.status_code == 200
    for variable in variables.json():
        if variable["name"] in {"OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE", "LANGFLOW_OPENAI_BASE_URL"}:
            deleted = await client.delete(f"api/v1/variables/{variable['id']}", headers=logged_in_headers)
            assert deleted.status_code == 204, deleted.text
    key = "sk-decisions-only"  # pragma: allowlist secret
    check = await client.post(
        "api/v1/models/validate-provider",
        headers=logged_in_headers,
        json={"provider": "OpenAI", "variables": {"OPENAI_API_KEY": key}, "model_type": "decision"},
    )
    assert check.json()["valid"] is True
    save = await client.post(
        "api/v1/variables/",
        headers=logged_in_headers,
        params={"checked_model_type": checked_model_type} if checked_model_type else {},
        json={"name": "OPENAI_API_KEY", "value": key, "type": "Credential", "default_fields": []},
    )
    assert save.status_code == status_code, save.text
    assert len(decision_checks) == 1
    assert len(chat_calls) == (0 if checked_model_type else 1)


@pytest.mark.parametrize(
    ("sent", "checked_base_url"),
    [
        # The dialog can't read back a Credential-type base URL, so the saved one counts.
        ({"OPENAI_API_KEY": "sk-typed"}, "https://proxy.example/v1"),
        # Clearing it in the dialog sends "", which wins over the saved value.
        ({"OPENAI_API_KEY": "sk-typed", "OPENAI_BASE_URL": ""}, ""),
        # A saved or server key never rides with an endpoint the caller names.
        ({"OPENAI_BASE_URL": "https://attacker.example/v1"}, "https://attacker.example/v1"),
    ],
)
async def test_a_key_check_sees_the_saved_configuration(monkeypatch, sent, checked_base_url):
    from unittest.mock import Mock

    from lfx.base.models import unified_models

    monkeypatch.setattr(models_api, "_require_provider", AsyncMock())
    monkeypatch.setattr(
        unified_models,
        "get_all_variables_for_provider",
        lambda *_, **__: {"OPENAI_BASE_URL": "https://proxy.example/v1"},
    )
    validate = Mock()
    monkeypatch.setattr(unified_models, "validate_model_provider_key", validate)
    await models_api.validate_provider(
        models_api.ValidateProviderRequest(provider="OpenAI", variables=sent, model_type="decision"),
        current_user=SimpleNamespace(id=uuid4()),
        provider_policy_attributes={},
    )
    checked = validate.call_args.args[1]
    assert checked.get("OPENAI_API_KEY") == sent.get("OPENAI_API_KEY")
    assert checked["OPENAI_BASE_URL"] == checked_base_url


async def test_replacement_key_skips_broken_saved_secret_and_loads_settings_off_loop(monkeypatch):
    import threading
    from contextlib import asynccontextmanager
    from unittest.mock import Mock

    from lfx.base.models import unified_models
    from lfx.base.models.unified_models import credentials
    from lfx.services.variable import VariableNotFoundError
    from pydantic import SecretStr

    loop_thread = threading.get_ident()
    reads = []

    @asynccontextmanager
    async def session_scope():
        yield object()

    async def get_variable(*, name, **_kwargs):
        assert threading.get_ident() != loop_thread
        reads.append(name)
        if name == "OPENAI_API_KEY":
            msg = "Could not decrypt credential variable 'OPENAI_API_KEY'."
            raise ValueError(msg)
        if name == "OPENAI_BASE_URL":
            # Settings may themselves be stored as Credential variables.
            return SecretStr("https://api.openai.com/v1")
        raise VariableNotFoundError(name)

    def read_settings(*args, **kwargs):
        assert threading.get_ident() != loop_thread
        return credentials.get_all_variables_for_provider(*args, **kwargs)

    monkeypatch.setattr(models_api, "_require_provider", AsyncMock())
    monkeypatch.setattr(credentials, "session_scope", session_scope)
    monkeypatch.setattr(credentials, "get_variable_service", lambda: SimpleNamespace(get_variable=get_variable))
    monkeypatch.setattr(unified_models, "get_all_variables_for_provider", read_settings)

    def validate_key(*_args, **_kwargs):
        assert threading.get_ident() != loop_thread

    validate = Mock(side_effect=validate_key)
    monkeypatch.setattr(unified_models, "validate_model_provider_key", validate)
    result = await models_api.validate_provider(
        models_api.ValidateProviderRequest(
            provider="OpenAI", variables={"OPENAI_API_KEY": "replacement-key"}, model_type="decision"
        ),
        current_user=SimpleNamespace(id=uuid4()),
        provider_policy_attributes={},
    )
    assert result.valid
    assert "OPENAI_API_KEY" not in reads
    assert "OPENAI_BASE_URL" in reads
    assert validate.call_args.args[1] == {
        "OPENAI_API_KEY": "replacement-key",
        "OPENAI_BASE_URL": "https://api.openai.com/v1",
    }


async def test_unreadable_saved_endpoint_returns_validation_error(monkeypatch):
    from unittest.mock import Mock

    from lfx.base.models import unified_models

    monkeypatch.setattr(models_api, "_require_provider", AsyncMock())
    monkeypatch.setattr(
        unified_models,
        "get_all_variables_for_provider",
        Mock(side_effect=ValueError("Could not decrypt credential variable 'OPENAI_BASE_URL'.")),
    )
    validate = Mock()
    monkeypatch.setattr(unified_models, "validate_model_provider_key", validate)
    result = await models_api.validate_provider(
        models_api.ValidateProviderRequest(provider="OpenAI", variables={"OPENAI_API_KEY": "replacement-key"}),
        current_user=SimpleNamespace(id=uuid4()),
        provider_policy_attributes={},
    )
    assert not result.valid
    assert "OPENAI_BASE_URL" in result.error
    validate.assert_not_called()


@pytest.mark.usefixtures("active_user")
async def test_openrouter_discovery_and_custom_decision_enablement(client, logged_in_headers, monkeypatch):
    from unittest.mock import Mock

    import httpx
    import requests
    from lfx.base.models import model_utils, unified_models
    from lfx.base.models.decisions import openrouter

    monkeypatch.setattr(
        models_api,
        "_get_enabled_providers_result",
        AsyncMock(
            return_value={
                "provider_status": {"OpenRouter": True},
            }
        ),
    )
    # Exercise the adapter's default flags without sharing its process-wide cache.
    monkeypatch.setattr(openrouter, "_catalog", openrouter._catalog.__wrapped__)
    monkeypatch.setattr(
        openrouter,
        "ssrf_safe_httpx_get",
        lambda *_args, **_kwargs: httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": name,
                        "architecture": {"output_modalities": ["decisions"]},
                        "endpoints": ["/api/alpha/decisions"],
                    }
                    for name in ("author/discovered", "author/other")
                ]
            },
            request=httpx.Request("GET", "https://openrouter.ai/api/v1/models"),
        ),
    )
    monkeypatch.setattr(model_utils, "get_provider_variable_value", lambda *_: None)
    # pragma: allowlist nextline secret
    monkeypatch.setattr(unified_models, "get_all_variables_for_provider", lambda *_: {"OPENROUTER_API_KEY": "test-key"})
    monkeypatch.setattr(requests, "get", Mock(return_value=Mock(status_code=200)))
    response = await client.get("api/v1/models", params={"model_type": "decision"}, headers=logged_in_headers)
    assert response.status_code == 200
    rows = _decision_rows(response)
    assert ("OpenRouter", "author/discovered") in rows
    provider = next(group for group in response.json() if group["provider"] == "OpenRouter")
    assert provider["is_configured"] is True
    assert provider["is_enabled"] is False
    assert all(row["metadata"]["default"] is False for row in provider["models"])
    response = await client.get("api/v1/models/enabled_models", headers=logged_in_headers)
    assert response.status_code == 200
    assert response.json()["enabled_models_by_type"]["OpenRouter"]["decision"] == {
        "author/discovered": False,
        "author/other": False,
    }

    response = await client.post(
        "api/v1/models/enabled_models",
        headers=logged_in_headers,
        json=[
            {
                "provider": "OpenRouter",
                "model_id": "author/discovered",
                "model_type": "decision",
                "enabled": True,
            },
            {
                "provider": "OpenRouter",
                "model_id": "author/new:exacto",
                "model_type": "decision",
                "enabled": True,
            },
        ],
    )
    assert response.status_code == 200, response.text
    response = await client.get("api/v1/models", params={"model_type": "decision"}, headers=logged_in_headers)
    assert response.status_code == 200
    rows = _decision_rows(response)
    assert ("OpenRouter", "author/new:exacto") in rows
    assert rows[("OpenRouter", "author/new:exacto")]["capabilities"] == ["choice", "boolean", "score"]
    response = await client.get("api/v1/models/enabled_models", headers=logged_in_headers)
    assert response.status_code == 200
    assert response.json()["enabled_models_by_type"]["OpenRouter"]["decision"] == {
        "author/discovered": True,
        "author/other": False,
        "author/new:exacto": True,
    }
    response = await client.get(
        "api/v1/models",
        params={"model_type": "decision", "model_name": "author/discovered"},
        headers=logged_in_headers,
    )
    assert set(_decision_rows(response)) == {("OpenRouter", "author/discovered")}


@pytest.mark.usefixtures("active_user")
async def test_typesafe_models_are_discovered_as_decisions_only(client, logged_in_headers, monkeypatch):
    import httpx
    from lfx.base.models.decisions import providers, typesafe

    monkeypatch.setattr(
        models_api,
        "_get_enabled_providers_result",
        AsyncMock(
            return_value={
                "provider_status": {"TypeSafe": True},
            }
        ),
    )
    monkeypatch.setattr("lfx.base.models.model_utils.get_provider_variable_value", lambda *_: "account-key")

    def discover(request):
        assert request.headers["Authorization"] == "Bearer account-key"
        return httpx.Response(200, json={"models": [{"name": "jev-preview"}, {"name": "jev-other"}]})

    monkeypatch.setattr(typesafe, "_catalog", typesafe._catalog.__wrapped__)
    monkeypatch.setattr(
        typesafe, "provider_httpx_client_kwargs", lambda _url: ({"transport": httpx.MockTransport(discover)}, {})
    )
    monkeypatch.setattr(
        "lfx.base.models.unified_models.get_all_variables_for_provider",
        lambda *_: {"TYPESAFE_API_KEY": "account-key"},  # pragma: allowlist secret
    )
    monkeypatch.setattr(providers, "validate_decision_provider_key", lambda *_args, **_kwargs: None)
    response = await client.get("api/v1/models", params={"model_type": "decision"}, headers=logged_in_headers)
    assert response.status_code == 200
    rows = _decision_rows(response)
    assert ("TypeSafe", "jev-preview") in rows
    assert ("TypeSafe", "jev-latest") not in rows
    provider = next(group for group in response.json() if group["provider"] == "TypeSafe")
    assert provider["is_configured"] is True
    assert provider["is_enabled"] is False
    assert all(row["metadata"]["default"] is False for row in provider["models"])
    response = await client.get("api/v1/models/enabled_models", headers=logged_in_headers)
    assert response.status_code == 200
    assert response.json()["enabled_models_by_type"]["TypeSafe"]["decision"] == {
        "jev-preview": False,
        "jev-other": False,
    }
    response = await client.post(
        "api/v1/models/enabled_models",
        headers=logged_in_headers,
        json=[{"provider": "TypeSafe", "model_id": "jev-preview", "model_type": "decision", "enabled": True}],
    )
    assert response.status_code == 200, response.text
    response = await client.get("api/v1/models/enabled_models", headers=logged_in_headers)
    assert response.status_code == 200
    assert response.json()["enabled_models_by_type"]["TypeSafe"]["decision"] == {
        "jev-preview": True,
        "jev-other": False,
    }
    response = await client.get("api/v1/models", params={"model_type": "llm"}, headers=logged_in_headers)
    assert response.status_code == 200
    assert all(group["provider"] != "TypeSafe" for group in response.json())


@pytest.mark.parametrize("failed_provider", ["TypeSafe", "OpenRouter"])
@pytest.mark.parametrize("filtered", [True, False])
async def test_decision_discovery_failure_keeps_other_providers_usable(monkeypatch, failed_provider, filtered):
    from unittest.mock import Mock

    from lfx.base.models import model_utils
    from lfx.base.models.decisions.schema import DecisionConfigurationError
    from lfx.services.model_provider_policy import (
        ModelProviderPolicyContext,
        ModelProviderPolicyPurpose,
        ModelProviderPolicySnapshot,
    )

    provider_ids = frozenset({"openai", "typesafe", "openrouter"})
    policy = ModelProviderPolicySnapshot(
        context=ModelProviderPolicyContext(),
        purpose=ModelProviderPolicyPurpose.DISCOVER,
        candidate_provider_ids=provider_ids,
        allowed_provider_ids=provider_ids,
    )
    monkeypatch.setattr(models_api, "_aresolve_read_policy", AsyncMock(return_value=policy))
    monkeypatch.setattr(
        models_api,
        "_get_enabled_providers_result",
        AsyncMock(
            return_value={
                "provider_status": {"OpenAI": True, failed_provider: True},
            }
        ),
    )
    monkeypatch.setattr(models_api, "_get_disabled_models", AsyncMock(return_value=set()))
    monkeypatch.setattr(models_api, "_get_enabled_models", AsyncMock(return_value=set()))
    monkeypatch.setattr(models_api, "get_default_model", AsyncMock(return_value={}))

    def fetch(_user, provider, kind):
        if provider == failed_provider and kind == "decision":
            msg = "Decision discovery unavailable"
            raise DecisionConfigurationError(msg)
        return []

    fetch_mock = Mock(side_effect=fetch)
    monkeypatch.setattr(model_utils, "get_live_models_for_provider", fetch_mock)
    result = await models_api.list_models(
        provider=["OpenAI"] if filtered else None,
        model_type="llm" if filtered else None,
        session=object(),
        current_user=SimpleNamespace(id=uuid4()),
        provider_policy_attributes={},
    )
    openai = next(row for row in result if row["provider"] == "OpenAI")
    assert any(row["metadata"]["model_type"] == "llm" for row in openai["models"])
    if filtered:
        assert {row["provider"] for row in result} == {"OpenAI"}
        assert all(call.args[1] != failed_provider for call in fetch_mock.call_args_list)
    else:
        failed = next(row for row in result if row["provider"] == failed_provider)
        assert failed["is_configured"] is True
        assert failed["discovery_error"] == "Decision discovery unavailable"
        assert not any(row["metadata"]["model_type"] == "decision" for row in failed["models"])


def test_custom_decision_id_sharing_default_chat_name_survives_reload():
    catalog = [
        {
            "provider": "OpenRouter",
            "models": [
                {"model_name": "openai/gpt-4o", "metadata": {"model_type": "llm", "default": True}},
            ],
        }
    ]
    enabled = set()
    _update_model_sets(
        [ModelStatusUpdate(provider="OpenRouter", model_id="openai/gpt-4o", model_type="decision", enabled=True)],
        set(),
        enabled,
        _build_model_default_flags(catalog),
    )
    assert enabled == {"OpenRouter::decision::openai/gpt-4o"}
    inject_custom_enabled_models(catalog, enabled)
    assert {row["metadata"]["model_type"] for row in catalog[0]["models"]} == {"llm", "decision"}


async def test_embedding_defaults_match_unfiltered_status(monkeypatch):
    from lfx.services.model_provider_policy import (
        ModelProviderPolicyContext,
        ModelProviderPolicyPurpose,
        ModelProviderPolicySnapshot,
    )

    policy = ModelProviderPolicySnapshot(
        context=ModelProviderPolicyContext(),
        purpose=ModelProviderPolicyPurpose.DISCOVER,
        candidate_provider_ids=frozenset({"openai"}),
        allowed_provider_ids=frozenset({"openai"}),
    )
    monkeypatch.setattr(models_api, "_get_disabled_models", AsyncMock(return_value=set()))
    monkeypatch.setattr(models_api, "_get_enabled_models", AsyncMock(return_value=set()))
    # Use the real static catalog; this regression is independent of provider HTTP discovery.
    monkeypatch.setattr(models_api, "replace_with_live_models", lambda *_, **__: None)
    args = {
        "session": object(),
        "current_user": SimpleNamespace(id=uuid4()),
        "provider_policy": policy,
        "provider_status": {"OpenAI": True},
        "providers": ["OpenAI"],
    }
    unfiltered = await models_api._get_enabled_models_result(**args)
    filtered = await models_api._get_enabled_models_result(**args, model_type="embeddings")
    assert (
        filtered["enabled_models_by_type"]["OpenAI"]["embeddings"]
        == unfiltered["enabled_models_by_type"]["OpenAI"]["embeddings"]
    )


async def test_typed_listing_is_enabled_only_through_its_own_type(monkeypatch):
    from lfx.base.models.unified_models import get_unified_models_detailed
    from lfx.services.model_provider_policy import (
        ModelProviderPolicyContext,
        ModelProviderPolicyPurpose,
        ModelProviderPolicySnapshot,
    )

    policy = ModelProviderPolicySnapshot(
        context=ModelProviderPolicyContext(),
        purpose=ModelProviderPolicyPurpose.DISCOVER,
        candidate_provider_ids=frozenset({"openai"}),
        allowed_provider_ids=frozenset({"openai"}),
    )
    embeddings = {
        model_status_key("OpenAI", row["model_name"], "embeddings")
        for group in get_unified_models_detailed(providers=["OpenAI"], model_type="embeddings")
        for row in group["models"]
    }
    monkeypatch.setattr(models_api, "_aresolve_read_policy", AsyncMock(return_value=policy))
    monkeypatch.setattr(
        models_api, "_get_enabled_providers_result", AsyncMock(return_value={"provider_status": {"OpenAI": True}})
    )
    # Every embedding model is off while the default chat models stay on.
    monkeypatch.setattr(models_api, "_get_disabled_models", AsyncMock(return_value=embeddings))
    monkeypatch.setattr(models_api, "_get_enabled_models", AsyncMock(return_value=set()))
    monkeypatch.setattr(models_api, "get_default_model", AsyncMock(return_value={}))
    monkeypatch.setattr(models_api, "replace_with_live_models", lambda *_, **__: None)

    async def is_enabled(model_type):
        result = await models_api.list_models(
            provider=["OpenAI"],
            model_type=model_type,
            session=object(),
            current_user=SimpleNamespace(id=uuid4()),
            provider_policy_attributes={},
        )
        return next(row for row in result if row["provider"] == "OpenAI")["is_enabled"]

    assert embeddings
    assert await is_enabled("llm") is True
    assert await is_enabled("embeddings") is False
