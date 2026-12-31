"""Adapter-side payload contracts for the Fly.io deployment adapter."""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from lfx.services.adapters.deployment.payloads import DeploymentPayloadSchemas
from lfx.services.adapters.payload import PayloadSlot
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class FlyVerifyCredentialsPayload(BaseModel):
    """Credentials checked before a provider account is saved."""

    model_config = ConfigDict(extra="forbid")

    api_key: NonEmptyStr = Field(description="Fly.io API token.")
    org_slug: NonEmptyStr = Field(description="Slug of the Fly.io organization that owns the deployments.")


class FlyFlowPayload(BaseModel):
    """One flow version to load into the deployed server."""

    model_config = ConfigDict(extra="forbid")

    source_ref: NonEmptyStr = Field(description="Langflow flow version id this flow was built from.")
    flow_id: UUID = Field(description="Langflow flow id. The deployed server keeps the same id.")
    name: NonEmptyStr
    description: str | None = None
    endpoint_name: NonEmptyStr = Field(description="URL-safe name the flow is called by.")
    data: dict[str, Any]
    snapshot_id: NonEmptyStr | None = Field(
        default=None, description="Keep this snapshot id instead of making a new one. Used to roll back."
    )


class FlyDeploymentCreatePayload(BaseModel):
    """Adapter input for creating a Fly deployment."""

    model_config = ConfigDict(extra="forbid")

    display_name: NonEmptyStr
    region: NonEmptyStr | None = None
    flows: list[FlyFlowPayload] = Field(min_length=1)


class FlyDeploymentUpdatePayload(BaseModel):
    """Adapter input for changing a Fly deployment in place."""

    model_config = ConfigDict(extra="forbid")

    display_name: NonEmptyStr | None = None
    upsert_flows: list[FlyFlowPayload] = Field(
        default_factory=list, description="Flow versions to load. A flow already loaded is replaced."
    )
    remove_flow_ids: list[str] = Field(default_factory=list, description="Flows to take out of the deployment.")
    replace_flows: bool = Field(
        default=False, description="Serve exactly upsert_flows and take every other flow out. Used to roll back."
    )


class FlyFlowBinding(BaseModel):
    """A flow loaded in a deployment, and how to call it."""

    source_ref: str | None = Field(default=None, description="Langflow flow version id, when known.")
    snapshot_id: NonEmptyStr = Field(description="Deployment-scoped id of the loaded flow.")
    flow_id: str
    name: str
    endpoint_name: str
    run_url: str


class FlyDeploymentCreateResultData(BaseModel):
    """Adapter output for a created Fly deployment.

    ``api_key`` is only ever present here. It is stored as a secret of the
    Fly app and is not kept by Langflow.
    """

    display_name: NonEmptyStr
    app_name: NonEmptyStr
    url: NonEmptyStr
    region: str | None = None
    api_key: str | None = None
    flows: list[FlyFlowBinding] = Field(default_factory=list)


class FlyDeploymentUpdateResultData(BaseModel):
    """Adapter output for an updated Fly deployment. The URL and API key do not change."""

    display_name: NonEmptyStr
    description: str | None = None
    app_name: NonEmptyStr
    url: NonEmptyStr
    flows: list[FlyFlowBinding] = Field(default_factory=list, description="Every flow the deployment now serves.")
    loaded_flows: list[FlyFlowBinding] = Field(default_factory=list, description="The flows this update loaded.")


class FlyDeploymentItemData(BaseModel):
    """Provider view of one Fly deployment."""

    display_name: NonEmptyStr
    description: str | None = None
    app_name: NonEmptyStr
    url: NonEmptyStr
    region: str | None = None
    state: str | None = Field(default=None, description="State of the Fly Machine, such as started or stopped.")
    healthy: bool | None = Field(default=None, description="Whether the health check of the Machine passes.")
    flows: list[FlyFlowBinding] = Field(default_factory=list)
    flows_readable: bool = Field(
        default=True,
        description=(
            "False when the record of loaded flows is missing or damaged. The flows are then unknown, "
            "not absent: a deployment always serves at least one."
        ),
    )
    metadata_readable: bool = Field(
        default=True,
        description=(
            "False when the Machine or its name record is missing. The name shown is then a stand-in "
            "and the description is unknown, so neither may replace what Langflow has stored."
        ),
    )

    @property
    def snapshot_ids(self) -> list[str]:
        return [flow.snapshot_id for flow in self.flows]


class FlyExecutionInput(BaseModel):
    """Adapter input for running a flow of a deployment."""

    model_config = ConfigDict(extra="forbid")

    flow: str | None = Field(
        default=None,
        description="Snapshot id, flow id or endpoint name of the flow to run. Defaults to the only loaded flow.",
    )
    input_value: str = ""
    input: str | None = Field(default=None, description="Alias of input_value, as Langflow's test chat sends it.")
    input_type: str = "chat"
    output_type: str = "chat"
    session_id: str | None = None
    thread_id: str | None = Field(default=None, description="Alias of session_id, as Langflow's test chat sends it.")
    tweaks: dict[str, Any] | None = None


class FlyExecutionResultData(BaseModel):
    """Adapter output for a finished run. Runs are synchronous."""

    status: Literal["completed"] = "completed"
    flow_id: str
    endpoint_name: str
    session_id: str | None = None
    thread_id: str | None = Field(default=None, description="Same as session_id. Send it back to continue the chat.")
    output_text: str | None = None
    outputs: list[Any] = Field(default_factory=list)


PAYLOAD_SCHEMAS = DeploymentPayloadSchemas(
    deployment_create=PayloadSlot(FlyDeploymentCreatePayload),
    deployment_create_result=PayloadSlot(FlyDeploymentCreateResultData),
    deployment_update=PayloadSlot(FlyDeploymentUpdatePayload),
    deployment_update_result=PayloadSlot(FlyDeploymentUpdateResultData),
    deployment_item_data=PayloadSlot(FlyDeploymentItemData),
    deployment_status_data=PayloadSlot(FlyDeploymentItemData),
    execution_input=PayloadSlot(FlyExecutionInput),
    execution_create_result=PayloadSlot(FlyExecutionResultData),
    verify_credentials=PayloadSlot(FlyVerifyCredentialsPayload),
)
