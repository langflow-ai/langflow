"""API-side payload contracts for the Fly.io deployment provider."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from langflow.services.adapters.deployment.fly.constants import FLY_DEFAULT_ORG_SLUG, FLY_MACHINES_API_URL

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


class FlyApiDeploymentListItemProviderData(BaseModel):
    """``provider_data`` of a deployment in list and get responses."""

    name: str
    display_name: str
    url: str
    region: str | None = None
    state: str | None = None
    healthy: bool | None = None
    flows: list[dict] = Field(default_factory=list)
