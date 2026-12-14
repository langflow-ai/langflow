"""Tests for the Fly.io deployment mapper: what the API accepts and what it gives back."""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi import HTTPException
from langflow.api.v1.mappers.deployments import get_mapper
from langflow.api.v1.mappers.deployments.fly import FlyDeploymentMapper
from langflow.api.v1.schemas.deployments import (
    DeploymentCreateRequest,
    DeploymentProviderAccountCreateRequest,
    DeploymentUpdateRequest,
)
from langflow.services.adapters.deployment.fly.constants import FLY_DEPLOYMENT_ADAPTER_KEY
from lfx.services.adapters.schema import AdapterType


@pytest.fixture
def mapper() -> FlyDeploymentMapper:
    return FlyDeploymentMapper()


def _account_request(**provider_data) -> DeploymentProviderAccountCreateRequest:
    return DeploymentProviderAccountCreateRequest(
        name="My Fly account",
        provider_key=FLY_DEPLOYMENT_ADAPTER_KEY,
        provider_data={"api_key": "token", **provider_data},
    )


def test_the_fly_mapper_is_registered():
    assert isinstance(get_mapper(AdapterType.DEPLOYMENT, FLY_DEPLOYMENT_ADAPTER_KEY), FlyDeploymentMapper)


def test_an_account_defaults_to_the_personal_organization_and_the_public_api(mapper):
    account = mapper.resolve_provider_account_create(payload=_account_request(), user_id=uuid4())
    assert account.provider_key == "fly"
    assert account.provider_tenant_id == "personal"
    assert account.provider_url == "https://api.machines.dev"
    assert account.api_key == "token"


def test_an_account_keeps_the_chosen_organization(mapper):
    account = mapper.resolve_provider_account_create(payload=_account_request(org_slug="acme"), user_id=uuid4())
    assert account.provider_tenant_id == "acme"
    verify = mapper.resolve_verify_credentials_for_create(payload=_account_request(org_slug="acme"))
    assert verify.provider_data == {"api_key": "token", "org_slug": "acme"}


def test_the_token_is_never_sent_anywhere_but_fly(mapper):
    # The route turns this into a 400.
    with pytest.raises(ValueError, match="not allowed for provider 'fly'"):
        mapper.resolve_provider_account_create(
            payload=_account_request(url="https://evil.example.com"), user_id=uuid4()
        )


def test_unknown_account_fields_are_refused(mapper):
    with pytest.raises(HTTPException) as error:
        mapper.resolve_provider_account_create(payload=_account_request(tenant_id="x"), user_id=uuid4())
    assert error.value.status_code == 422


def test_account_responses_do_not_carry_the_token(mapper):
    account = mapper.resolve_provider_account_create(payload=_account_request(org_slug="acme"), user_id=uuid4())
    assert mapper.resolve_provider_account_provider_data(account) == {
        "url": "https://api.machines.dev",
        "org_slug": "acme",
    }


def test_create_takes_flow_versions_and_always_makes_a_new_app(mapper):
    version_id = uuid4()
    payload = DeploymentCreateRequest(
        provider_id=uuid4(),
        description="",
        type="agent",
        provider_data={"display_name": "Support Bot", "flow_version_ids": [str(version_id)]},
    )
    assert mapper.util_create_flow_version_ids(payload) == [version_id]
    assert mapper.util_existing_deployment_resource_key_for_create(payload) is None


def test_create_refuses_fields_of_other_providers(mapper):
    payload = DeploymentCreateRequest(
        provider_id=uuid4(),
        description="",
        type="agent",
        provider_data={"display_name": "Support Bot", "flow_version_ids": [str(uuid4())], "llm": "gpt"},
    )
    with pytest.raises(HTTPException) as error:
        mapper.util_create_flow_version_ids(payload)
    assert error.value.status_code == 422


async def test_editing_a_deployment_is_refused_with_a_client_error(mapper):
    with pytest.raises(HTTPException) as error:
        await mapper.resolve_deployment_update(
            user_id=uuid4(),
            deployment_db_id=uuid4(),
            db=None,
            payload=DeploymentUpdateRequest(description="changed"),
        )
    assert error.value.status_code == 422
    assert "cannot be edited yet" in error.value.detail
