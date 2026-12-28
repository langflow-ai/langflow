"""API-side payload contracts for the Fly.io deployment provider."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from langflow.services.adapters.deployment.fly.constants import FLY_DEFAULT_ORG_SLUG, FLY_MACHINES_API_URL
from langflow.services.database.models.deployment_provider_account.utils import validate_provider_url

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class FlyApiProviderAccountCreate(BaseModel):
    """``provider_data`` for creating a Fly.io provider account."""

    model_config = ConfigDict(extra="forbid")

    api_key: NonEmptyStr = Field(description="Fly.io API token. Stored encrypted and never returned.")
    org_slug: NonEmptyStr = Field(
        default=FLY_DEFAULT_ORG_SLUG,
        description="Slug of the Fly.io organization that will own the deployments.",
    )
    url: NonEmptyStr = Field(default=FLY_MACHINES_API_URL, description="Fly Machines API URL.")

    @field_validator("url")
    @classmethod
    def require_https_url(cls, value: str) -> str:
        # The token is sent to this URL, so it must be HTTPS and carry no credentials.
        validate_provider_url(value, field_name="url")
        return value


class FlyApiProviderAccountUpdate(BaseModel):
    """``provider_data`` for replacing the stored Fly.io API token."""

    model_config = ConfigDict(extra="forbid")

    api_key: NonEmptyStr


class FlyApiProviderAccountResponse(BaseModel):
    """Non-sensitive provider account metadata."""

    url: str
    org_slug: str | None = None


class FlyApiDeploymentCreatePayload(BaseModel):
    """``provider_data`` for creating a Fly.io deployment."""

    model_config = ConfigDict(extra="forbid")

    display_name: NonEmptyStr = Field(description="Name shown for the deployment in Langflow.")
    flow_version_ids: list[UUID] = Field(
        min_length=1,
        description="Flow versions of one project to load into the deployment.",
    )
    region: NonEmptyStr | None = Field(default=None, description="Fly.io region code, such as iad.")

    @field_validator("flow_version_ids")
    @classmethod
    def dedupe_flow_version_ids(cls, value: list[UUID]) -> list[UUID]:
        return list(dict.fromkeys(value))


class FlyApiDeploymentUpdatePayload(BaseModel):
    """``provider_data`` for changing a Fly.io deployment in place."""

    model_config = ConfigDict(extra="forbid")

    display_name: NonEmptyStr | None = Field(default=None, description="New name shown in Langflow.")
    add_flow_version_ids: list[UUID] = Field(
        default_factory=list,
        description="Flow versions to load. A version of a flow that is already served replaces it.",
    )
    remove_flow_version_ids: list[UUID] = Field(
        default_factory=list, description="Flow versions to take out of the deployment."
    )

    @field_validator("add_flow_version_ids", "remove_flow_version_ids")
    @classmethod
    def dedupe_flow_version_ids(cls, value: list[UUID]) -> list[UUID]:
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def refuse_a_version_that_is_both_added_and_removed(self) -> FlyApiDeploymentUpdatePayload:
        if set(self.add_flow_version_ids) & set(self.remove_flow_version_ids):
            msg = "A flow version cannot be both added and removed."
            raise ValueError(msg)
        return self


class FlyApiDeploymentListItemProviderData(BaseModel):
    """``provider_data`` of a deployment in list and get responses."""

    name: str
    display_name: str
    url: str
    region: str | None = None
    state: str | None = None
    healthy: bool | None = None
    flows: list[dict] = Field(default_factory=list)
