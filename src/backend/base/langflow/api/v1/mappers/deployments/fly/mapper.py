"""Deployment mapper for the Fly.io provider."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi import HTTPException, status
from lfx.services.adapters.deployment.schema import (
    BaseDeploymentData,
    BaseDeploymentDataUpdate,
    DeploymentCreateResult,
    DeploymentGetResult,
    DeploymentListResult,
    DeploymentUpdateResult,
    VerifyCredentials,
)
from lfx.services.adapters.deployment.schema import DeploymentCreate as AdapterDeploymentCreate
from lfx.services.adapters.deployment.schema import DeploymentUpdate as AdapterDeploymentUpdate
from lfx.services.adapters.payload import AdapterPayload, PayloadSlot, PayloadSlotPolicy
from lfx.services.adapters.schema import AdapterType

from langflow.api.v1.mappers.deployments.base import BaseDeploymentMapper, DeploymentApiPayloads
from langflow.api.v1.mappers.deployments.contracts import (
    CreateSnapshotBinding,
    CreateSnapshotBindings,
    FlowVersionPatch,
    ProviderSnapshotBinding,
    UpdateSnapshotBinding,
    UpdateSnapshotBindings,
)
from langflow.api.v1.mappers.deployments.fly.payloads import (
    FlyApiDeploymentCreatePayload,
    FlyApiDeploymentListItemProviderData,
    FlyApiDeploymentUpdatePayload,
    FlyApiProviderAccountCreate,
    FlyApiProviderAccountResponse,
    FlyApiProviderAccountUpdate,
)
from langflow.api.v1.mappers.deployments.helpers import (
    build_flow_artifacts_from_flow_versions,
    build_project_scoped_flow_artifacts_from_flow_versions,
)
from langflow.api.v1.mappers.deployments.registry import register_mapper
from langflow.api.v1.schemas.deployments import DeploymentListItem
from langflow.services.adapters.deployment.fly.constants import FLY_DEPLOYMENT_ADAPTER_KEY
from langflow.services.adapters.deployment.fly.payloads import PAYLOAD_SCHEMAS as FLY_ADAPTER_PAYLOAD_SCHEMAS
from langflow.services.adapters.deployment.fly.payloads import (
    FlyDeploymentCreatePayload,
    FlyDeploymentItemData,
    FlyDeploymentUpdatePayload,
    FlyExecutionInput,
    FlyFlowPayload,
)
from langflow.services.adapters.deployment.fly.service import build_endpoint_names
from langflow.services.database.models.deployment.crud import get_deployment
from langflow.services.database.models.deployment.model import Deployment
from langflow.services.database.models.deployment_provider_account.model import DeploymentProviderAccount
from langflow.services.database.models.deployment_provider_account.utils import check_provider_url_allowed
from langflow.services.database.models.flow_version_deployment_attachment.crud import (
    list_deployment_attachments_with_versions,
)

if TYPE_CHECKING:
    from uuid import UUID

    from lfx.services.adapters.deployment.schema import BaseFlowArtifact
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlmodel.ext.asyncio.session import AsyncSession as SQLModelAsyncSession

    from langflow.api.v1.schemas.deployments import (
        DeploymentCreateRequest,
        DeploymentProviderAccountCreateRequest,
        DeploymentProviderAccountUpdateRequest,
        DeploymentUpdateRequest,
    )
    from langflow.services.database.models.flow.model import Flow
    from langflow.services.database.models.flow_version.model import FlowVersion


@register_mapper(AdapterType.DEPLOYMENT, FLY_DEPLOYMENT_ADAPTER_KEY)
class FlyDeploymentMapper(BaseDeploymentMapper):
    """Deployment mapper for the Fly.io provider."""

    PROVIDER_LABEL = "Fly.io"

    api_payloads = DeploymentApiPayloads(
        deployment_create=PayloadSlot(
            adapter_model=FlyApiDeploymentCreatePayload,
            policy=PayloadSlotPolicy.VALIDATE_ONLY,
        ),
        deployment_update=PayloadSlot(
            adapter_model=FlyApiDeploymentUpdatePayload,
            policy=PayloadSlotPolicy.VALIDATE_ONLY,
        ),
        execution_input=PayloadSlot(adapter_model=FlyExecutionInput),
        provider_account_create=PayloadSlot(adapter_model=FlyApiProviderAccountCreate),
        provider_account_update=PayloadSlot(adapter_model=FlyApiProviderAccountUpdate),
        provider_account_response=PayloadSlot(
            adapter_model=FlyApiProviderAccountResponse,
            policy=PayloadSlotPolicy.VALIDATE_ONLY,
        ),
    )

    # -- provider accounts -------------------------------------------------

    def _parse_account_create(self, provider_data: dict[str, Any]) -> FlyApiProviderAccountCreate:
        parsed: FlyApiProviderAccountCreate = self.parse_api_request_slot(
            slot=self.api_payloads.provider_account_create,
            slot_name="provider_account_create",
            raw=provider_data,
        )
        check_provider_url_allowed(parsed.url, FLY_DEPLOYMENT_ADAPTER_KEY)
        return parsed

    def validate_create_provider_url(self, *, provider_data: dict[str, Any]) -> str:
        return self._parse_account_create(provider_data).url

    def resolve_credentials(self, *, provider_data: dict[str, Any]) -> dict[str, Any]:
        parsed: FlyApiProviderAccountUpdate = self.parse_api_request_slot(
            slot=self.api_payloads.provider_account_update,
            slot_name="provider_account_update",
            raw=provider_data,
        )
        return parsed.model_dump()

    def resolve_provider_account_create(
        self,
        *,
        payload: DeploymentProviderAccountCreateRequest,
        user_id: UUID,
    ) -> DeploymentProviderAccount:
        """Assemble the provider-account row. The CRUD layer encrypts ``api_key``."""
        parsed = self._parse_account_create(payload.provider_data)
        return DeploymentProviderAccount(
            user_id=user_id,
            name=payload.name,
            # The Fly organization is the tenant: one account per token and organization.
            provider_tenant_id=parsed.org_slug,
            provider_key=payload.provider_key,
            provider_url=parsed.url,
            api_key=parsed.api_key,
        )

    def resolve_provider_account_provider_data(
        self,
        provider_account: DeploymentProviderAccount,
    ) -> dict[str, Any] | None:
        return FlyApiProviderAccountResponse(
            url=provider_account.provider_url,
            org_slug=provider_account.provider_tenant_id,
        ).model_dump(mode="json", exclude_none=True)

    def resolve_verify_credentials_for_create(
        self,
        *,
        payload: DeploymentProviderAccountCreateRequest,
    ) -> VerifyCredentials:
        parsed = self._parse_account_create(payload.provider_data)
        return VerifyCredentials(
            base_url=parsed.url,
            provider_data={"api_key": parsed.api_key, "org_slug": parsed.org_slug},
        )

    def resolve_verify_credentials_for_update(
        self,
        *,
        payload: DeploymentProviderAccountUpdateRequest,
        existing_account: DeploymentProviderAccount,
    ) -> VerifyCredentials | None:
        if "provider_data" not in payload.model_fields_set:
            return None
        parsed: FlyApiProviderAccountUpdate = self.parse_api_request_slot(
            slot=self.api_payloads.provider_account_update,
            slot_name="provider_account_update",
            raw=payload.provider_data,
        )
        return VerifyCredentials(
            base_url=existing_account.provider_url,
            provider_data={"api_key": parsed.api_key, "org_slug": existing_account.provider_tenant_id},
        )

    # -- create ------------------------------------------------------------

    def _parse_create(self, payload: DeploymentCreateRequest) -> FlyApiDeploymentCreatePayload:
        parsed: FlyApiDeploymentCreatePayload = self.parse_api_request_slot(
            slot=self.api_payloads.deployment_create,
            slot_name="deployment_create",
            raw=payload.provider_data,
        )
        return parsed

    def util_create_flow_version_ids(self, payload: DeploymentCreateRequest) -> list[UUID]:
        return list(self._parse_create(payload).flow_version_ids)

    def util_existing_deployment_resource_key_for_create(self, payload: DeploymentCreateRequest) -> str | None:
        """Every create makes a new Fly app. Tracking an existing app is not supported."""
        _ = payload
        return None

    # -- update ------------------------------------------------------------

    def _parse_update(self, payload: DeploymentUpdateRequest) -> FlyApiDeploymentUpdatePayload:
        parsed: FlyApiDeploymentUpdatePayload = self.parse_api_request_slot(
            slot=self.api_payloads.deployment_update,
            slot_name="deployment_update",
            raw=payload.provider_data or {},
        )
        return parsed

    def util_flow_version_patch(self, payload: DeploymentUpdateRequest) -> FlowVersionPatch:
        parsed = self._parse_update(payload)
        return FlowVersionPatch(
            add_flow_version_ids=parsed.add_flow_version_ids,
            remove_flow_version_ids=parsed.remove_flow_version_ids,
        )

    async def resolve_deployment_update(
        self,
        *,
        user_id: UUID,
        deployment_db_id: UUID,
        db: AsyncSession,
        payload: DeploymentUpdateRequest,
    ) -> AdapterDeploymentUpdate:
        """Turn flow version ids into the flows to load into, and remove from, the existing Fly app."""
        api_payload = self._parse_update(payload)
        added = await build_flow_artifacts_from_flow_versions(
            db=db,
            user_id=user_id,
            deployment_db_id=deployment_db_id,
            flow_version_ids=api_payload.add_flow_version_ids,
        )
        removed = await build_flow_artifacts_from_flow_versions(
            db=db,
            user_id=user_id,
            deployment_db_id=deployment_db_id,
            flow_version_ids=api_payload.remove_flow_version_ids,
        )
        attached = (
            await self._attached_flow_versions(db=db, user_id=user_id, deployment_db_id=deployment_db_id)
            if api_payload.add_flow_version_ids or api_payload.remove_flow_version_ids
            else {}
        )
        not_attached = [version_id for version_id in api_payload.remove_flow_version_ids if version_id not in attached]
        if not_attached:
            # Removing works by flow on the deployed server, so the version named must be the one served.
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Flow version '{not_attached[0]}' is not attached to this deployment.",
            )
        removed_ids = set(api_payload.remove_flow_version_ids)
        for _, _, _, artifact in added:
            left_behind = [
                version_id
                for version_id, flow_id in attached.items()
                if flow_id == artifact.id and version_id not in removed_ids
            ]
            if left_behind:
                # Loading a version replaces the one served, so its attachment has to go with it.
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=(
                        f"Flow '{artifact.name}' is already served from version '{left_behind[0]}'. "
                        "List that version in remove_flow_version_ids to replace it."
                    ),
                )
        added_flow_ids = [artifact.id for _, _, _, artifact in added]
        if len(set(added_flow_ids)) != len(added_flow_ids):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Select one version per flow. A Fly.io deployment serves a single version of each flow.",
            )
        endpoint_names = build_endpoint_names([artifact.name for _, _, _, artifact in added])
        provider_payload = FlyDeploymentUpdatePayload(
            display_name=api_payload.display_name,
            upsert_flows=[
                FlyFlowPayload(
                    source_ref=str(flow_version_id),
                    flow_id=artifact.id,
                    name=artifact.name,
                    description=artifact.description,
                    endpoint_name=endpoint_name,
                    data=artifact.data,
                )
                for (flow_version_id, _, _, artifact), endpoint_name in zip(added, endpoint_names, strict=True)
            ],
            remove_flow_ids=[str(artifact.id) for _, _, _, artifact in removed],
        )
        spec = (
            BaseDeploymentDataUpdate(description=payload.description)
            if "description" in payload.model_fields_set
            else None
        )
        return AdapterDeploymentUpdate(spec=spec, provider_data=provider_payload.model_dump(mode="json"))

    @staticmethod
    async def _attached_flow_versions(*, db: AsyncSession, user_id: UUID, deployment_db_id: UUID) -> dict[UUID, UUID]:
        """Map each flow version attached to the deployment to its flow."""
        rows = await list_deployment_attachments_with_versions(
            # The mapper interface is typed with SQLAlchemy's session; Langflow passes SQLModel's subclass.
            cast("SQLModelAsyncSession", db),
            user_id=user_id,
            deployment_id=deployment_db_id,
            offset=0,
            limit=1000,
        )
        return {version.id: version.flow_id for _, version, _ in rows}

    async def resolve_rollback_update(
        self,
        *,
        user_id: UUID,
        deployment_db_id: UUID,
        deployment_resource_key: str,
        db: AsyncSession,
    ) -> AdapterDeploymentUpdate | None:
        """Rebuild the deployment from what Langflow still records, after its own commit failed.

        The Fly app is told to serve exactly the attached flow versions, under the
        snapshot ids Langflow holds, with the stored name and description.
        """
        _ = deployment_resource_key
        session = cast("SQLModelAsyncSession", db)
        deployment = await get_deployment(session, user_id=user_id, deployment_id=deployment_db_id)
        if deployment is None:
            return None
        rows = await list_deployment_attachments_with_versions(
            session, user_id=user_id, deployment_id=deployment_db_id, offset=0, limit=1000
        )
        snapshot_ids = {version.id: attachment.provider_snapshot_id for attachment, version, _ in rows}
        if not snapshot_ids:
            return None
        artifacts = await build_flow_artifacts_from_flow_versions(
            db=db,
            user_id=user_id,
            deployment_db_id=deployment_db_id,
            flow_version_ids=list(snapshot_ids),
        )
        endpoint_names = build_endpoint_names([artifact.name for _, _, _, artifact in artifacts])
        provider_payload = FlyDeploymentUpdatePayload(
            display_name=deployment.display_name,
            replace_flows=True,
            upsert_flows=[
                FlyFlowPayload(
                    source_ref=str(flow_version_id),
                    flow_id=artifact.id,
                    name=artifact.name,
                    description=artifact.description,
                    endpoint_name=endpoint_name,
                    data=artifact.data,
                    snapshot_id=snapshot_ids.get(flow_version_id) or None,
                )
                for (flow_version_id, _, _, artifact), endpoint_name in zip(artifacts, endpoint_names, strict=True)
            ],
        )
        return AdapterDeploymentUpdate(
            spec=BaseDeploymentDataUpdate(description=deployment.description or None),
            provider_data=provider_payload.model_dump(mode="json"),
        )

    def resolve_snapshot_update_artifact(
        self,
        *,
        flow_version: FlowVersion,
        flow_row: Flow | None,
        deployment: Deployment,
    ) -> BaseFlowArtifact:
        artifact = super().resolve_snapshot_update_artifact(
            flow_version=flow_version, flow_row=flow_row, deployment=deployment
        )
        # Tell the adapter which version this is, so the deployment records what it now serves.
        return artifact.model_copy(update={"provider_data": {"source_ref": str(flow_version.id)}})

    def _parse_update_result(self, result: DeploymentUpdateResult, *, operation: str) -> Any:
        return self.parse_adapter_slot(
            slot=FLY_ADAPTER_PAYLOAD_SCHEMAS.deployment_update_result,
            slot_name="deployment_update_result",
            raw=result.provider_result,
            operation=operation,
        )

    def util_update_snapshot_bindings(self, *, result: DeploymentUpdateResult) -> UpdateSnapshotBindings:
        updated = self._parse_update_result(result, operation="updating the deployment")
        return UpdateSnapshotBindings(
            snapshot_bindings=[
                UpdateSnapshotBinding(source_ref=flow.source_ref, snapshot_id=flow.snapshot_id)
                # Only the versions this update loaded. Langflow rejects bindings it did not ask for.
                for flow in updated.loaded_flows
                if flow.source_ref
            ]
        )

    def resolve_kwargs_for_metadata_update(self, result: DeploymentUpdateResult) -> dict[str, Any]:
        updated = self._parse_update_result(result, operation="syncing deployment metadata after update")
        return {"display_name": updated.display_name, "description": updated.description}

    async def resolve_deployment_create(
        self,
        *,
        user_id: UUID,
        project_id: UUID,
        db: AsyncSession,
        payload: DeploymentCreateRequest,
    ) -> AdapterDeploymentCreate:
        api_payload = self._parse_create(payload)
        flow_artifacts = await build_project_scoped_flow_artifacts_from_flow_versions(
            db=db,
            user_id=user_id,
            project_id=project_id,
            reference_ids=api_payload.flow_version_ids,
        )
        flow_ids = [artifact.id for _, artifact in flow_artifacts]
        if len(set(flow_ids)) != len(flow_ids):
            # The deployed server keeps each flow under its own id, so it can
            # hold one version of a flow at a time.
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Select one version per flow. A Fly.io deployment serves a single version of each flow.",
            )
        endpoint_names = build_endpoint_names([artifact.name for _, artifact in flow_artifacts])
        provider_payload = FlyDeploymentCreatePayload(
            display_name=api_payload.display_name,
            region=api_payload.region,
            flows=[
                FlyFlowPayload(
                    source_ref=str(flow_version_id),
                    flow_id=artifact.id,
                    name=artifact.name,
                    description=artifact.description,
                    endpoint_name=endpoint_name,
                    data=artifact.data,
                )
                for (flow_version_id, artifact), endpoint_name in zip(flow_artifacts, endpoint_names, strict=True)
            ],
        )
        return AdapterDeploymentCreate(
            spec=BaseDeploymentData(description=payload.description, type=payload.type),
            provider_data=provider_payload.model_dump(mode="json"),
        )

    def resolve_deployment_model_for_create(
        self,
        *,
        result: DeploymentCreateResult,
        user_id: UUID,
        project_id: UUID,
        deployment_provider_account_id: UUID,
    ) -> Deployment:
        created = self.parse_adapter_slot(
            slot=FLY_ADAPTER_PAYLOAD_SCHEMAS.deployment_create_result,
            slot_name="deployment_create_result",
            raw=result.provider_result,
            operation="creating the deployment row in Langflow",
        )
        return Deployment(
            user_id=user_id,
            project_id=project_id,
            deployment_provider_account_id=deployment_provider_account_id,
            resource_key=str(result.id),
            display_name=created.display_name,
            deployment_type=result.type,
            description=result.description,
        )

    def util_create_snapshot_bindings(self, *, result: DeploymentCreateResult) -> CreateSnapshotBindings:
        created = self.parse_adapter_slot(
            slot=FLY_ADAPTER_PAYLOAD_SCHEMAS.deployment_create_result,
            slot_name="deployment_create_result",
            raw=result.provider_result,
            operation="creating the deployment",
        )
        return CreateSnapshotBindings(
            snapshot_bindings=[
                CreateSnapshotBinding(source_ref=flow.source_ref, snapshot_id=flow.snapshot_id)
                for flow in created.flows
                if flow.source_ref
            ]
        )

    # -- provider views ----------------------------------------------------

    def _parse_item(self, raw: AdapterPayload | None, *, operation: str) -> FlyDeploymentItemData:
        return self.parse_adapter_slot(
            slot=FLY_ADAPTER_PAYLOAD_SCHEMAS.deployment_item_data,
            slot_name="deployment_item_data",
            raw=raw,
            operation=operation,
        )

    @staticmethod
    def _item_provider_data(item: FlyDeploymentItemData) -> dict[str, Any]:
        return FlyApiDeploymentListItemProviderData(
            name=item.app_name,
            display_name=item.display_name,
            url=item.url,
            region=item.region,
            state=item.state,
            healthy=item.healthy,
            flows=[flow.model_dump(mode="json") for flow in item.flows],
        ).model_dump(mode="json")

    def extract_snapshot_bindings(self, provider_view: DeploymentListResult) -> list[ProviderSnapshotBinding]:
        bindings: list[ProviderSnapshotBinding] = []
        for deployment in provider_view.deployments:
            item = self._parse_item(deployment.provider_data, operation="reading deployment list item metadata")
            bindings.extend(
                ProviderSnapshotBinding(resource_key=str(deployment.id), snapshot_id=snapshot_id)
                for snapshot_id in item.snapshot_ids
            )
        return bindings

    def format_conflict_detail(
        self,
        raw_message: str,
        *,
        resource: str | None = None,
        resource_name: str | None = None,
    ) -> str:
        if resource == "deployment":
            # The adapter's own wording: another worker is changing this deployment right now.
            return raw_message
        return super().format_conflict_detail(raw_message, resource=resource, resource_name=resource_name)

    def extract_unverifiable_resource_keys(self, provider_view: DeploymentListResult) -> set[str]:
        return {
            str(deployment.id)
            for deployment in provider_view.deployments
            if not self._parse_item(
                deployment.provider_data, operation="reading deployment list item metadata"
            ).flows_readable
        }

    def extract_list_item_provider_data(self, provider_view: DeploymentListResult) -> dict[str, dict[str, Any]]:
        return {
            str(deployment.id): self._item_provider_data(
                self._parse_item(deployment.provider_data, operation="reading deployment list item metadata")
            )
            for deployment in provider_view.deployments
        }

    def extract_metadata_for_list(self, provider_view: DeploymentListResult) -> dict[str, dict[str, Any]]:
        metadata: dict[str, dict[str, Any]] = {}
        for deployment in provider_view.deployments:
            item = self._parse_item(deployment.provider_data, operation="reading deployment list item metadata")
            metadata[str(deployment.id)] = self._item_metadata(item)
        return metadata

    @staticmethod
    def _item_metadata(item: FlyDeploymentItemData) -> dict[str, Any]:
        """Return what to sync into the Langflow row, or nothing when Fly could not report it.

        An app whose Machine or name record is missing reads back under its app name with no
        description. Syncing that would replace the stored name and clear the description.
        """
        if not item.metadata_readable:
            return {}
        return {"display_name": item.display_name, "description": item.description}

    def snapshot_bindings_unverifiable_for_get(self, get_result: DeploymentGetResult) -> bool:
        item = self._parse_item(get_result.provider_data, operation="reading deployment metadata")
        return not item.flows_readable

    def extract_snapshot_bindings_for_get(
        self,
        get_result: DeploymentGetResult,
        *,
        resource_key: str,
    ) -> list[ProviderSnapshotBinding]:
        item = self._parse_item(get_result.provider_data, operation="reading deployment metadata")
        return [
            ProviderSnapshotBinding(resource_key=resource_key, snapshot_id=snapshot_id)
            for snapshot_id in item.snapshot_ids
        ]

    def extract_metadata_for_get(self, get_result: DeploymentGetResult) -> dict[str, Any]:
        item = self._parse_item(get_result.provider_data, operation="reading deployment metadata")
        return self._item_metadata(item)

    def shape_deployment_get_data(
        self,
        provider_data: AdapterPayload | None,
        *,
        name: str | None = None,
    ) -> dict[str, Any] | None:
        _ = name
        return self._item_provider_data(self._parse_item(provider_data, operation="reading deployment metadata"))

    def shape_deployment_list_items(
        self,
        *,
        rows_with_counts: list[tuple[Any, int, list[tuple[UUID, str | None]]]],
        has_flow_filter: bool = False,
        provider_key: str,
        provider_data_by_resource_key: dict[str, dict[str, Any]] | None = None,
    ) -> list[DeploymentListItem]:
        provider_data_by_resource_key = provider_data_by_resource_key or {}
        return [
            DeploymentListItem(
                id=row.id,
                provider_id=row.deployment_provider_account_id,
                provider_key=provider_key,
                resource_key=row.resource_key,
                type=row.deployment_type,
                description=row.description,
                attached_count=attached_count,
                created_at=row.created_at,
                updated_at=row.updated_at,
                flow_version_ids=[fv_id for fv_id, _ in matched_attachments] if has_flow_filter else None,
                provider_data=provider_data_by_resource_key.get(row.resource_key)
                or {"name": row.resource_key, "display_name": row.display_name},
            )
            for row, attached_count, matched_attachments in rows_with_counts
        ]
