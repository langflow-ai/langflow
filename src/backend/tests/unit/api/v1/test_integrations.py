"""Effective integration policy and governed provider catalog (INT-7, LE-2465)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from lfx.extension.bundle_registry import BundleRecord, get_default_registry
from lfx.extension.loader._types import LoadedIntegration
from lfx.integrations.capabilities import IntegrationCapabilityManifest
from lfx.services.deps import get_integration_policy_service, get_policy_bundle_service

if TYPE_CHECKING:
    from httpx import AsyncClient

pytestmark = pytest.mark.no_blockbuster

PROVIDER = "google_workspace"
# Keep the absent-provider ceiling independent of installed integration bundles.
UNLOADED_PROVIDER = "test_unloaded_provider"
SEARCH_CAPABILITY = f"{PROVIDER}.drive.files.search"
DELETE_CAPABILITY = f"{PROVIDER}.drive.files.delete"
SEARCH_KEY = f"integrations.{PROVIDER}.drive.search"
DELETE_KEY = f"integrations.{PROVIDER}.drive.delete"


def _manifest() -> IntegrationCapabilityManifest:
    return IntegrationCapabilityManifest(
        schema_version=1,
        provider_id=PROVIDER,
        display_name="Google Workspace",
        docs_url="https://example.invalid/docs",
        auth_profiles=[
            {
                "id": "user",
                "kind": "oauth2_authorization_code",
                "identity": "user_delegated",
                "default_scopes": ["drive.file"],
            }
        ],
        capabilities=[
            {
                "id": SEARCH_CAPABILITY,
                "display_name": "Drive: Search Files",
                "auth_profile_id": "user",
                "identity": "user_delegated",
                "required_scopes": ["drive.file"],
                "conditional_scopes": [
                    {
                        "scope": "drive.readonly",
                        "role": "optional",
                        "condition": {"kind": "input_truthy", "input": "include_shared"},
                    }
                ],
                "policy_keys": [SEARCH_KEY],
                "substrate": "sdk",
                "maturity": "ga",
                "deployment_contexts": ["hosted"],
                "risk": "read",
                "component_ref": "GoogleDriveSearchComponent",
            },
            {
                "id": DELETE_CAPABILITY,
                "display_name": "Drive: Delete File",
                "auth_profile_id": "user",
                "identity": "user_delegated",
                "required_scopes": ["drive.file"],
                "policy_keys": [DELETE_KEY],
                "substrate": "sdk",
                "maturity": "ga",
                "deployment_contexts": ["hosted"],
                "risk": "destructive",
                "component_ref": "GoogleDriveActionComponent",
            },
        ],
    )


@pytest.fixture
def loaded_integration():
    """Install one capability manifest into the process-wide bundle registry."""
    registry = get_default_registry()
    record = BundleRecord(
        bundle="google_workspace_test",
        extension_id="lfx-google-test",
        extension_version="1.13.0",
        slot="extra",
        integrations=(
            LoadedIntegration(
                extension_id="lfx-google-test",
                extension_version="1.13.0",
                bundle="google_workspace_test",
                provider_id=PROVIDER,
                manifest_path=Path("capabilities.v1.json"),
                capability_manifest=_manifest(),
            ),
        ),
    )
    registry.install_bundle(record)
    yield record
    registry.remove_bundle(record.bundle)


@pytest.fixture
def integration_policy():
    """Publish integration governance for one test and restore it afterwards."""
    bundle = get_policy_bundle_service()
    original = bundle.snapshot

    def _publish(
        *,
        providers: frozenset[str] | None = None,
        actions: frozenset[str] = frozenset(),
    ) -> None:
        bundle.publish(
            replace(
                original,
                revision=original.revision + 1,
                initialized=True,
                approved_integration_provider_ids=providers,
                blocked_integration_action_keys=actions,
            )
        )
        get_integration_policy_service().invalidate()

    yield _publish

    bundle.publish(replace(original, revision=bundle.snapshot.revision + 1))
    get_integration_policy_service().invalidate()


@pytest.mark.usefixtures("active_user", "loaded_integration")
async def test_list_integrations_is_unrestricted_without_a_policy(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
) -> None:
    """QA: OSS pass-through behavior remains unchanged when no integration policy is set."""
    response = await client.get("api/v1/integrations", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    providers = {item["provider_id"]: item for item in response.json()["providers"]}
    assert PROVIDER in providers
    entry = providers[PROVIDER]
    assert entry["approved"] is True
    assert entry["enabled"] is False
    assert entry["connection_count"] == 0
    assert {capability["id"] for capability in entry["capabilities"]} == {SEARCH_CAPABILITY, DELETE_CAPABILITY}
    assert all(capability["allowed"] for capability in entry["capabilities"])
    for capability in entry["capabilities"]:
        assert capability["required_scopes"] == ["drive.file"]
        expected_conditional = [
            {
                "scope": "drive.readonly",
                "role": "optional",
                "condition": {"kind": "input_truthy", "input": "include_shared"},
            }
        ]
        assert capability["conditional_scopes"] == (
            expected_conditional if capability["id"] == SEARCH_CAPABILITY else []
        )


@pytest.mark.usefixtures("active_user", "loaded_integration")
async def test_list_integrations_omits_a_provider_outside_the_ceiling(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
    integration_policy,
) -> None:
    """QA: discovery enforces provider policy."""
    integration_policy(providers=frozenset({UNLOADED_PROVIDER}))

    response = await client.get("api/v1/integrations", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    assert [item["provider_id"] for item in response.json()["providers"]] == []


@pytest.mark.usefixtures("active_user", "loaded_integration")
async def test_list_integrations_allows_explicit_deny_all(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
    integration_policy,
) -> None:
    integration_policy(providers=frozenset())

    response = await client.get("api/v1/integrations", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    assert response.json()["providers"] == []


@pytest.mark.usefixtures("active_user", "loaded_integration")
async def test_list_integrations_omits_a_blocked_action(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
    integration_policy,
) -> None:
    """QA: discovery enforces action policy."""
    integration_policy(actions=frozenset({DELETE_KEY}))

    response = await client.get("api/v1/integrations", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    entry = next(item for item in response.json()["providers"] if item["provider_id"] == PROVIDER)
    assert [capability["id"] for capability in entry["capabilities"]] == [SEARCH_CAPABILITY]


@pytest.mark.usefixtures("active_user", "loaded_integration")
async def test_include_blocked_is_refused_for_a_non_superuser(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
    integration_policy,
) -> None:
    """A plain caller may not enumerate the operator's deny decision.

    Mirrors ``/api/v1/all``, starter projects and basic examples: the default
    listing already hides what execution would refuse, and ``include_blocked``
    is the operator panel's view of *why*.
    """
    integration_policy(providers=frozenset({UNLOADED_PROVIDER}), actions=frozenset({DELETE_KEY}))

    response = await client.get("api/v1/integrations?include_blocked=true", headers=logged_in_headers)

    assert response.status_code == 403, response.text
    # The refusal must not leak the decision it is refusing to disclose.
    assert PROVIDER not in response.text
    assert DELETE_KEY not in response.text


@pytest.mark.usefixtures("loaded_integration")
async def test_include_blocked_explains_every_decision_for_the_operator_panel(
    client: AsyncClient,
    logged_in_headers_super_user: dict[str, str],
    integration_policy,
) -> None:
    integration_policy(providers=frozenset({UNLOADED_PROVIDER}), actions=frozenset({DELETE_KEY}))

    response = await client.get("api/v1/integrations?include_blocked=true", headers=logged_in_headers_super_user)

    assert response.status_code == 200, response.text
    entry = next(item for item in response.json()["providers"] if item["provider_id"] == PROVIDER)
    assert entry["approved"] is False
    assert entry["enabled"] is False
    capabilities = {capability["id"]: capability for capability in entry["capabilities"]}
    # The provider is outside the ceiling, so every one of its actions is denied.
    assert capabilities[DELETE_CAPABILITY]["allowed"] is False
    assert capabilities[DELETE_CAPABILITY]["blocked_policy_key"] == DELETE_KEY
    assert capabilities[SEARCH_CAPABILITY]["allowed"] is False


# --------------------------------------------------------------------------- restricted providers

RESTRICTED_ENTRY = {
    "provider_id": PROVIDER,
    "display_name": "Google Workspace",
    "icon": None,
    "reason": "organization_policy",
}


def _restricted_ids(body: dict) -> set[str]:
    return {item["provider_id"] for item in body["restricted_providers"]}


@pytest.mark.usefixtures("active_user", "loaded_integration")
async def test_unrestricted_policy_reports_no_restricted_providers(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
) -> None:
    """With no ceiling and no deny-list, nothing is reported as turned off."""
    response = await client.get("api/v1/integrations", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    assert response.json()["restricted_providers"] == []


@pytest.mark.usefixtures("active_user", "loaded_integration")
async def test_provider_outside_the_ceiling_is_listed_as_restricted_for_a_builder(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
    integration_policy,
) -> None:
    """A builder learns the provider was turned off, at provider level only."""
    integration_policy(providers=frozenset({UNLOADED_PROVIDER}))

    response = await client.get("api/v1/integrations", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert PROVIDER not in {item["provider_id"] for item in body["providers"]}
    entry = next(item for item in body["restricted_providers"] if item["provider_id"] == PROVIDER)
    assert entry == RESTRICTED_ENTRY


@pytest.mark.usefixtures("active_user", "loaded_integration")
async def test_approved_provider_with_every_action_blocked_is_listed_as_restricted(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
    integration_policy,
) -> None:
    """The palette hides it for the same reason, so the builder gets the same explanation."""
    integration_policy(actions=frozenset({SEARCH_KEY, DELETE_KEY}))

    response = await client.get("api/v1/integrations", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert PROVIDER not in {item["provider_id"] for item in body["providers"]}
    assert body["restricted_providers"] == [RESTRICTED_ENTRY]


@pytest.mark.usefixtures("active_user", "loaded_integration")
async def test_provider_with_one_usable_action_is_not_restricted(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
    integration_policy,
) -> None:
    """Action-level blocks stay hidden: the provider is still usable."""
    integration_policy(actions=frozenset({DELETE_KEY}))

    response = await client.get("api/v1/integrations", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert PROVIDER in {item["provider_id"] for item in body["providers"]}
    assert body["restricted_providers"] == []


@pytest.mark.usefixtures("active_user", "loaded_integration")
async def test_explicit_deny_all_lists_every_loaded_provider_as_restricted(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
    integration_policy,
) -> None:
    from langflow.api.v1.integrations import loaded_integrations

    integration_policy(providers=frozenset())

    response = await client.get("api/v1/integrations", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["providers"] == []
    assert _restricted_ids(body) == {integration.provider_id for integration in loaded_integrations()}
    assert PROVIDER in _restricted_ids(body)


@pytest.mark.usefixtures("active_user", "loaded_integration")
@pytest.mark.parametrize("approved", [True, False])
async def test_restricted_providers_never_disclose_actions_or_the_ceiling(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
    integration_policy,
    *,
    approved: bool,
) -> None:
    """Only the provider is named: no capability ids, policy keys, or ceiling entries."""
    integration_policy(
        providers=frozenset({PROVIDER if approved else UNLOADED_PROVIDER}),
        actions=frozenset({SEARCH_KEY, DELETE_KEY}),
    )

    response = await client.get("api/v1/integrations", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    assert PROVIDER in _restricted_ids(response.json())
    for undisclosed in (SEARCH_CAPABILITY, DELETE_CAPABILITY, SEARCH_KEY, DELETE_KEY, UNLOADED_PROVIDER):
        assert undisclosed not in response.text


@pytest.mark.usefixtures("active_user", "loaded_integration")
async def test_restricted_providers_follow_the_provider_filter(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
    integration_policy,
) -> None:
    integration_policy(providers=frozenset())

    matching = await client.get(f"api/v1/integrations?provider={PROVIDER}", headers=logged_in_headers)
    other = await client.get(f"api/v1/integrations?provider={UNLOADED_PROVIDER}", headers=logged_in_headers)

    assert matching.status_code == other.status_code == 200
    assert matching.json()["restricted_providers"] == [RESTRICTED_ENTRY]
    assert other.json()["restricted_providers"] == []


@pytest.mark.usefixtures("loaded_integration")
async def test_restricted_providers_follow_the_flow_policy_scope(
    client: AsyncClient,
    active_user,
    logged_in_headers: dict[str, str],
    monkeypatch,
) -> None:
    """A plugin ceiling scoped to a project decides the list the same way it decides ``/all``."""
    from uuid import uuid4

    from langflow.services.database.models.flow.model import Flow
    from langflow.services.database.models.folder.model import Folder
    from langflow.services.deps import session_scope
    from lfx.services.integration_policy import IntegrationPolicyService

    async with session_scope() as session:
        projects = [Folder(name=f"integration-scope-{uuid4()}", user_id=active_user.id) for _ in range(2)]
        session.add_all(projects)
        await session.flush()
        flows = [
            Flow(
                name=f"integration-scope-flow-{uuid4()}",
                data={"nodes": [], "edges": []},
                user_id=active_user.id,
                folder_id=project.id,
            )
            for project in projects
        ]
        session.add_all(flows)
        await session.flush()
        allowed_project = str(projects[0].id)
        allowed_flow, denied_flow = (str(flow.id) for flow in flows)

    class ProjectScopedPolicy(IntegrationPolicyService):
        """Allow every provider only inside one project, as a workspace plugin might."""

        def get_allowed_provider_ids(self, *, context, candidate_provider_ids, purpose):
            _ = purpose
            project_id = context.attributes.get("project_id")
            return candidate_provider_ids if str(project_id) == allowed_project else frozenset()

    policy = ProjectScopedPolicy()
    monkeypatch.setattr("lfx.services.deps.get_integration_policy_service", lambda: policy)

    unscoped = await client.get(f"api/v1/integrations?provider={PROVIDER}", headers=logged_in_headers)
    in_scope = await client.get(
        f"api/v1/integrations?provider={PROVIDER}&flow_id={allowed_flow}", headers=logged_in_headers
    )
    out_of_scope = await client.get(
        f"api/v1/integrations?provider={PROVIDER}&flow_id={denied_flow}", headers=logged_in_headers
    )

    assert unscoped.status_code == in_scope.status_code == out_of_scope.status_code == 200
    assert unscoped.json()["restricted_providers"] == [RESTRICTED_ENTRY]
    assert [item["provider_id"] for item in in_scope.json()["providers"]] == [PROVIDER]
    assert in_scope.json()["restricted_providers"] == []
    assert out_of_scope.json()["providers"] == []
    assert out_of_scope.json()["restricted_providers"] == [RESTRICTED_ENTRY]


@pytest.mark.usefixtures("loaded_integration")
async def test_operator_listing_adds_only_the_restricted_providers_field(
    client: AsyncClient,
    logged_in_headers_super_user: dict[str, str],
    integration_policy,
) -> None:
    """``include_blocked`` keeps the blocked provider in ``providers`` and also names it as restricted."""
    integration_policy(providers=frozenset({UNLOADED_PROVIDER}))

    response = await client.get("api/v1/integrations?include_blocked=true", headers=logged_in_headers_super_user)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"providers", "restricted_providers", "deployment_context"}
    entry = next(item for item in body["providers"] if item["provider_id"] == PROVIDER)
    assert entry["approved"] is False
    assert {capability["id"] for capability in entry["capabilities"]} == {SEARCH_CAPABILITY, DELETE_CAPABILITY}
    assert next(item for item in body["restricted_providers"] if item["provider_id"] == PROVIDER) == RESTRICTED_ENTRY


@pytest.mark.usefixtures("active_user", "loaded_integration")
async def test_provider_is_enabled_once_the_caller_has_a_connection(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
    integration_policy,
) -> None:
    """QA: policy tests cover user enablement within the operator ceiling."""
    integration_policy(providers=frozenset({PROVIDER}))

    created = await client.post(
        "api/v1/connections",
        json={
            "provider_key": PROVIDER,
            "name": "work",
            "display_name": "Work",
            "ownership_mode": "user",
            "granted_scopes": ["drive.file"],
            "executing_identity": {"identity": "user_delegated"},
            "allow_non_interactive": False,
            "credentials": {"access_token": "token", "token_type": "Bearer"},
        },
        headers=logged_in_headers,
    )
    assert created.status_code == 201, created.text

    response = await client.get(f"api/v1/integrations?provider={PROVIDER}", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    entry = next(item for item in response.json()["providers"] if item["provider_id"] == PROVIDER)
    assert entry["enabled"] is True
    assert entry["connection_count"] == 1


@pytest.mark.usefixtures("active_user", "loaded_integration")
@pytest.mark.parametrize("visibility_mode", ["prefilter", "fallback", "revoked", "oss"])
async def test_shared_connection_counts_match_the_authorized_picker(
    client: AsyncClient, logged_in_headers: dict[str, str], monkeypatch, visibility_mode: str
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from langflow.services.authorization import listing
    from langflow.services.connection import service as connection_service
    from langflow.services.database.models.connection import Connection
    from langflow.services.database.models.user.model import User
    from langflow.services.deps import get_settings_service, session_scope
    from lfx.services.authorization.base import ResourceVisibilityScope

    async with session_scope() as session:
        owner = User(username=f"shared-owner-{uuid4().hex}", password="unused-hash", is_active=True)  # noqa: S106
        session.add(owner)
        await session.flush()
        rows = [
            Connection(
                owner_id=owner.id,
                provider_key=PROVIDER,
                name=name,
                display_name=name,
                executing_identity={"identity": "user_delegated"},
            )
            for name in ("shared", "unshared")
        ]
        session.add_all(rows)
        await session.flush()
        shared_id = rows[0].id
        scope = ResourceVisibilityScope(resource_ids=tuple(row.id for row in rows))

    allowed = visibility_mode in {"prefilter", "fallback"}
    authz = SimpleNamespace(
        is_enabled=AsyncMock(return_value=visibility_mode != "oss"),
        supports_cross_user_fetch=AsyncMock(return_value=True),
        get_resource_visibility=AsyncMock(return_value=None if visibility_mode == "fallback" else scope),
        batch_enforce=AsyncMock(
            side_effect=lambda **kwargs: [
                allowed and obj == f"connection:{shared_id}" for obj, _action in kwargs["requests"]
            ]
        ),
    )
    monkeypatch.setattr(get_settings_service().auth_settings, "AUTHZ_ENABLED", visibility_mode != "oss")
    monkeypatch.setattr(connection_service, "get_authorization_service", lambda: authz)
    monkeypatch.setattr(listing, "get_authorization_service", lambda: authz)

    picker = await client.get(f"api/v1/connections?provider_key={PROVIDER}", headers=logged_in_headers)
    response = await client.get(f"api/v1/integrations?provider={PROVIDER}", headers=logged_in_headers)

    assert picker.status_code == response.status_code == 200
    assert [row["id"] for row in picker.json()] == ([str(shared_id)] if allowed else [])
    entry = response.json()["providers"][0]
    assert entry["connection_count"] == len(picker.json()) == int(allowed)
    assert entry["enabled"] is allowed


@pytest.mark.usefixtures("active_user", "loaded_integration")
async def test_effective_policy_reports_an_unrestricted_default(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
) -> None:
    response = await client.get("api/v1/integrations/policy/effective", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["unrestricted"] is True
    assert body["managed_externally"] is False
    assert body["blocked_action_keys"] == []
    assert PROVIDER in body["loaded_provider_ids"]
    assert PROVIDER in body["approved_provider_ids"]


@pytest.mark.usefixtures("loaded_integration")
async def test_effective_policy_reports_the_ceiling_and_deny_list(
    client: AsyncClient,
    logged_in_headers_super_user: dict[str, str],
    integration_policy,
) -> None:
    integration_policy(providers=frozenset({PROVIDER}), actions=frozenset({DELETE_KEY}))

    response = await client.get("api/v1/integrations/policy/effective", headers=logged_in_headers_super_user)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["unrestricted"] is False
    assert body["approved_provider_ids"] == [PROVIDER]
    assert body["blocked_action_keys"] == [DELETE_KEY]


@pytest.mark.usefixtures("active_user", "loaded_integration")
@pytest.mark.parametrize("approved", [True, False])
async def test_effective_policy_hides_operator_denials_from_plain_callers(
    client: AsyncClient, logged_in_headers: dict[str, str], integration_policy, *, approved: bool
) -> None:
    integration_policy(
        providers=frozenset({PROVIDER if approved else UNLOADED_PROVIDER}), actions=frozenset({DELETE_KEY})
    )

    response = await client.get("api/v1/integrations/policy/effective", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    assert response.json()["blocked_action_keys"] == []
    assert response.json()["loaded_provider_ids"] == ([PROVIDER] if approved else [])
    assert DELETE_KEY not in response.text
    if not approved:
        assert PROVIDER not in response.text


@pytest.mark.usefixtures("active_user", "loaded_integration")
async def test_external_empty_ceiling_is_not_reported_as_unrestricted(
    client: AsyncClient, logged_in_headers: dict[str, str], monkeypatch
) -> None:
    from lfx.services.integration_policy import IntegrationPolicyService

    class DenyAllPolicy(IntegrationPolicyService):
        @property
        def external_approved_integration_provider_ids(self):
            return frozenset()

        def get_allowed_provider_ids(self, **_kwargs):
            return frozenset()

    monkeypatch.setattr("lfx.services.deps.get_integration_policy_service", lambda: DenyAllPolicy())
    monkeypatch.setattr("langflow.api.v1.integrations.get_integration_policy_service", lambda: DenyAllPolicy())

    response = await client.get("api/v1/integrations/policy/effective", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    assert response.json()["approved_provider_ids"] == []
    assert response.json()["unrestricted"] is False
    assert response.json()["managed_externally"] is True


async def test_integration_routes_require_authentication(client: AsyncClient) -> None:
    for path in ("api/v1/integrations", "api/v1/integrations/policy/effective"):
        response = await client.get(path)
        assert response.status_code in {401, 403}, f"{path}: {response.text}"


@pytest.mark.usefixtures("active_user")
@pytest.mark.parametrize("context", ["self_managed", "hosted", "desktop"])
async def test_list_integrations_reports_the_deployment_context(
    client: AsyncClient,
    logged_in_headers: dict[str, str],
    monkeypatch,
    context: str,
) -> None:
    """The connection dialog needs it: hosted offers no pasted Slack tokens."""
    monkeypatch.setenv("LANGFLOW_CONNECTION_OAUTH_CONTEXT", context)

    response = await client.get("api/v1/integrations", headers=logged_in_headers)

    assert response.status_code == 200, response.text
    assert response.json()["deployment_context"] == context
