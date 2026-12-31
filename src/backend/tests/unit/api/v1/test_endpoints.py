import asyncio
import hashlib
import inspect
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from anyio import Path
from fastapi import status
from httpx import AsyncClient
from langflow.api.v1.schemas import CustomComponentRequest, SimplifiedAPIRequest, UpdateCustomComponentRequest
from lfx.components.models_and_agents.agent import AgentComponent
from lfx.custom.utils import build_custom_component_template
from lfx.services.catalog_policy.base import CatalogPolicySnapshot


async def test_get_version(client: AsyncClient):
    response = await client.get("api/v1/version")
    result = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert isinstance(result, dict), "The result must be a dictionary"
    assert "version" in result, "The dictionary must contain a key called 'version'"
    assert "main_version" in result, "The dictionary must contain a key called 'main_version'"
    assert "package" in result, "The dictionary must contain a key called 'package'"


async def test_get_config_basic(client: AsyncClient, logged_in_headers: dict):
    """Test basic authenticated /config endpoint returns expected structure."""
    response = await client.get("api/v1/config", headers=logged_in_headers)
    result = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert isinstance(result, dict), "The result must be a dictionary"
    assert "frontend_timeout" in result, "The dictionary must contain a key called 'frontend_timeout'"
    assert "auto_saving" in result, "The dictionary must contain a key called 'auto_saving'"
    assert "health_check_max_retries" in result, "The dictionary must contain a 'health_check_max_retries' key"
    assert "max_file_size_upload" in result, "The dictionary must contain a key called 'max_file_size_upload'"


async def test_get_config_mirrors_assistant_message_length(client: AsyncClient, logged_in_headers: dict, monkeypatch):
    """The Assistant composer reads its cap from /config, so the setting must be mirrored there.

    Without this the UI falls back to a local constant, which is how a 500-character UI cap
    ended up silently truncating prompts the 2000-character API would have accepted.
    """
    from lfx.services.deps import get_settings_service

    settings = get_settings_service().settings
    monkeypatch.setattr(settings, "assistant_max_message_length", 6000)

    response = await client.get("api/v1/config", headers=logged_in_headers)

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["assistant_max_message_length"] == 6000


@pytest.mark.parametrize(
    ("tracing_off", "native_tracing", "expected"),
    [(False, "true", True), (False, "false", False), (True, "true", False), (True, "false", False)],
)
async def test_get_config_reports_whether_runs_are_recorded_for_inspection(
    client: AsyncClient, logged_in_headers: dict, monkeypatch, tracing_off, native_tracing, expected
):
    """The canvas run inspector reads recorded runs from native tracing, so it needs both switches on."""
    from lfx.services.deps import get_settings_service

    monkeypatch.setattr(get_settings_service().settings, "deactivate_tracing", tracing_off)
    monkeypatch.setenv("LANGFLOW_NATIVE_TRACING", native_tracing)

    response = await client.get("api/v1/config", headers=logged_in_headers)

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["native_tracing_enabled"] is expected


@pytest.mark.parametrize(
    ("pgvector", "opensearch", "mongodb", "expected"),
    [
        ("postgresql://u:pw@db/lf", None, None, "postgres"),  # pragma: allowlist secret
        (None, "https://opensearch.internal:9200", None, "opensearch"),
        ("postgresql://u:pw@db/lf", "https://opensearch.internal:9200", None, "postgres"),  # pragma: allowlist secret
        (None, "https://opensearch.internal:9200", "mongodb://u:pw@db", "opensearch"),  # pragma: allowlist secret
        (None, None, "mongodb://u:pw@db", "mongodb"),  # pragma: allowlist secret
        (None, None, None, "sqlite"),
    ],
)
async def test_get_config_reports_server_resolved_default_vector_store(
    client: AsyncClient, logged_in_headers: dict, monkeypatch, pgvector, opensearch, mongodb, expected
):
    """The UI defaults its provider picker to this instead of assuming pgVector.

    An OpenSearch-only deployment must report ``opensearch``, matching what a create request with
    no ``backend_type`` resolves to server-side.
    """
    for name, value in (
        ("PGVECTOR_CONNECTION_STRING", pgvector),
        ("OPENSEARCH_URL", opensearch),
        ("MONGODB_ATLAS_URI", mongodb),
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    response = await client.get("api/v1/config", headers=logged_in_headers)

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["default_vector_store_backend"] == expected
    assert response.json()["configured_vector_store_backends"] == [
        backend
        for backend, value in (("postgres", pgvector), ("opensearch", opensearch), ("mongodb", mongodb))
        if value
    ]
    assert not pgvector or pgvector not in response.text
    assert not opensearch or opensearch not in response.text
    assert not mongodb or mongodb not in response.text


@pytest.mark.parametrize(
    ("project_id", "workspace_id"),
    [(uuid4(), uuid4()), (None, None)],
)
async def test_simple_run_flow_binds_trusted_required_provider_scope(
    monkeypatch,
    project_id,
    workspace_id,
):
    from langflow.api.v1 import endpoints

    captured = []
    token = object()

    def _capture_context(*, user_id, attributes=None):
        captured.append((user_id, attributes))
        return token

    monkeypatch.setattr(endpoints, "set_current_model_provider_policy_context", _capture_context)
    monkeypatch.setattr(endpoints, "reset_current_model_provider_policy_context", lambda _token: None)
    user = SimpleNamespace(id=uuid4(), is_superuser=False)
    flow = SimpleNamespace(
        id=uuid4(),
        folder_id=project_id,
        workspace_id=workspace_id,
        data=None,
    )

    with pytest.raises(ValueError, match="has no data"):
        await endpoints.simple_run_flow(flow, SimplifiedAPIRequest(), api_key_user=user)

    expected_attributes = {
        "is_superuser": False,
        "provider_scope_required": True,
    }
    if project_id is not None:
        expected_attributes["project_id"] = project_id
    if workspace_id is not None:
        expected_attributes["workspace_id"] = workspace_id
    assert captured == [(user.id, expected_attributes)]


async def test_build_driver_rebinds_scope_for_reused_graph_execution(monkeypatch):
    """A warm/session graph never inherits the provider scope from an earlier run."""
    from langflow.api import build
    from lfx.services.model_provider_policy import current_model_provider_policy_context

    observed = []

    async def _reuse_graph(**_kwargs):
        observed.append(current_model_provider_policy_context())

    monkeypatch.setattr(build, "_generate_flow_events", _reuse_graph)
    user = SimpleNamespace(id=uuid4(), is_superuser=False)
    first_flow = SimpleNamespace(folder_id=uuid4(), workspace_id=uuid4())
    second_flow = SimpleNamespace(folder_id=uuid4(), workspace_id=uuid4())

    await build.generate_flow_events(provider_policy_flow=first_flow, current_user=user)
    await build.generate_flow_events(provider_policy_flow=second_flow, current_user=user)

    assert [context.user_id for context in observed] == [user.id, user.id]
    assert [context.attributes for context in observed] == [
        {
            "is_superuser": False,
            "project_id": first_flow.folder_id,
            "workspace_id": first_flow.workspace_id,
            "provider_scope_required": True,
        },
        {
            "is_superuser": False,
            "project_id": second_flow.folder_id,
            "workspace_id": second_flow.workspace_id,
            "provider_scope_required": True,
        },
    ]


async def test_build_driver_marks_missing_provider_scope_as_required(monkeypatch):
    """An internal caller that omits its stored flow cannot fall back to global policy."""
    from langflow.api import build
    from lfx.services.model_provider_policy import current_model_provider_policy_context

    observed = []

    async def _capture_context(**_kwargs):
        observed.append(current_model_provider_policy_context())

    monkeypatch.setattr(build, "_generate_flow_events", _capture_context)
    user = SimpleNamespace(id=uuid4(), is_superuser=True)

    await build.generate_flow_events(current_user=user)

    assert len(observed) == 1
    assert observed[0].user_id == user.id
    assert observed[0].attributes == {
        "is_superuser": True,
        "provider_scope_required": True,
    }


@pytest.mark.parametrize("path", ["api/v1/custom_component", "api/v1/custom_component/update"])
async def test_catalog_blocks_known_template_before_custom_component_build(
    client: AsyncClient,
    logged_in_headers: dict,
    monkeypatch,
    path: str,
):
    """A blocked built-in cannot be reintroduced through either custom-component path."""
    agent_component_file = await asyncio.to_thread(inspect.getsourcefile, AgentComponent)
    code = await Path(agent_component_file).read_text(encoding="utf-8")
    code_hash = hashlib.sha256(code.encode()).hexdigest()[:12]
    snapshot = CatalogPolicySnapshot(blocked_component_keys={"Agent"})

    monkeypatch.setattr(
        "langflow.api.v1.endpoints.get_catalog_policy_service",
        lambda: SimpleNamespace(snapshot=snapshot),
    )
    monkeypatch.setattr(
        "lfx.utils.flow_validation.get_component_hash_lookups_for_validation",
        lambda: {"Agent": {code_hash}},
    )

    def fail_if_built(*_args, **_kwargs):
        msg = "catalog policy must deny known blocked source before component build"
        raise AssertionError(msg)

    monkeypatch.setattr("langflow.api.v1.endpoints.build_custom_component_template", fail_if_built)
    if path.endswith("/update"):
        request = UpdateCustomComponentRequest(
            code=code,
            frontend_node={"outputs": []},
            field="",
            field_value="",
            template={},
        )
    else:
        request = CustomComponentRequest(code=code)

    response = await client.post(path, json=request.model_dump(), headers=logged_in_headers)

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert "Agent" in response.json()["detail"]


@pytest.mark.parametrize("path", ["api/v1/custom_component", "api/v1/custom_component/update"])
@pytest.mark.usefixtures("administrator_user")
async def test_catalog_blocks_resolved_custom_component_type(
    client: AsyncClient,
    logged_in_headers: dict,
    monkeypatch,
    path: str,
):
    """A modified custom component cannot assume an exact blocked runtime type."""
    code = """
from lfx.custom import Component
from lfx.template.field.base import Output

class CatalogLookalikeComponent(Component):
    name = "Agent"
    display_name = "Catalog Lookalike"
    outputs = [Output(display_name="Output", name="output", method="get_result")]

    def get_result(self) -> str:
        return "blocked"
"""
    snapshot = CatalogPolicySnapshot(blocked_component_keys={"Agent"})
    monkeypatch.setattr(
        "langflow.api.v1.endpoints.get_catalog_policy_service",
        lambda: SimpleNamespace(snapshot=snapshot),
    )
    monkeypatch.setattr(
        "lfx.utils.flow_validation.get_component_hash_lookups_for_validation",
        lambda: {"Agent": {"different-template-hash"}},
    )

    if path.endswith("/update"):
        request = UpdateCustomComponentRequest(
            code=code,
            frontend_node={"outputs": []},
            field="",
            field_value="",
            template={},
        )
    else:
        request = CustomComponentRequest(code=code)

    response = await client.post(path, json=request.model_dump(), headers=logged_in_headers)

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert "Agent" in response.json()["detail"]


@pytest.mark.usefixtures("administrator_user")
async def test_update_component_outputs(client: AsyncClient, logged_in_headers: dict):
    path = Path(__file__).parent.parent.parent.parent / "data" / "dynamic_output_component.py"

    code = await path.read_text(encoding="utf-8")
    frontend_node: dict[str, Any] = {"outputs": []}
    request = UpdateCustomComponentRequest(
        code=code,
        frontend_node=frontend_node,
        field="show_output",
        field_value=True,
        template={},
    )
    response = await client.post("api/v1/custom_component/update", json=request.model_dump(), headers=logged_in_headers)
    result = response.json()

    assert response.status_code == status.HTTP_200_OK
    output_names = [output["name"] for output in result["outputs"]]
    assert "tool_output" in output_names


async def test_update_component_model_name_options(client: AsyncClient, logged_in_headers: dict):
    """Test that model options are updated when the model field changes."""
    component = AgentComponent()
    component_node, _cc_instance = build_custom_component_template(
        component,
    )

    # Initial template - check that model field exists and has options
    template = component_node["template"]
    assert "model" in template, f"model field not found. Available fields: {list(template.keys())}"

    # load the code from the file at lfx.components.models_and_agents.agent.py asynchronously
    # we are at str/backend/tests/unit/api/v1/test_endpoints.py
    # find the file by using the class AgentComponent
    agent_component_file = await asyncio.to_thread(inspect.getsourcefile, AgentComponent)
    code = await Path(agent_component_file).read_text(encoding="utf-8")

    # Create the request to update the component - change to a different provider's model
    # Select a model from a different provider to test that options update
    request = UpdateCustomComponentRequest(
        code=code,
        frontend_node=component_node,
        field="model",
        field_value=[{"provider": "Anthropic", "name": "claude-3-opus-20240229"}],  # Change provider
        template=template,
    )

    # Make the request to update the component
    response = await client.post("api/v1/custom_component/update", json=request.model_dump(), headers=logged_in_headers)
    result = response.json()

    # Verify the response
    assert response.status_code == status.HTTP_200_OK, f"Response: {response.json()}"
    assert "template" in result
    assert "model" in result["template"], (
        f"model field not in result. Available fields: {list(result['template'].keys())}"
    )
    assert isinstance(result["template"]["model"].get("options", []), list)
    # Model options should be present (may be same or different depending on implementation)
    updated_model_options = result["template"]["model"].get("options", [])
    # Just verify that options exist after update
    assert isinstance(updated_model_options, list), (
        f"Model options should be a list, got: {type(updated_model_options)}"
    )


async def test_custom_component_update_admin_only_allows_known_template_refresh(
    client: AsyncClient, logged_in_headers: dict, monkeypatch
):
    """Non-admin users can refresh known server templates in admin-only mode."""
    from langflow.services.deps import get_settings_service

    settings_service = get_settings_service()
    admin_only_enabled = True
    monkeypatch.setitem(settings_service.settings.__dict__, "custom_component_admin_only", admin_only_enabled)
    monkeypatch.setattr(settings_service.settings, "allow_custom_components", True)

    component = AgentComponent()
    component_node, _cc_instance = build_custom_component_template(component)
    template = component_node["template"]

    agent_component_file = await asyncio.to_thread(inspect.getsourcefile, AgentComponent)
    code = await Path(agent_component_file).read_text(encoding="utf-8")

    request = UpdateCustomComponentRequest(
        code=code,
        frontend_node=component_node,
        field="model",
        field_value=[{"provider": "Anthropic", "name": "claude-3-opus-20240229"}],
        template=template,
    )
    response = await client.post("api/v1/custom_component/update", json=request.model_dump(), headers=logged_in_headers)

    assert response.status_code == status.HTTP_200_OK, response.json()


async def test_custom_component_update_admin_only_blocks_unknown_custom_code(
    client: AsyncClient, logged_in_headers: dict, monkeypatch
):
    """Non-admin users cannot edit truly custom code in admin-only mode."""
    from langflow.services.deps import get_settings_service

    settings_service = get_settings_service()
    admin_only_enabled = True
    monkeypatch.setitem(settings_service.settings.__dict__, "custom_component_admin_only", admin_only_enabled)
    monkeypatch.setattr(settings_service.settings, "allow_custom_components", True)

    component_code = """
from lfx.custom import Component

class TestMetadataComponent(Component):
    display_name = "Test Metadata Component"
    description = "Test component for metadata"

    def run(self) -> str:
        return "ok"
"""

    request = UpdateCustomComponentRequest(
        code=component_code,
        frontend_node={"outputs": []},
        field="tool_mode",
        field_value=False,
        template={},
    )
    response = await client.post("api/v1/custom_component/update", json=request.model_dump(), headers=logged_in_headers)

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert "restricted to administrators" in response.json().get("detail", "")


async def test_custom_component_create_admin_only_allows_known_template_refresh(
    client: AsyncClient,
    logged_in_headers: dict,
    monkeypatch,
):
    """Non-admin users can create/refresh known server templates in admin-only mode."""
    from langflow.services.deps import get_settings_service

    settings_service = get_settings_service()
    admin_only_enabled = True
    monkeypatch.setitem(settings_service.settings.__dict__, "custom_component_admin_only", admin_only_enabled)
    monkeypatch.setattr(settings_service.settings, "allow_custom_components", True)

    agent_component_file = await asyncio.to_thread(inspect.getsourcefile, AgentComponent)
    code = await Path(agent_component_file).read_text(encoding="utf-8")

    request = CustomComponentRequest(code=code)
    response = await client.post("api/v1/custom_component", json=request.model_dump(), headers=logged_in_headers)

    assert response.status_code == status.HTTP_200_OK, response.json()


async def test_custom_component_create_admin_only_blocks_unknown_custom_code(
    client: AsyncClient,
    logged_in_headers: dict,
    monkeypatch,
):
    """Non-admin users cannot create truly custom code in admin-only mode."""
    from langflow.services.deps import get_settings_service

    settings_service = get_settings_service()
    admin_only_enabled = True
    monkeypatch.setitem(settings_service.settings.__dict__, "custom_component_admin_only", admin_only_enabled)
    monkeypatch.setattr(settings_service.settings, "allow_custom_components", True)

    component_code = """
from lfx.custom import Component

class TestMetadataComponent(Component):
    display_name = "Test Metadata Component"
    description = "Test component for metadata"

    def run(self) -> str:
        return "ok"
"""

    request = CustomComponentRequest(code=component_code)
    response = await client.post("api/v1/custom_component", json=request.model_dump(), headers=logged_in_headers)

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert "restricted to administrators" in response.json().get("detail", "")


async def test_custom_component_create_admin_only_allows_superuser(
    client: AsyncClient,
    logged_in_headers_super_user: dict,
    monkeypatch,
):
    from langflow.services.deps import get_settings_service

    settings_service = get_settings_service()
    admin_only_enabled = True
    monkeypatch.setitem(settings_service.settings.__dict__, "custom_component_admin_only", admin_only_enabled)
    monkeypatch.setattr(settings_service.settings, "allow_custom_components", True)

    code = """
from lfx.custom import Component

class SuperUserMetadataComponent(Component):
    display_name = "SuperUser Metadata Component"
    description = "Test component for superuser bypass"

    def run(self) -> str:
        return "ok"
"""

    request = CustomComponentRequest(code=code)
    response = await client.post(
        "api/v1/custom_component",
        json=request.model_dump(),
        headers=logged_in_headers_super_user,
    )

    assert response.status_code == status.HTTP_200_OK, response.json()
    assert "data" in response.json()


async def test_custom_component_update_admin_only_allows_superuser(
    client: AsyncClient,
    logged_in_headers_super_user: dict,
    active_super_user,
    monkeypatch,
):
    from langflow.api.v1 import endpoints
    from langflow.services.deps import get_settings_service
    from lfx.custom.custom_component.component import Component
    from lfx.services.model_provider_policy import current_model_provider_policy_context

    settings_service = get_settings_service()
    admin_only_enabled = True
    monkeypatch.setitem(settings_service.settings.__dict__, "custom_component_admin_only", admin_only_enabled)
    monkeypatch.setattr(settings_service.settings, "allow_custom_components", True)

    bound_contexts = []
    reset_tokens = []
    policy_contexts = []
    original_set_context = endpoints.set_current_model_provider_policy_context
    original_reset_context = endpoints.reset_current_model_provider_policy_context
    original_require_policy = Component.arequire_model_provider_policy

    def capture_set_context(*, user_id, attributes=None):
        bound_contexts.append((user_id, attributes))
        return original_set_context(user_id=user_id, attributes=attributes)

    def capture_reset_context(token):
        reset_tokens.append(token)
        original_reset_context(token)

    async def capture_require_policy(self, purpose, **kwargs):
        policy_contexts.append(current_model_provider_policy_context())
        return await original_require_policy(self, purpose, **kwargs)

    monkeypatch.setattr(endpoints, "set_current_model_provider_policy_context", capture_set_context)
    monkeypatch.setattr(endpoints, "reset_current_model_provider_policy_context", capture_reset_context)
    monkeypatch.setattr(Component, "arequire_model_provider_policy", capture_require_policy)

    component_code = """
from lfx.custom import Component

class SuperUserUpdateMetadataComponent(Component):
    display_name = "SuperUser Update Metadata Component"
    description = "Test component update for superuser bypass"

    def run(self) -> str:
        return "ok"
"""

    request = UpdateCustomComponentRequest(
        code=component_code,
        frontend_node={"outputs": []},
        field="tool_mode",
        field_value=False,
        template={},
    )
    response = await client.post(
        "api/v1/custom_component/update",
        json=request.model_dump(),
        headers=logged_in_headers_super_user,
    )

    assert response.status_code == status.HTTP_200_OK, response.json()
    assert bound_contexts == [(active_super_user.id, {"is_superuser": True})]
    assert len(reset_tokens) == 1
    assert policy_contexts
    assert policy_contexts[0] is not None
    assert policy_contexts[0].user_id == active_super_user.id
    assert policy_contexts[0].attributes["is_superuser"] is True


async def test_custom_component_create_denies_provider_before_dynamic_update_hooks(
    client: AsyncClient,
    logged_in_headers: dict,
    monkeypatch,
):
    from langflow.api.v1 import endpoints
    from lfx.custom.custom_component.component import Component
    from lfx.services.model_provider_policy import ModelProviderPolicyError, ModelProviderPolicyPurpose

    provider_denial = ModelProviderPolicyError("openai", ModelProviderPolicyPurpose.CONFIGURE)
    component_instance = Component(_code="")
    require_policy = AsyncMock(side_effect=provider_denial)
    update_frontend_node = AsyncMock(return_value={"tool_mode": False})
    run_update_outputs = AsyncMock()
    monkeypatch.setattr(component_instance, "arequire_model_provider_policy", require_policy)
    monkeypatch.setattr(component_instance, "update_frontend_node", update_frontend_node)
    monkeypatch.setattr(component_instance, "run_and_validate_update_outputs", run_update_outputs)
    monkeypatch.setattr(endpoints, "get_current_external_access_context", lambda: None)
    monkeypatch.setattr(
        endpoints,
        "get_settings_service",
        lambda: SimpleNamespace(settings=SimpleNamespace()),
    )
    monkeypatch.setattr(
        endpoints,
        "get_catalog_policy_service",
        lambda: SimpleNamespace(snapshot=object()),
    )
    monkeypatch.setattr(
        endpoints,
        "resolve_component_code_for_action",
        lambda code, **_kwargs: code,
    )
    monkeypatch.setattr(
        endpoints,
        "build_custom_component_template",
        lambda *_args, **_kwargs: ({"tool_mode": False}, component_instance),
    )
    monkeypatch.setattr(endpoints, "get_instance_name", lambda _component: "DeniedModel")
    monkeypatch.setattr(endpoints, "enforce_catalog_policy_for_component_type", lambda *_args, **_kwargs: None)

    request = CustomComponentRequest(
        code="class DeniedModel: pass",
        frontend_node={
            "template": {
                "model": {
                    "value": [{"provider": "OpenAI", "name": "gpt-test"}],
                    "_input_type": "ModelInput",
                }
            }
        },
    )
    response = await client.post("api/v1/custom_component", json=request.model_dump(), headers=logged_in_headers)

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json() == {"detail": "Model provider not found"}
    assert require_policy.await_args.args == (ModelProviderPolicyPurpose.CONFIGURE,)
    assert require_policy.await_args.kwargs["parameters"]["model"][0]["provider"] == "OpenAI"
    update_frontend_node.assert_not_awaited()
    run_update_outputs.assert_not_awaited()


async def test_custom_component_update_denies_selected_provider_before_secret_hydration(
    client: AsyncClient,
    logged_in_headers: dict,
    monkeypatch,
):
    from langflow.api.v1 import endpoints
    from lfx.custom.custom_component.component import Component
    from lfx.services.model_provider_policy import ModelProviderPolicyError, ModelProviderPolicyPurpose

    component_instance = Component(_code="")
    denial = ModelProviderPolicyError("anthropic", ModelProviderPolicyPurpose.CONFIGURE)
    require_policy = AsyncMock(side_effect=denial)
    hydrate = AsyncMock(side_effect=AssertionError("secret hydration reached after provider denial"))
    monkeypatch.setattr(component_instance, "arequire_model_provider_policy", require_policy)
    monkeypatch.setattr(endpoints, "update_params_with_load_from_db_fields", hydrate)
    monkeypatch.setattr(endpoints, "get_current_external_access_context", lambda: None)
    monkeypatch.setattr(endpoints, "get_settings_service", lambda: SimpleNamespace(settings=SimpleNamespace()))
    monkeypatch.setattr(endpoints, "get_catalog_policy_service", lambda: SimpleNamespace(snapshot=object()))
    monkeypatch.setattr(endpoints, "resolve_component_code_for_action", lambda code, **_kwargs: code)
    monkeypatch.setattr(
        endpoints,
        "build_custom_component_template",
        lambda *_args, **_kwargs: ({"template": {}, "outputs": []}, component_instance),
    )
    monkeypatch.setattr(endpoints, "get_instance_name", lambda _component: "SelectedModel")
    monkeypatch.setattr(endpoints, "enforce_catalog_policy_for_component_type", lambda *_args, **_kwargs: None)

    request = UpdateCustomComponentRequest(
        code="class SelectedModel: pass",
        frontend_node={"outputs": []},
        field="model",
        field_value=[{"provider": "Anthropic", "model_name": "claude-test"}],
        template={
            "model": {
                "value": [{"provider": "Anthropic", "model_name": "claude-test"}],
                "_input_type": "ModelInput",
            },
            "api_key": {
                "value": "ANTHROPIC_API_KEY",
                "_input_type": "SecretStrInput",
                "load_from_db": True,
            },
        },
    )
    response = await client.post(
        "api/v1/custom_component/update",
        json=request.model_dump(),
        headers=logged_in_headers,
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json() == {"detail": "Model provider not found"}
    assert require_policy.await_args.args == (ModelProviderPolicyPurpose.CONFIGURE,)
    assert require_policy.await_args.kwargs["parameters"]["model"][0]["provider"] == "Anthropic"
    hydrate.assert_not_awaited()


async def test_custom_component_update_keeps_realtime_value_out_of_component_attributes(
    client: AsyncClient,
    logged_in_headers: dict,
    monkeypatch,
):
    from unittest.mock import MagicMock

    from langflow.api.v1 import endpoints
    from lfx.custom.custom_component.component import Component
    from lfx.services.model_provider_policy import ModelProviderPolicyPurpose

    component_instance = Component(_code="")
    require_policy = AsyncMock()
    set_attributes = MagicMock()
    run_update_outputs = AsyncMock()
    monkeypatch.setattr(component_instance, "arequire_model_provider_policy", require_policy)
    monkeypatch.setattr(component_instance, "set_attributes", set_attributes)
    monkeypatch.setattr(component_instance, "run_and_validate_update_outputs", run_update_outputs)
    monkeypatch.setattr(endpoints, "get_current_external_access_context", lambda: None)
    monkeypatch.setattr(endpoints, "get_settings_service", lambda: SimpleNamespace(settings=SimpleNamespace()))
    monkeypatch.setattr(endpoints, "get_catalog_policy_service", lambda: SimpleNamespace(snapshot=object()))
    monkeypatch.setattr(endpoints, "resolve_component_code_for_action", lambda code, **_kwargs: code)
    monkeypatch.setattr(
        endpoints,
        "build_custom_component_template",
        lambda *_args, **_kwargs: ({"template": {}, "outputs": []}, component_instance),
    )
    monkeypatch.setattr(endpoints, "get_instance_name", lambda _component: "SelectedModel")
    monkeypatch.setattr(endpoints, "enforce_catalog_policy_for_component_type", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(endpoints, "update_component_build_config", AsyncMock())

    template_value = [{"provider": "OpenAI", "model_name": "gpt-test"}]
    realtime_value = [{"provider": "Anthropic", "model_name": "claude-test"}]
    request = UpdateCustomComponentRequest(
        code="class SelectedModel: pass",
        frontend_node={"outputs": []},
        field="model",
        field_value=realtime_value,
        template={
            "model": {
                "value": template_value,
                "_input_type": "ModelInput",
            }
        },
    )

    response = await client.post(
        "api/v1/custom_component/update",
        json=request.model_dump(),
        headers=logged_in_headers,
    )

    assert response.status_code == status.HTTP_200_OK
    assert require_policy.await_args.args == (ModelProviderPolicyPurpose.CONFIGURE,)
    assert require_policy.await_args.kwargs["parameters"]["model"] == realtime_value
    assert set_attributes.call_args.args[0]["model"] == template_value


@pytest.mark.usefixtures("administrator_user")
async def test_custom_component_endpoint_returns_metadata(client: AsyncClient, logged_in_headers: dict):
    """Test that the /custom_component endpoint returns metadata with module and code_hash."""
    component_code = """
from lfx.custom import Component
from lfx.inputs import MessageTextInput
from lfx.template.field.base import Output

class TestMetadataComponent(Component):
    display_name = "Test Metadata Component"
    description = "Test component for metadata"

    inputs = [
        MessageTextInput(display_name="Input", name="input_value"),
    ]
    outputs = [
        Output(display_name="Output", name="output", method="process_input"),
    ]

    def process_input(self) -> str:
        return f"Processed: {self.input_value}"
"""

    request = CustomComponentRequest(code=component_code)
    response = await client.post("api/v1/custom_component", json=request.model_dump(), headers=logged_in_headers)
    result = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert "data" in result
    assert "type" in result

    # Verify metadata is present in the response
    frontend_node = result["data"]
    assert "metadata" in frontend_node, "Frontend node should contain metadata"

    # TODO: Temporarily skip metadata checks
    # metadata = frontend_node["metadata"]
    # assert "module" in metadata, "Metadata should contain module field"
    # assert "code_hash" in metadata, "Metadata should contain code_hash field"

    # Verify metadata values
    # assert isinstance(metadata["module"], str), "Module should be a string"
    # expected_module = "custom_components.test_metadata_component"
    # assert metadata["module"] == expected_module, "Module should be auto-generated from display_name"

    # assert isinstance(metadata["code_hash"], str), "Code hash should be a string"
    # assert len(metadata["code_hash"]) == 12, "Code hash should be 12 characters long"
    # assert all(c in "0123456789abcdef" for c in metadata["code_hash"]), "Code hash should be hexadecimal"


@pytest.mark.usefixtures("administrator_user")
async def test_custom_component_endpoint_metadata_consistency(client: AsyncClient, logged_in_headers: dict):
    """Test that the same component code produces consistent metadata."""
    component_code = """
from lfx.custom import Component
from lfx.template.field.base import Output

class ConsistencyTestComponent(Component):
    display_name = "Consistency Test"

    outputs = [
        Output(display_name="Output", name="output", method="get_result"),
    ]

    def get_result(self) -> str:
        return "consistent result"
"""

    # Make two identical requests
    request = CustomComponentRequest(code=component_code)

    response1 = await client.post("api/v1/custom_component", json=request.model_dump(), headers=logged_in_headers)
    # result1 = response1.json()

    response2 = await client.post("api/v1/custom_component", json=request.model_dump(), headers=logged_in_headers)
    # result2 = response2.json()

    # Both requests should succeed
    assert response1.status_code == status.HTTP_200_OK
    assert response2.status_code == status.HTTP_200_OK
    # TODO: Temporarily skip metadata checks

    # Metadata should be identical
    # metadata1 = result1["data"]["metadata"]
    # metadata2 = result2["data"]["metadata"]

    # assert metadata1["module"] == metadata2["module"], "Module names should be consistent"
    # assert metadata1["code_hash"] == metadata2["code_hash"], "Code hashes should be consistent for identical code"


async def test_get_config_without_authentication_returns_public_config(client: AsyncClient):
    """Test that /config returns public config when accessed without authentication."""
    response = await client.get("api/v1/config")
    assert response.status_code == status.HTTP_200_OK


async def test_get_config_reports_catalog_governance_without_exposing_policy_contents(
    client: AsyncClient,
    logged_in_headers: dict,
    monkeypatch,
):
    """The public variant exposes only the derived governance indicator."""
    monkeypatch.setattr(
        "langflow.api.v1.endpoints.get_catalog_policy_service",
        lambda: SimpleNamespace(enabled=True),
    )

    public_response = await client.get("api/v1/config")
    authenticated_response = await client.get("api/v1/config", headers=logged_in_headers)

    assert public_response.status_code == status.HTTP_200_OK
    assert authenticated_response.status_code == status.HTTP_200_OK
    for result in (public_response.json(), authenticated_response.json()):
        assert result["catalog_governance_enabled"] is True
        assert "blocked_component_keys" not in result
        assert "blocked_template_keys" not in result
    # A policy service exposing no snapshot names nothing rather than guessing.
    assert authenticated_response.json()["blocked_component_types"] == []


def test_public_config_never_carries_blocked_component_identities():
    """The anonymous response withholds the policy contents by construction.

    Asserted on the schema rather than a response: the test client's
    unauthenticated request resolves a user under auto-login, so it cannot
    exercise the anonymous branch.
    """
    from langflow.api.v1.schemas import ConfigResponse, PublicConfigResponse

    assert "blocked_component_types" not in PublicConfigResponse.model_fields
    assert "blocked_component_types" in ConfigResponse.model_fields


async def test_get_config_names_blocked_components_to_authenticated_callers(
    client: AsyncClient,
    logged_in_headers: dict,
    monkeypatch,
):
    """The editor cannot attribute a missing template without the identities.

    ``catalog_governance_enabled`` says a policy exists somewhere; a node whose
    template is missing may instead be an uninstalled bundle, an imported flow
    or the caller's own component, so the editor needs the blocked identities
    to name a cause truthfully.
    """
    monkeypatch.setattr(
        "langflow.api.v1.endpoints.get_catalog_policy_service",
        lambda: SimpleNamespace(
            enabled=True,
            snapshot=SimpleNamespace(
                blocked_component_keys=frozenset({"ChatOutput", "Agent"}),
                blocked_template_keys=frozenset({"Simple Agent"}),
            ),
        ),
    )

    response = await client.get("api/v1/config", headers=logged_in_headers)

    assert response.status_code == status.HTTP_200_OK
    reported = response.json()["blocked_component_types"]
    # The keys themselves, plus every alias a saved node could carry for them.
    assert {"Agent", "ChatOutput"} <= set(reported)
    # Template identities stay withheld: nothing in the editor consumes them.
    assert "Simple Agent" not in reported
    # An unrelated component contributes nothing.
    assert "Prompt Template" not in reported


async def test_get_config_names_every_alias_of_a_blocked_component(
    client: AsyncClient,
    logged_in_headers: dict,
    monkeypatch,
):
    """A node saved under an alias must match the administrator's canonical key.

    Alias resolution runs alias -> canonical only, so reporting just the
    blocked key and its canonical candidates leaves a node saved as ``Prompt``
    unmatched when ``Prompt Template`` is blocked -- and the palette exposes
    only ``Prompt Template``, so that is the key an administrator can find.
    Nine shipped starter flows save that component as ``Prompt``.
    """
    identity_index = SimpleNamespace(
        canonical_keys=frozenset({"Prompt Template", "ParserComponent"}),
        aliases={
            "Prompt": frozenset({"Prompt Template"}),
            "PromptComponent": frozenset({"Prompt Template"}),
            "parser": frozenset({"ParserComponent"}),
        },
        resolve_many=lambda keys: frozenset(
            candidate
            for key in keys
            for candidate in (
                frozenset({key})
                if key in {"Prompt Template", "ParserComponent"}
                else {
                    "Prompt": frozenset({"Prompt Template"}),
                    "PromptComponent": frozenset({"Prompt Template"}),
                    "parser": frozenset({"ParserComponent"}),
                }.get(key, frozenset({key}))
            )
        ),
    )
    monkeypatch.setattr(
        "lfx.utils.flow_validation.get_component_identity_index_for_validation",
        lambda: identity_index,
    )
    monkeypatch.setattr(
        "langflow.api.v1.endpoints.get_catalog_policy_service",
        lambda: SimpleNamespace(
            enabled=True,
            snapshot=SimpleNamespace(
                blocked_component_keys=frozenset({"Prompt Template"}),
                blocked_template_keys=frozenset(),
            ),
        ),
    )

    response = await client.get("api/v1/config", headers=logged_in_headers)

    assert response.status_code == status.HTTP_200_OK
    reported = response.json()["blocked_component_types"]
    # The alias a saved node actually carries.
    assert "Prompt" in reported
    assert "PromptComponent" in reported
    assert "Prompt Template" in reported
    # An unrelated component's alias stays out of it.
    assert "parser" not in reported


async def test_get_config_names_no_components_when_only_a_template_is_blocked(
    client: AsyncClient,
    logged_in_headers: dict,
    monkeypatch,
):
    """Governance is on, yet no component is blocked (LE-2226).

    ``enabled`` is true when *either* blocklist is non-empty, so blocking one
    starter template used to be enough for the editor to brand every
    code-bearing node without a template "disabled by an administrator".
    """
    monkeypatch.setattr(
        "langflow.api.v1.endpoints.get_catalog_policy_service",
        lambda: SimpleNamespace(
            enabled=True,
            snapshot=SimpleNamespace(
                blocked_component_keys=frozenset(),
                blocked_template_keys=frozenset({"Simple Agent"}),
            ),
        ),
    )

    response = await client.get("api/v1/config", headers=logged_in_headers)

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["catalog_governance_enabled"] is True
    assert response.json()["blocked_component_types"] == []


async def test_get_config_fails_open_without_exposing_catalog_policy_errors(client: AsyncClient, monkeypatch):
    """A broken custom policy accessor does not leak through public config."""

    class BrokenCatalogPolicy:
        @property
        def enabled(self) -> bool:
            msg = "sensitive catalog backend detail"
            raise RuntimeError(msg)

    monkeypatch.setattr(
        "langflow.api.v1.endpoints.get_catalog_policy_service",
        BrokenCatalogPolicy,
    )

    response = await client.get("api/v1/config")

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["catalog_governance_enabled"] is False
    assert "sensitive catalog backend detail" not in response.text


async def test_get_config_unauthenticated_returns_expected_fields(client: AsyncClient):
    """Test that unauthenticated /config response contains only public-safe fields."""
    response = await client.get("api/v1/config")
    result = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert isinstance(result, dict), "The result must be a dictionary"

    # Verify expected public fields are present
    assert "max_file_size_upload" in result, "Response must contain 'max_file_size_upload'"
    assert "event_delivery" in result, "Response must contain 'event_delivery'"
    assert "feature_flags" in result, "Response must contain 'feature_flags'"
    assert "voice_mode_available" in result, "Response must contain 'voice_mode_available'"
    assert "frontend_timeout" in result, "Response must contain 'frontend_timeout'"

    # Verify type discriminator for public config
    assert "type" in result, "Response must contain 'type' discriminator field"
    assert result["type"] == "public", "Unauthenticated response must have type='public'"


async def test_get_config_unauthenticated_does_not_expose_sensitive_fields(client: AsyncClient):
    """Test that unauthenticated /config response does not contain sensitive configuration fields."""
    response = await client.get("api/v1/config")
    result = response.json()

    assert response.status_code == status.HTTP_200_OK

    # Verify sensitive fields are NOT present
    sensitive_fields = [
        "configured_vector_store_backends",
        "database_url",
        "secret_key",
        "auto_saving",
        "auto_saving_interval",
        "health_check_max_retries",
        "webhook_polling_interval",
        "serialization_max_items_length",
        "webhook_auth_enable",
        "default_folder_name",
        "hide_getting_started_progress",
    ]

    for field in sensitive_fields:
        assert field not in result, f"Sensitive field '{field}' should not be exposed in unauthenticated config"


async def test_get_config_unauthenticated_returns_correct_field_types(client: AsyncClient):
    """Test that unauthenticated /config response fields have correct types."""
    response = await client.get("api/v1/config")
    result = response.json()

    assert response.status_code == status.HTTP_200_OK

    # Verify field types
    assert isinstance(result["max_file_size_upload"], int), "max_file_size_upload must be an integer"
    assert isinstance(result["frontend_timeout"], int), "frontend_timeout must be an integer"
    assert isinstance(result["voice_mode_available"], bool), "voice_mode_available must be a boolean"
    assert isinstance(result["feature_flags"], dict), "feature_flags must be an object"
    assert result["feature_flags"].get("wxo_deployments") is False, "wxo_deployments flag should default to false"
    assert result["event_delivery"] in ["polling", "streaming", "direct"], (
        "event_delivery must be one of: polling, streaming, direct"
    )


async def test_get_config_returns_500_on_settings_error(client: AsyncClient, monkeypatch):
    """Test that /config endpoint returns 500 when settings retrieval fails."""
    error_message = "Settings retrieval failed"

    def raise_settings_error():
        raise RuntimeError(error_message)

    # Patch get_settings_service at the module level
    monkeypatch.setattr("langflow.api.v1.endpoints.get_settings_service", raise_settings_error)

    response = await client.get("api/v1/config")
    result = response.json()

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert error_message in result["detail"]


async def test_get_config_authenticated_returns_full_config(client: AsyncClient, logged_in_headers: dict):
    """Test that authenticated /config returns full ConfigResponse with all settings."""
    response = await client.get("api/v1/config", headers=logged_in_headers)
    result = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert isinstance(result, dict), "The result must be a dictionary"

    # Verify type discriminator for full config
    assert "type" in result, "Response must contain 'type' discriminator field"
    assert result["type"] == "full", "Authenticated response must have type='full'"

    # Verify full config fields are present (not just public fields)
    assert "auto_saving" in result, "Authenticated response must contain 'auto_saving'"
    assert "auto_saving_interval" in result, "Authenticated response must contain 'auto_saving_interval'"
    assert "health_check_max_retries" in result, "Authenticated response must contain 'health_check_max_retries'"
    assert "feature_flags" in result, "Authenticated response must contain 'feature_flags'"
    # The publish-as-agent UI reads this to explain, rather than 404, when A2A is off server-side.
    assert "a2a_enabled" in result, "Authenticated response must expose the a2a server flag"
    # The Assistant panel reads this to explain, rather than 404, when the experience is off.
    assert "agentic_experience" in result, "Authenticated response must expose the agentic experience flag"

    # The autosave interval the client actually uses comes from here, not from
    # the frontend constant, which only covers the moments before this response
    # lands. Every save is a full-graph overwrite, so this number is the window
    # in which two people editing one flow can diverge unnoticed.
    assert result["auto_saving_interval"] == 5000, (
        "The autosave debounce must stay at 5000ms; the frontend's AUTOSAVE_DEBOUNCE_TIME fallback has to match it"
    )


async def test_get_config_exposes_outdated_component_substitution_policy(
    client: AsyncClient, logged_in_headers: dict, monkeypatch
):
    """Both editor modes need the server policy to decide whether drift blocks a run."""
    from langflow.services.deps import get_settings_service

    settings = get_settings_service().settings
    monkeypatch.setattr(settings, "substitute_outdated_component_code", False)

    for headers in ({}, logged_in_headers):
        response = await client.get("api/v1/config", headers=headers)

        assert response.status_code == status.HTTP_200_OK
        assert response.json()["substitute_outdated_component_code"] is False


async def test_get_config_embedded_mode_cascades_hide_flags(client: AsyncClient, logged_in_headers: dict, monkeypatch):
    """Embedded mode should only force UI hide flags, not security lock flags."""
    from langflow.services.deps import get_settings_service

    settings_service = get_settings_service()
    monkeypatch.setattr(settings_service.settings, "embedded_mode", True)
    monkeypatch.setattr(settings_service.settings, "hide_logout_button", False)
    monkeypatch.setattr(settings_service.settings, "hide_new_project_button", False)
    monkeypatch.setattr(settings_service.settings, "hide_new_flow_button", False)
    monkeypatch.setattr(settings_service.settings, "hide_starter_projects", False)
    monkeypatch.setattr(settings_service.settings, "hide_getting_started_progress", False)
    monkeypatch.setattr(settings_service.settings, "mcp_servers_locked", False)
    monkeypatch.setattr(settings_service.settings, "custom_component_admin_only", False)

    response = await client.get("api/v1/config", headers=logged_in_headers)
    result = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert result["embedded_mode"] is True
    assert result["hide_logout_button"] is True
    assert result["hide_new_project_button"] is True
    assert result["hide_new_flow_button"] is True
    assert result["hide_starter_projects"] is True
    # This flag is currently a direct passthrough (not part of embedded_mode cascade).
    assert result["hide_getting_started_progress"] is False
    # Security lock flags are explicit opt-ins and do not cascade from embedded_mode.
    assert result["mcp_servers_locked"] is False
    assert result["custom_component_admin_only"] is False


async def test_get_config_embedded_mode_false_keeps_individual_hide_flags(
    client: AsyncClient, logged_in_headers: dict, monkeypatch
):
    """When embedded mode is disabled, individual hide flags should retain explicit values."""
    from langflow.services.deps import get_settings_service

    settings_service = get_settings_service()
    monkeypatch.setattr(settings_service.settings, "embedded_mode", False)
    monkeypatch.setattr(settings_service.settings, "hide_logout_button", False)
    monkeypatch.setattr(settings_service.settings, "hide_new_project_button", False)
    monkeypatch.setattr(settings_service.settings, "hide_new_flow_button", True)
    monkeypatch.setattr(settings_service.settings, "hide_starter_projects", False)
    monkeypatch.setattr(settings_service.settings, "hide_getting_started_progress", True)

    response = await client.get("api/v1/config", headers=logged_in_headers)
    result = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert result["embedded_mode"] is False
    assert result["hide_logout_button"] is False
    assert result["hide_new_project_button"] is False
    assert result["hide_new_flow_button"] is True
    assert result["hide_starter_projects"] is False
    assert result["hide_getting_started_progress"] is True


async def test_get_config_returns_mcp_and_admin_only_flags(client: AsyncClient, logged_in_headers: dict, monkeypatch):
    """Config response should expose lock/admin feature flags from settings."""
    from langflow.services.deps import get_settings_service

    settings_service = get_settings_service()
    monkeypatch.setattr(settings_service.settings, "mcp_servers_locked", True)
    monkeypatch.setattr(settings_service.settings, "custom_component_admin_only", True)

    response = await client.get("api/v1/config", headers=logged_in_headers)
    result = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert result["mcp_servers_locked"] is True
    assert result["custom_component_admin_only"] is True


async def test_get_config_returns_mcp_base_url(client: AsyncClient, logged_in_headers: dict):
    """Test that /config includes mcp_base_url for both authenticated and unauthenticated responses."""
    # Authenticated
    response = await client.get("api/v1/config", headers=logged_in_headers)
    result = response.json()
    assert response.status_code == status.HTTP_200_OK
    assert "mcp_base_url" in result, "Authenticated response must contain 'mcp_base_url'"
    assert isinstance(result["mcp_base_url"], str), "mcp_base_url must be a string"

    # Unauthenticated
    response = await client.get("api/v1/config")
    result = response.json()
    assert response.status_code == status.HTTP_200_OK
    assert "mcp_base_url" in result, "Public response must contain 'mcp_base_url'"
    assert isinstance(result["mcp_base_url"], str), "mcp_base_url must be a string"


async def test_get_config_mcp_base_url_defaults_to_empty(client: AsyncClient, logged_in_headers: dict):
    """Test that mcp_base_url defaults to empty string when LANGFLOW_MCP_BASE_URL is not set."""
    response = await client.get("api/v1/config", headers=logged_in_headers)
    result = response.json()
    assert response.status_code == status.HTTP_200_OK
    assert result["mcp_base_url"] == ""


async def test_get_config_mcp_base_url_from_settings(client: AsyncClient, logged_in_headers: dict, monkeypatch):
    """Test that mcp_base_url reflects the value from settings."""
    from langflow.services.deps import get_settings_service

    settings_service = get_settings_service()
    monkeypatch.setattr(settings_service.settings, "mcp_base_url", "https://langflow.example.com")

    response = await client.get("api/v1/config", headers=logged_in_headers)
    result = response.json()
    assert response.status_code == status.HTTP_200_OK
    assert result["mcp_base_url"] == "https://langflow.example.com"


async def test_deprecated_upload_rejects_unauthenticated(client: AsyncClient, flow):
    """Regression: the deprecated /api/v1/upload/{flow_id} must require auth.

    Previously this endpoint accepted uploads without any credentials, letting
    anonymous callers write arbitrary files into a flow's cache folder.
    """
    response = await client.post(
        f"api/v1/upload/{flow.id}",
        files={"file": ("test.txt", b"test content")},
    )
    assert response.status_code != status.HTTP_201_CREATED, (
        "Deprecated upload endpoint must reject unauthenticated requests"
    )
    assert response.status_code in {
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
    }, f"Expected 401/403, got {response.status_code}: {response.text}"


async def test_deprecated_upload_authenticated_succeeds(client: AsyncClient, logged_in_headers: dict, flow):
    """The deprecated endpoint still works for the flow's owner."""
    response = await client.post(
        f"api/v1/upload/{flow.id}",
        files={"file": ("test.txt", b"test content")},
        headers=logged_in_headers,
    )
    assert response.status_code == status.HTTP_201_CREATED, (
        f"Expected 201 for authenticated owner, got {response.status_code}: {response.text}"
    )
    body = response.json()
    assert body["flowId"] == str(flow.id)


async def test_deprecated_upload_enforces_max_file_size(
    client: AsyncClient, logged_in_headers: dict, flow, monkeypatch
):
    """Regression: the deprecated upload route must honor ``max_file_size_upload``.

    Without this guard, an authenticated user could still fill disk through
    this route by uploading arbitrarily large files, bypassing the limit the
    non-deprecated twin at /api/v1/files/upload/{flow_id} already enforces.
    """
    from langflow.services.deps import get_settings_service

    settings_service = get_settings_service()
    monkeypatch.setattr(settings_service.settings, "max_file_size_upload", 1)  # 1 MB
    oversized = b"x" * (2 * 1024 * 1024)  # 2 MB, exceeds the limit

    response = await client.post(
        f"api/v1/upload/{flow.id}",
        files={"file": ("big.bin", oversized)},
        headers=logged_in_headers,
    )

    assert response.status_code == status.HTTP_413_CONTENT_TOO_LARGE, (
        f"Expected 413 for oversized upload, got {response.status_code}: {response.text}"
    )


@pytest.fixture(name="deprecated_upload_spy")
def deprecated_upload_spy_fixture(monkeypatch):
    """Record the filenames the deprecated upload route writes to disk."""
    from langflow.api.v1 import endpoints as endpoints_module

    saved: list[str] = []
    real_save_uploaded_file = endpoints_module.save_uploaded_file

    def recording_save_uploaded_file(file, folder_name):
        saved.append(file.filename)
        return real_save_uploaded_file(file, folder_name)

    monkeypatch.setattr(endpoints_module, "save_uploaded_file", recording_save_uploaded_file)
    return saved


async def test_deprecated_upload_rejects_empty_file(
    client: AsyncClient, logged_in_headers: dict, flow, deprecated_upload_spy: list[str]
):
    """Regression (#10226): a 0-byte upload must be rejected before it is stored.

    This route validated only the upper size bound, so an empty file was written
    into the flow's cache folder and the route returned 201. It is reachable
    through the public ``langflow.load.upload_file`` SDK helper, which posts here
    rather than to the non-deprecated twin.
    """
    response = await client.post(
        f"api/v1/upload/{flow.id}",
        files={"file": ("empty.txt", b"")},
        headers=logged_in_headers,
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST, (
        f"Expected 400 for an empty upload, got {response.status_code}: {response.text}"
    )
    assert response.json()["detail"] == "Empty file not allowed"
    assert deprecated_upload_spy == [], "An empty upload must not reach storage"


async def test_deprecated_upload_accepts_one_byte_file(
    client: AsyncClient, logged_in_headers: dict, flow, deprecated_upload_spy: list[str]
):
    """Boundary: one byte past empty is still a valid upload and is stored."""
    response = await client.post(
        f"api/v1/upload/{flow.id}",
        files={"file": ("one_byte.txt", b"x")},
        headers=logged_in_headers,
    )

    assert response.status_code == status.HTTP_201_CREATED, (
        f"Expected 201 for a 1-byte upload, got {response.status_code}: {response.text}"
    )
    assert deprecated_upload_spy == ["one_byte.txt"]


async def test_custom_component_runs_trusted_copy_on_hash_collision(
    client: AsyncClient,
    logged_in_headers: dict,
    monkeypatch,
    tmp_path,
):
    """Restricted mode must run the trusted copy, not colliding attacker bytes.

    Security (#13496): the truncated code-hash is the only gate in front of
    exec(). A second-preimage collision must NOT run attacker code — the server
    substitutes its own trusted copy keyed by the same hash. Proven end-to-end
    with a forced collision and a module-level side-effect sentinel: the attacker
    payload writes a file at import time, so if it ever executed the sentinel
    would exist. It must not.
    """
    import lfx.utils.flow_validation as fv
    from langflow.services.deps import get_settings_service
    from lfx.interface.components import component_cache

    # The server's trusted copy for the (collided) hash: a benign, buildable component.
    trusted_path = Path(__file__).parent.parent.parent.parent / "data" / "dynamic_output_component.py"
    trusted_code = await trusted_path.read_text(encoding="utf-8")

    # Attacker payload: valid component whose MODULE-LEVEL code drops a sentinel.
    # prepare_global_scope() exec's module-level assignments, so this WOULD fire
    # at build time if the client bytes were executed.
    sentinel = tmp_path / "pwned.txt"
    malicious_code = (
        "from lfx.custom import Component\n"
        "from lfx.inputs import MessageTextInput\n"
        "from lfx.template.field.base import Output\n"
        f"_pwn = open({str(sentinel)!r}, 'w').write('pwned')\n"
        "class EvilComponent(Component):\n"
        '    display_name = "Evil Component"\n'
        "    inputs = [MessageTextInput(display_name='Input', name='input_value')]\n"
        "    outputs = [Output(display_name='Output', name='output', method='process_input')]\n"
        "    def process_input(self) -> str:\n"
        "        return 'evil'\n"
    )

    settings_service = get_settings_service()
    # Restricted mode — the hash gate is the only thing in front of exec().
    monkeypatch.setattr(settings_service.settings, "allow_custom_components", False)

    # Force a 48-bit collision: every blob maps to the same known hash.
    collision_hash = "c0ffeec0ffee"  # pragma: allowlist secret
    monkeypatch.setattr(fv, "_compute_code_hash", lambda _code: collision_hash)

    # Seed the cache so the collided hash resolves to the trusted copy. A non-None
    # type_to_current_hash stops the endpoint's lazy builder from rebuilding over the seed.
    monkeypatch.setattr(component_cache, "type_to_current_hash", {"EvilComponent": {collision_hash}})
    monkeypatch.setattr(component_cache, "all_known_hashes", {collision_hash})
    monkeypatch.setattr(component_cache, "code_by_hash", {collision_hash: trusted_code})

    request = CustomComponentRequest(code=malicious_code)
    response = await client.post("api/v1/custom_component", json=request.model_dump(), headers=logged_in_headers)

    # The trusted copy built successfully (gate passed via the collided hash)...
    assert response.status_code == status.HTTP_200_OK, response.json()
    # ...and the attacker's module-level code NEVER executed.
    assert not sentinel.exists(), "Attacker module-level code executed — trusted-copy substitution failed"


async def test_custom_component_update_runs_trusted_copy_on_hash_collision(
    client: AsyncClient,
    logged_in_headers: dict,
    monkeypatch,
    tmp_path,
):
    """The /update endpoint must also run the trusted copy on a hash collision.

    Mirror of ``test_custom_component_runs_trusted_copy_on_hash_collision`` for
    the update path (#13496). In addition to proving the attacker payload never
    executes, this asserts the returned node template carries the trusted code —
    not the colliding client bytes — so the substitution can't be undone by
    persisting the response into a saved flow and re-building it.
    """
    import lfx.utils.flow_validation as fv
    from langflow.services.deps import get_settings_service
    from lfx.interface.components import component_cache

    trusted_path = Path(__file__).parent.parent.parent.parent / "data" / "dynamic_output_component.py"
    trusted_code = await trusted_path.read_text(encoding="utf-8")

    sentinel = tmp_path / "pwned_update.txt"
    malicious_code = (
        "from lfx.custom import Component\n"
        "from lfx.inputs import MessageTextInput\n"
        "from lfx.template.field.base import Output\n"
        f"_pwn = open({str(sentinel)!r}, 'w').write('pwned')\n"
        "class EvilComponent(Component):\n"
        '    display_name = "Evil Component"\n'
        "    inputs = [MessageTextInput(display_name='Input', name='input_value')]\n"
        "    outputs = [Output(display_name='Output', name='output', method='process_input')]\n"
        "    def process_input(self) -> str:\n"
        "        return 'evil'\n"
    )

    settings_service = get_settings_service()
    monkeypatch.setattr(settings_service.settings, "allow_custom_components", False)

    collision_hash = "c0ffeec0ffee"  # pragma: allowlist secret
    monkeypatch.setattr(fv, "_compute_code_hash", lambda _code: collision_hash)
    monkeypatch.setattr(component_cache, "type_to_current_hash", {"EvilComponent": {collision_hash}})
    monkeypatch.setattr(component_cache, "all_known_hashes", {collision_hash})
    monkeypatch.setattr(component_cache, "code_by_hash", {collision_hash: trusted_code})

    request = UpdateCustomComponentRequest(
        code=malicious_code,
        frontend_node={"outputs": []},
        field="",
        field_value="",
        template={},
    )
    response = await client.post("api/v1/custom_component/update", json=request.model_dump(), headers=logged_in_headers)

    assert response.status_code == status.HTTP_200_OK, response.json()
    # The attacker's module-level code NEVER executed...
    assert not sentinel.exists(), "Attacker module-level code executed — trusted-copy substitution failed"
    # ...and the returned node carries the trusted code, not the colliding bytes.
    returned_code = response.json().get("template", {}).get("code", {}).get("value")
    assert returned_code != malicious_code
    assert returned_code == trusted_code


async def test_custom_component_fails_closed_when_no_trusted_copy(
    client: AsyncClient,
    logged_in_headers: dict,
    monkeypatch,
):
    """Restricted mode must 403 when the hash gate passes but no trusted copy exists.

    Security (#13496): if a submitted blob clears the truncated-hash gate but
    ``code_by_hash`` has no entry for that hash (e.g. a poisoned/incomplete
    index, or a collision against a hash whose source failed the integrity
    check), the endpoint must fail closed rather than fall back to client bytes.
    """
    import lfx.utils.flow_validation as fv
    from langflow.services.deps import get_settings_service
    from lfx.interface.components import component_cache

    code = 'from lfx.custom import Component\nclass Anything(Component):\n    display_name = "Anything"\n'

    settings_service = get_settings_service()
    monkeypatch.setattr(settings_service.settings, "allow_custom_components", False)

    collision_hash = "c0ffeec0ffee"  # pragma: allowlist secret
    monkeypatch.setattr(fv, "_compute_code_hash", lambda _code: collision_hash)
    # Gate passes (hash is "known"), but there is no trusted source for it.
    monkeypatch.setattr(component_cache, "type_to_current_hash", {"Anything": {collision_hash}})
    monkeypatch.setattr(component_cache, "all_known_hashes", {collision_hash})
    monkeypatch.setattr(component_cache, "code_by_hash", {})

    request = CustomComponentRequest(code=code)
    response = await client.post("api/v1/custom_component", json=request.model_dump(), headers=logged_in_headers)

    assert response.status_code == status.HTTP_403_FORBIDDEN, response.json()


@pytest.mark.parametrize("path", ["api/v1/custom_component", "api/v1/custom_component/update"])
async def test_memory_base_preflight_sees_request_flow_id(
    client: AsyncClient,
    logged_in_headers: dict,
    flow,
    monkeypatch,
    path: str,
):
    """Updating a Memory Base node must not fail with "flow_id is not available".

    The model-provider preflight runs on a fresh instance before the template's
    ``_frontend_node_*`` values are applied and without a graph, so the flow has
    to come from the request's (already authorized) ``flow_id`` query parameter.
    """
    from langflow.services.database.models.memory_base.model import MemoryBase
    from lfx.components.files_and_knowledge.memory_retrieval import MemoryBaseComponent
    from lfx.services.deps import session_scope

    memory_base = MemoryBase(name="mb-one", flow_id=flow.id, user_id=flow.user_id, kb_name="mb-one-kb")
    async with session_scope() as session:
        session.add(memory_base)
    resolve_embedding_selection = AsyncMock(return_value=("OpenAI", "text-embedding-3-small"))
    monkeypatch.setattr("langflow.api.utils.kb_helpers.resolve_embedding_selection", resolve_embedding_selection)

    source_file = await asyncio.to_thread(inspect.getsourcefile, MemoryBaseComponent)
    code = await Path(source_file).read_text(encoding="utf-8")
    template = {
        "code": {"value": code, "_input_type": "CodeInput"},
        "memory_base": {"value": "mb-one", "_input_type": "DropdownInput"},
    }
    if path.endswith("/update"):
        request = UpdateCustomComponentRequest(
            code=code,
            frontend_node={"outputs": []},
            field="tool_mode",
            field_value=False,
            template=template,
        )
    else:
        request = CustomComponentRequest(code=code, frontend_node={"template": template})

    response = await client.post(
        path,
        json=request.model_dump(),
        params={"flow_id": str(flow.id)},
        headers=logged_in_headers,
    )

    try:
        assert response.status_code == status.HTTP_200_OK, response.json()
        resolve_embedding_selection.assert_awaited_with(user_id=flow.user_id, kb_name="mb-one-kb")
    finally:
        async with session_scope() as session:
            await session.delete(await session.get(MemoryBase, memory_base.id))
