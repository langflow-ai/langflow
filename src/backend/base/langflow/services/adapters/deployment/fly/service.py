"""Fly.io deployment adapter.

A deployment is one Fly app. The app runs one Machine with the stock Langflow
image in backend-only mode, a volume for its database, and the selected flows
of one project loaded into it. Callers reach the flows over HTTPS with an API
key that is stored as a secret of the Fly app.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
import secrets
import weakref
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from lfx.services.adapters.deployment.base import BaseDeploymentService
from lfx.services.adapters.deployment.exceptions import (
    AuthenticationError,
    AuthorizationError,
    DeploymentError,
    DeploymentNotFoundError,
    DeploymentServiceError,
    DeploymentSupportError,
    DeploymentTimeoutError,
    InvalidContentError,
    InvalidDeploymentOperationError,
    OperationNotSupportedError,
    ResourceNotFoundError,
    ServiceUnavailableError,
)
from lfx.services.adapters.deployment.schema import (
    ConfigListParams,
    ConfigListResult,
    DeploymentCreate,
    DeploymentCreateResult,
    DeploymentDeleteResult,
    DeploymentDuplicateResult,
    DeploymentGetResult,
    DeploymentListLlmsResult,
    DeploymentListParams,
    DeploymentListResult,
    DeploymentListTypesResult,
    DeploymentStatusResult,
    DeploymentType,
    DeploymentUpdate,
    DeploymentUpdateResult,
    ExecutionCreate,
    ExecutionCreateResult,
    ExecutionStatusResult,
    IdLike,
    ItemResult,
    RedeployResult,
    SnapshotListParams,
    SnapshotListResult,
    SnapshotUpdateResult,
    VerifyCredentials,
    VerifyCredentialsResult,
)
from lfx.services.adapters.payload import AdapterPayloadMissingError, AdapterPayloadValidationError

from langflow.services.adapters.deployment.fly.client import (
    DeployedLangflowClient,
    FlyMachinesClient,
    resolve_fly_client,
)
from langflow.services.adapters.deployment.fly.constants import (
    APP_CREATE_RETRIES,
    APP_CREATE_RETRY_SECONDS,
    FLY_APP_NAME_MAX_LENGTH,
    FLY_APP_NAME_PREFIX,
    FLY_AUTOSTOP,
    FLY_DEFAULT_REGION,
    FLY_GUEST,
    FLY_LANGFLOW_DATA_PATH,
    FLY_LANGFLOW_IMAGE_FALLBACK,
    FLY_LANGFLOW_IMAGE_OVERRIDE,
    FLY_LANGFLOW_IMAGE_REPOSITORY,
    FLY_LANGFLOW_INTERNAL_PORT,
    FLY_VOLUME_NAME,
    FLY_VOLUME_SIZE_GB,
    HEALTH_CHECK_PATH,
    METADATA_DESCRIPTION,
    METADATA_DISPLAY_NAME,
    METADATA_FLOWS,
    METADATA_MANAGED_BY,
    METADATA_MANAGED_BY_VALUE,
    SECRET_API_KEY,
    SECRET_SUPERUSER_PASSWORD,
    SUPPORTED_ADAPTER_DEPLOYMENT_TYPES,
)
from langflow.services.adapters.deployment.fly.payloads import (
    PAYLOAD_SCHEMAS,
    FlyDeploymentCreatePayload,
    FlyDeploymentCreateResultData,
    FlyDeploymentItemData,
    FlyDeploymentUpdatePayload,
    FlyDeploymentUpdateResultData,
    FlyExecutionInput,
    FlyExecutionResultData,
    FlyFlowBinding,
    FlyFlowPayload,
    FlyVerifyCredentialsPayload,
)

if TYPE_CHECKING:
    import builtins

    from lfx.services.adapters.deployment.schema import BaseFlowArtifact
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(value: str, *, max_length: int, fallback: str) -> str:
    """Lowercase ``value`` and keep only letters, digits and single dashes."""
    slug = _SLUG_RE.sub("-", value.strip().lower()).strip("-")[:max_length].strip("-")
    return slug or fallback


def build_app_name(display_name: str) -> str:
    """Return a globally unique Fly app name derived from the deployment name."""
    suffix = secrets.token_hex(3)
    room = FLY_APP_NAME_MAX_LENGTH - len(FLY_APP_NAME_PREFIX) - len(suffix) - 1
    return f"{FLY_APP_NAME_PREFIX}{slugify(display_name, max_length=room, fallback='deployment')}-{suffix}"


# One change at a time per deployment within this process. It saves waiting on Fly for the
# common case. The Machine lease taken inside it is what holds across workers and hosts.
_APP_LOCKS: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


def _app_lock(app_name: str) -> asyncio.Lock:
    lock = _APP_LOCKS.get(app_name)
    if lock is None:
        lock = asyncio.Lock()
        _APP_LOCKS[app_name] = lock
    return lock


# The endpoint each flow had before the updates of this request, per app. When Langflow's own commit
# fails, the rollback runs in the same request, and a flow the failed update took out has to come back
# under the endpoint its callers already use. The record on Fly no longer names it by then.
_ENDPOINTS_BEFORE_UPDATE: contextvars.ContextVar[dict[str, dict[str, str]] | None] = contextvars.ContextVar(
    "fly_endpoints_before_update", default=None
)


def _remember_endpoints(app_name: str, flows: dict[str, FlyFlowBinding]) -> None:
    by_app = dict(_ENDPOINTS_BEFORE_UPDATE.get() or {})
    # The first update of the request saw the state to go back to. A rollback must not replace it.
    by_app.setdefault(app_name, {flow_id: flow.endpoint_name for flow_id, flow in flows.items()})
    _ENDPOINTS_BEFORE_UPDATE.set(by_app)


def _remembered_endpoint(app_name: str, flow_id: str) -> str | None:
    return ((_ENDPOINTS_BEFORE_UPDATE.get() or {}).get(app_name) or {}).get(flow_id)


async def _release_db_transaction(db: AsyncSession | None) -> None:
    """End the request's read transaction before a long wait on Fly.

    A deploy blocks for minutes. Left open, the transaction of the reads before it pins a pooled
    connection for that whole time, and on PostgreSQL a nonzero ``idle_in_transaction_session_timeout``
    kills it mid-deploy. Committing returns the connection; later work on the session starts a new
    transaction. Same reasoning as ``langflow.api.utils.release_db_transaction``.
    """
    # A caller with no session has nothing to release.
    if db is not None:
        await db.commit()


_UNREADABLE_FLOWS_MESSAGE = (
    "Fly.io holds no readable record of the flows this deployment serves, so they cannot be changed safely."
)


def _looks_like_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def build_endpoint_names(names: list[str]) -> list[str]:
    """Return one URL-safe, unique endpoint name per flow name, in order."""
    taken: set[str] = set()
    endpoint_names: list[str] = []
    for name in names:
        base = slugify(name, max_length=48, fallback="flow")
        if _looks_like_uuid(base):
            # Langflow's run route reads a UUID as a flow id and never looks it up as an endpoint name.
            base = f"flow-{base}"
        candidate = base
        counter = 2
        while candidate in taken:
            candidate = f"{base}-{counter}"
            counter += 1
        taken.add(candidate)
        endpoint_names.append(candidate)
    return endpoint_names


def app_url(app_name: str) -> str:
    return f"https://{app_name}.fly.dev"


def snapshot_id_for(app_name: str, flow_id: str, source_ref: str | None = None) -> str:
    """Identify one loaded flow version.

    Flow ids repeat across deployments of one account, so the id is scoped to
    the app. It also names the flow version, because Langflow links a snapshot
    to exactly one version and an update can swap the version of a flow.
    """
    if source_ref:
        return f"{app_name}:{flow_id}:{source_ref}"
    return f"{app_name}:{flow_id}"


def build_flow_binding(
    app_name: str,
    *,
    flow_id: str,
    name: str,
    endpoint_name: str,
    source_ref: str | None,
    snapshot_id: str | None = None,
):
    return FlyFlowBinding(
        source_ref=source_ref,
        snapshot_id=snapshot_id or snapshot_id_for(app_name, flow_id, source_ref),
        flow_id=flow_id,
        name=name,
        endpoint_name=endpoint_name,
        run_url=f"{app_url(app_name)}/api/v1/run/{endpoint_name}",
    )


def encode_flows_metadata(flows: list[FlyFlowBinding]) -> str:
    return json.dumps(
        [
            {
                "v": flow.source_ref,
                "f": flow.flow_id,
                "n": flow.name,
                "e": flow.endpoint_name,
                # Only kept when the id cannot be rebuilt from the fields above.
                **(
                    {"s": flow.snapshot_id}
                    if flow.snapshot_id
                    != snapshot_id_for(flow.snapshot_id.split(":", 1)[0], flow.flow_id, flow.source_ref)
                    else {}
                ),
            }
            for flow in flows
        ],
        separators=(",", ":"),
    )


def decode_flows_metadata(app_name: str, raw: str | None) -> list[FlyFlowBinding] | None:
    """Read the record of loaded flows, or ``None`` when it cannot be trusted.

    A deployment always serves at least one flow, so a missing, damaged or empty
    record means "unknown". Callers must not treat it as "no flows".
    """
    if not raw:
        return None
    try:
        entries = json.loads(raw)
    except ValueError:
        entries = None
    if not isinstance(entries, list) or not entries:
        logger.warning("Fly deployment %s has unreadable flow metadata", app_name)
        return None
    flows: list[FlyFlowBinding] = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("f") or not entry.get("e"):
            logger.warning("Fly deployment %s has a damaged entry in its flow metadata", app_name)
            return None
        flows.append(
            build_flow_binding(
                app_name,
                flow_id=str(entry["f"]),
                name=str(entry.get("n") or entry["e"]),
                endpoint_name=str(entry["e"]),
                source_ref=str(entry["v"]) if entry.get("v") else None,
                snapshot_id=str(entry["s"]) if entry.get("s") else None,
            )
        )
    return flows


_RELEASE_VERSION = re.compile(r"\d+\.\d+\.\d+")


def langflow_image() -> str:
    """Return the image to deploy: the release this Langflow runs, so flows meet the server they were built for."""
    if FLY_LANGFLOW_IMAGE_OVERRIDE:
        return FLY_LANGFLOW_IMAGE_OVERRIDE
    try:
        from langflow.utils.version import get_version_info

        version = str(get_version_info().get("version") or "")
    except Exception:  # noqa: BLE001 - the version is a nicety, never a reason to fail a deploy
        version = ""
    # Development and nightly builds have no image of their own.
    if _RELEASE_VERSION.fullmatch(version):
        return f"{FLY_LANGFLOW_IMAGE_REPOSITORY}:{version}"
    return FLY_LANGFLOW_IMAGE_FALLBACK


def build_machine_request(
    *,
    image: str,
    region: str,
    volume_id: str,
    secrets_version: int | None,
    display_name: str,
    description: str,
) -> dict[str, Any]:
    """Return the Create Machine request for a backend-only Langflow server."""
    metadata = {
        METADATA_MANAGED_BY: METADATA_MANAGED_BY_VALUE,
        METADATA_DISPLAY_NAME: display_name,
    }
    if description.strip():
        metadata[METADATA_DESCRIPTION] = description.strip()
    request: dict[str, Any] = {
        "region": region,
        "config": {
            "image": image,
            "guest": dict(FLY_GUEST),
            "env": {
                "LANGFLOW_BACKEND_ONLY": "true",
                # Never rely on the image default: with auto-login on, anyone could act as the superuser.
                "LANGFLOW_AUTO_LOGIN": "false",
                "LANGFLOW_HOST": "0.0.0.0",  # noqa: S104 - the Machine is only reachable through Fly Proxy
                "LANGFLOW_PORT": str(FLY_LANGFLOW_INTERNAL_PORT),
                "LANGFLOW_SUPERUSER": "langflow",
                "LANGFLOW_DATABASE_URL": f"sqlite:///{FLY_LANGFLOW_DATA_PATH}/.cache/langflow/langflow.db",
                # The server accepts the key held in the LANGFLOW_API_KEY secret.
                "LANGFLOW_API_KEY_SOURCE": "env",
            },
            "mounts": [{"volume": volume_id, "path": FLY_LANGFLOW_DATA_PATH}],
            # Fly Proxy starts and suspends the Machine. "always" would also restart it after a clean exit.
            "restart": {"policy": "on-failure"},
            "metadata": metadata,
            "services": [
                {
                    "protocol": "tcp",
                    "internal_port": FLY_LANGFLOW_INTERNAL_PORT,
                    "autostop": FLY_AUTOSTOP,
                    "autostart": True,
                    "ports": [
                        {"port": 80, "handlers": ["http"], "force_https": True},
                        {"port": 443, "handlers": ["tls", "http"]},
                    ],
                    "checks": [
                        {
                            "type": "http",
                            "method": "GET",
                            "path": HEALTH_CHECK_PATH,
                            "interval": "15s",
                            "timeout": "10s",
                            "grace_period": "1m",
                        }
                    ],
                }
            ],
        },
    }
    if secrets_version is not None:
        request["min_secrets_version"] = secrets_version
    return request


def _tagged_machine(machines: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the Machine this adapter created. Reads and writes both go through it."""
    for machine in machines:
        metadata = (machine.get("config") or {}).get("metadata") or {}
        if machine.get("id") and metadata.get(METADATA_MANAGED_BY) == METADATA_MANAGED_BY_VALUE:
            return machine
    return None


def item_from_machines(app_name: str, machines: list[dict[str, Any]]) -> FlyDeploymentItemData:
    """Build the provider view of a deployment from its Machines."""
    machine = _tagged_machine(machines)
    if machine is None:
        return FlyDeploymentItemData(
            display_name=app_name,
            app_name=app_name,
            url=app_url(app_name),
            state="no-machine",
            healthy=False,
            flows_readable=False,
            metadata_readable=False,
        )
    metadata = (machine.get("config") or {}).get("metadata") or {}
    checks = machine.get("checks") or []
    healthy = None
    if checks:
        healthy = all(str(check.get("status")) == "passing" for check in checks)
    flows = decode_flows_metadata(app_name, metadata.get(METADATA_FLOWS))
    return FlyDeploymentItemData(
        display_name=str(metadata.get(METADATA_DISPLAY_NAME) or app_name),
        description=metadata.get(METADATA_DESCRIPTION) or None,
        app_name=app_name,
        url=app_url(app_name),
        region=machine.get("region"),
        state=machine.get("state"),
        healthy=healthy,
        flows=flows or [],
        flows_readable=flows is not None,
        # Without the name key the name above is only a stand-in, and the description is unknown too.
        metadata_readable=bool(metadata.get(METADATA_DISPLAY_NAME)),
    )


def _free_endpoint_name(wanted: str, taken: set[str]) -> str:
    """Return ``wanted``, or a numbered variant of it that no other flow uses."""
    candidate = wanted
    counter = 2
    while candidate in taken:
        candidate = f"{wanted}-{counter}"
        counter += 1
    return candidate


def _managed_machine(app_name: str, machines: list[dict[str, Any]]) -> dict[str, Any]:
    machine = _tagged_machine(machines)
    if machine is not None:
        return machine
    msg = f"The Fly app '{app_name}' has no Machine created by Langflow."
    raise InvalidDeploymentOperationError(msg)


def _message_text(run_result: dict[str, Any]) -> str | None:
    """Pull the chat reply out of Langflow's run response, when there is one."""
    try:
        return str(run_result["outputs"][0]["outputs"][0]["results"]["message"]["text"])
    except (KeyError, IndexError, TypeError):
        return None


class FlyDeploymentService(BaseDeploymentService):
    """Deployment adapter for Fly.io."""

    name = "deployment_service"
    payload_schemas = PAYLOAD_SCHEMAS

    def __init__(self) -> None:
        super().__init__()
        self.set_ready()

    async def _get_client(self, *, user_id: IdLike, db: AsyncSession) -> FlyMachinesClient:
        """Resolve the Machines API client. A seam so tests can inject a fake."""
        return await resolve_fly_client(user_id=user_id, db=db)

    def _server_client(self, *, app_name: str, api_key: str) -> DeployedLangflowClient:
        """Build the client for the deployed Langflow server. A seam for tests."""
        return DeployedLangflowClient(base_url=app_url(app_name), api_key=api_key)

    @staticmethod
    def _require_supported_type(deployment_type: DeploymentType | None) -> None:
        if deployment_type is not None and deployment_type not in SUPPORTED_ADAPTER_DEPLOYMENT_TYPES:
            msg = f"Deployment type '{deployment_type.value}' is not supported by the Fly.io adapter."
            raise DeploymentSupportError(msg)

    def _parse(self, slot_name: str, raw: Any) -> Any:
        slot = getattr(self.payload_schemas, slot_name)
        try:
            return slot.parse(raw)
        except AdapterPayloadMissingError as exc:
            msg = f"The Fly.io adapter needs provider_data for '{slot_name}'."
            raise InvalidContentError(msg, cause=exc) from exc
        except AdapterPayloadValidationError as exc:
            raise InvalidContentError(exc.format_first_error(), cause=exc) from exc

    async def create(
        self,
        *,
        user_id: IdLike,
        payload: DeploymentCreate,
        db: AsyncSession,
    ) -> DeploymentCreateResult:
        """Create a Fly app that serves the given flows."""
        self._require_supported_type(payload.spec.type)
        create_payload: FlyDeploymentCreatePayload = self._parse("deployment_create", payload.provider_data)
        description = payload.spec.description or ""
        app_name = build_app_name(create_payload.display_name)
        region = create_payload.region or FLY_DEFAULT_REGION
        api_key = f"sk-{secrets.token_urlsafe(32)}"
        client = await self._get_client(user_id=user_id, db=db)
        app_created = False
        try:
            await _release_db_transaction(db)
            logger.info("Creating Fly deployment app=%s region=%s", app_name, region)
            await self._create_app(client, app_name)
            app_created = True
            await client.assign_ip(app_name, "shared_v4")
            await client.assign_ip(app_name, "v6")
            secrets_version = await client.set_secrets(
                app_name,
                {SECRET_SUPERUSER_PASSWORD: secrets.token_urlsafe(24), SECRET_API_KEY: api_key},
            )
            volume = await client.create_volume(
                app_name,
                volume={
                    "name": FLY_VOLUME_NAME,
                    "region": region,
                    "size_gb": FLY_VOLUME_SIZE_GB,
                    "compute": dict(FLY_GUEST),
                },
            )
            machine = await self._create_machine(
                client,
                app_name,
                region=region,
                volume_id=str(volume["id"]),
                secrets_version=secrets_version,
                display_name=create_payload.display_name,
                description=description,
            )
            flows = await self._load_flows(app_name=app_name, api_key=api_key, flows=create_payload.flows)
            await client.update_metadata(app_name, str(machine["id"]), {METADATA_FLOWS: encode_flows_metadata(flows)})
        except asyncio.CancelledError:
            # The caller went away mid-deploy (closed tab, proxy timeout). Do not leave a running app behind.
            if app_created:
                logger.warning("Fly deployment %s was cancelled while it was being created; removing the app", app_name)
                await asyncio.shield(self._delete_app_quietly(client, app_name))
            raise
        except Exception as exc:
            if app_created:
                await self._delete_app_quietly(client, app_name)
            if isinstance(exc, DeploymentServiceError):
                raise
            logger.exception("Unexpected error while creating Fly deployment %s", app_name)
            msg = "An error occurred while creating the deployment on Fly.io. Check the server logs for details."
            raise DeploymentError(msg, error_code="deployment_error") from exc
        finally:
            await client.aclose()

        result = FlyDeploymentCreateResultData(
            display_name=create_payload.display_name,
            app_name=app_name,
            url=app_url(app_name),
            region=region,
            api_key=api_key,
            flows=flows,
        )
        return DeploymentCreateResult(
            id=app_name,
            type=payload.spec.type,
            name=app_name,
            description=description,
            provider_result=result.model_dump(mode="json"),
        )

    async def _load_flows(
        self,
        *,
        app_name: str,
        api_key: str,
        flows: builtins.list[FlyFlowPayload],
    ) -> builtins.list[FlyFlowBinding]:
        """Wait for the server to boot, then load each flow under its own id."""
        bindings: list[FlyFlowBinding] = []
        async with self._server_client(app_name=app_name, api_key=api_key) as server:
            await server.wait_until_healthy()
            for flow in flows:
                flow_id = str(flow.flow_id)
                await server.upsert_flow(
                    flow_id=flow_id,
                    flow={
                        "name": flow.name,
                        "description": flow.description,
                        "data": flow.data,
                        "endpoint_name": flow.endpoint_name,
                    },
                )
                bindings.append(
                    build_flow_binding(
                        app_name,
                        flow_id=flow_id,
                        name=flow.name,
                        endpoint_name=flow.endpoint_name,
                        source_ref=flow.source_ref,
                    )
                )
        return bindings

    @staticmethod
    async def _create_app(client: FlyMachinesClient, app_name: str) -> None:
        """Create the app, and find out for certain whether it exists when Fly does not answer.

        Every try carries the same idempotency key. Fly then answers a repeat
        with the app the first try made, instead of "name taken", so a lost
        answer is not mistaken for an app that belongs to someone else.
        """
        idempotency_key = str(uuid4())
        for attempt in range(APP_CREATE_RETRIES + 1):
            try:
                await client.create_app(app_name, idempotency_key=idempotency_key)
            except (DeploymentTimeoutError, ServiceUnavailableError):
                if attempt == APP_CREATE_RETRIES:
                    # Still no answer. Remove the app only if it is there and empty, which is all a
                    # create of ours could have left. Anything more was not made by this request.
                    await FlyDeploymentService._delete_app_if_empty(client, app_name)
                    raise
                await asyncio.sleep(APP_CREATE_RETRY_SECONDS * (attempt + 1))
            else:
                return

    @staticmethod
    async def _delete_app_if_empty(client: FlyMachinesClient, app_name: str) -> None:
        try:
            app = await client.get_app(app_name)
            if app.get("machine_count") or app.get("volume_count"):
                logger.warning("Fly app %s is not empty; leaving it in place", app_name)
                return
            await client.delete_app(app_name)
        except Exception:  # noqa: BLE001 - cleanup must not hide the original error
            logger.warning("Could not check or clean up Fly app %s after a failed create", app_name, exc_info=True)

    @staticmethod
    async def _create_machine(
        client: FlyMachinesClient,
        app_name: str,
        *,
        region: str,
        volume_id: str,
        secrets_version: int | None,
        display_name: str,
        description: str,
    ) -> dict[str, Any]:
        image = langflow_image()

        def request(with_image: str) -> dict[str, Any]:
            return build_machine_request(
                image=with_image,
                region=region,
                volume_id=volume_id,
                secrets_version=secrets_version,
                display_name=display_name,
                description=description,
            )

        try:
            return await client.create_machine(app_name, machine=request(image))
        except InvalidContentError as exc:
            # A release can be installed before its image is published. Only the automatic choice falls back.
            if FLY_LANGFLOW_IMAGE_OVERRIDE or image == FLY_LANGFLOW_IMAGE_FALLBACK or "manifest" not in str(exc):
                raise
            logger.warning("Image %s is not published; deploying %s instead", image, FLY_LANGFLOW_IMAGE_FALLBACK)
            return await client.create_machine(app_name, machine=request(FLY_LANGFLOW_IMAGE_FALLBACK))

    @staticmethod
    async def _owns_app(client: FlyMachinesClient, app_name: str) -> bool:
        """Say whether the Fly app of this name is the one this adapter created.

        A name alone is not proof: an app can be deleted outside Langflow and the
        name used again. The Machine carries the adapter's mark. An app whose
        Machine was removed or replaced by hand still has the adapter's volume,
        so the volume counts whether or not other Machines exist. Otherwise a
        delete would forget the deployment and leave its app running.
        """
        machines = await client.list_machines(app_name)
        if _tagged_machine(machines) is not None:
            return True
        volumes = await client.list_volumes(app_name)
        return any(volume.get("name") == FLY_VOLUME_NAME for volume in volumes)

    @staticmethod
    async def _delete_app_quietly(client: FlyMachinesClient, app_name: str) -> None:
        try:
            await client.delete_app(app_name)
        except Exception:  # noqa: BLE001 - cleanup must not hide the original error
            logger.warning("Could not clean up Fly app %s after a failed create", app_name, exc_info=True)

    async def list_types(
        self,
        *,
        user_id: IdLike,  # noqa: ARG002
        db: AsyncSession,  # noqa: ARG002
    ) -> DeploymentListTypesResult:
        return DeploymentListTypesResult(deployment_types=list(SUPPORTED_ADAPTER_DEPLOYMENT_TYPES))

    async def list_llms(
        self,
        *,
        user_id: IdLike,  # noqa: ARG002
        db: AsyncSession,  # noqa: ARG002
    ) -> DeploymentListLlmsResult:
        """Fly runs the flows as built, so there is no provider model to choose."""
        return DeploymentListLlmsResult(provider_result={"models": []})

    async def _read_item(self, client: FlyMachinesClient, app_name: str) -> FlyDeploymentItemData:
        try:
            machines = await client.list_machines(app_name)
        except ResourceNotFoundError as exc:
            raise DeploymentNotFoundError(deployment_id=app_name, cause=exc) from exc
        return item_from_machines(app_name, machines)

    async def list(
        self,
        *,
        user_id: IdLike,
        params: DeploymentListParams | None = None,
        db: AsyncSession,
    ) -> DeploymentListResult:
        """List Langflow deployments in the Fly organization."""
        client = await self._get_client(user_id=user_id, db=db)
        try:
            wanted = [str(deployment_id) for deployment_id in (params.deployment_ids or [])] if params else []
            if (
                params
                and params.deployment_types is not None
                and not any(kind in SUPPORTED_ADAPTER_DEPLOYMENT_TYPES for kind in params.deployment_types)
            ):
                return DeploymentListResult(deployments=[])
            if wanted:
                app_names = wanted
            else:
                apps = await client.list_apps()
                app_names = [
                    str(app["name"]) for app in apps if str(app.get("name") or "").startswith(FLY_APP_NAME_PREFIX)
                ]

            async def read(app_name: str) -> FlyDeploymentItemData | None:
                try:
                    return await self._read_item(client, app_name)
                except DeploymentNotFoundError:
                    return None

            items = await asyncio.gather(*(read(app_name) for app_name in app_names))
        finally:
            await client.aclose()

        deployments = [
            ItemResult(
                id=item.app_name,
                name=item.app_name,
                type=DeploymentType.AGENT,
                provider_data=item.model_dump(mode="json"),
            )
            for item in items
            # Without an id filter, only report apps this adapter created.
            if item is not None and (wanted or item.state != "no-machine")
        ]
        return DeploymentListResult(deployments=deployments)

    async def get(
        self,
        *,
        user_id: IdLike,
        deployment_id: IdLike,
        deployment_type: DeploymentType | None = None,
        db: AsyncSession,
    ) -> DeploymentGetResult:
        self._require_supported_type(deployment_type)
        app_name = str(deployment_id).strip()
        client = await self._get_client(user_id=user_id, db=db)
        try:
            item = await self._read_item(client, app_name)
        finally:
            await client.aclose()
        return DeploymentGetResult(
            id=app_name,
            name=app_name,
            type=DeploymentType.AGENT,
            description=item.description,
            provider_data=item.model_dump(mode="json"),
        )

    async def update(
        self,
        *,
        user_id: IdLike,
        deployment_id: IdLike,
        deployment_type: DeploymentType | None = None,
        payload: DeploymentUpdate,
        db: AsyncSession,
    ) -> DeploymentUpdateResult:
        """Change the deployment in place. The Fly app, its URL and its API key stay the same."""
        self._require_supported_type(deployment_type)
        app_name = str(deployment_id).strip()
        changes: FlyDeploymentUpdatePayload = self._parse("deployment_update", payload.provider_data or {})
        # The lock is taken before the current flows are read, so the last-flow check sees settled state.
        async with _app_lock(app_name):
            return await self._update(user_id=user_id, app_name=app_name, changes=changes, payload=payload, db=db)

    async def _update(
        self,
        *,
        user_id: IdLike,
        app_name: str,
        changes: FlyDeploymentUpdatePayload,
        payload: DeploymentUpdate,
        db: AsyncSession,
    ) -> DeploymentUpdateResult:
        client = await self._get_client(user_id=user_id, db=db)
        try:
            await _release_db_transaction(db)
            try:
                machines = await client.list_machines(app_name)
            except ResourceNotFoundError as exc:
                raise DeploymentNotFoundError(deployment_id=app_name, cause=exc) from exc
            machine_id = str(_managed_machine(app_name, machines)["id"])
            # The lock every worker respects. What was read before it may be stale, so read again.
            await client.acquire_lease(app_name, machine_id)
            machines = await client.list_machines(app_name)
            machine = _managed_machine(app_name, machines)
            item = item_from_machines(app_name, machines)
            if (
                not item.flows_readable
                and not changes.replace_flows
                and (changes.upsert_flows or changes.remove_flow_ids)
            ):
                # Writing the record now would drop every flow this update does not name.
                raise InvalidDeploymentOperationError(_UNREADABLE_FLOWS_MESSAGE)
            flows = {flow.flow_id: flow for flow in item.flows}
            if item.flows_readable:
                _remember_endpoints(app_name, flows)

            upsert_ids = [str(flow.flow_id) for flow in changes.upsert_flows]
            wanted_out = [*flows] if changes.replace_flows else changes.remove_flow_ids
            remove_ids = [flow_id for flow_id in dict.fromkeys(wanted_out) if flow_id not in upsert_ids]
            flows_known = item.flows_readable or changes.replace_flows
            # With an unreadable record the flows are unknown, and this update does not touch them.
            if flows_known and not (set(flows) - set(remove_ids)) | set(upsert_ids):
                msg = "A deployment needs at least one flow. Delete the deployment instead."
                raise InvalidDeploymentOperationError(msg)

            previous: dict[str, dict[str, Any] | None] = {}
            api_key = ""
            try:
                if changes.upsert_flows or remove_ids:
                    # Flows are changed through the server, which Fly Proxy suspends while the deployment is idle.
                    await client.ensure_started(app_name, machine)
                    api_key = await client.read_api_key(app_name, machine_id)
                    async with self._server_client(app_name=app_name, api_key=api_key) as server:
                        await server.wait_until_healthy()
                        # Remember what is served now, to put it back if this update fails part-way.
                        before = {
                            flow_id: await server.get_flow(flow_id=flow_id) for flow_id in [*upsert_ids, *remove_ids]
                        }
                        previous.update(before)
                        for flow in changes.upsert_flows:
                            flow_id = str(flow.flow_id)
                            current = flows.get(flow_id)
                            # A flow that is already served keeps its endpoint, so callers' URLs do not change.
                            taken = {bound.endpoint_name for bound in flows.values()}
                            # So does a flow a rollback puts back after this request took it out.
                            wanted = _remembered_endpoint(app_name, flow_id) or flow.endpoint_name
                            endpoint_name = current.endpoint_name if current else _free_endpoint_name(wanted, taken)
                            await server.upsert_flow(
                                flow_id=flow_id,
                                flow={
                                    "name": flow.name,
                                    "description": flow.description,
                                    "data": flow.data,
                                    "endpoint_name": endpoint_name,
                                },
                            )
                            # A new binding gets an id of its own. The plain id can already be taken
                            # when the flow's content was replaced in place since it was loaded.
                            snapshot_id = flow.snapshot_id or snapshot_id_for(app_name, flow_id, flow.source_ref)
                            if not flow.snapshot_id and current and current.snapshot_id.startswith(snapshot_id):
                                snapshot_id = f"{snapshot_id}:{secrets.token_hex(3)}"
                            flows[flow_id] = build_flow_binding(
                                app_name,
                                flow_id=flow_id,
                                name=flow.name,
                                endpoint_name=endpoint_name,
                                source_ref=flow.source_ref,
                                snapshot_id=snapshot_id,
                            )
                        for flow_id in remove_ids:
                            await server.delete_flow(flow_id=flow_id)
                            flows.pop(flow_id, None)

                display_name = changes.display_name or item.display_name
                description = item.description
                if payload.spec is not None and "description" in payload.spec.model_fields_set:
                    description = (payload.spec.description or "").strip() or None
                metadata = {METADATA_DISPLAY_NAME: display_name, METADATA_DESCRIPTION: description or ""}
                if flows_known:
                    metadata[METADATA_FLOWS] = encode_flows_metadata(list(flows.values()))
                # Otherwise the record of flows is left exactly as it is. A rename must not replace a
                # record it could not read with an empty one. Fly keeps the keys a change does not name.
                await client.update_metadata(app_name, machine_id, metadata)
            except BaseException:
                if previous:
                    # Flows changed but the update did not finish: put the server back as it was,
                    # so it still matches the metadata on Fly and the attachments in Langflow.
                    await asyncio.shield(self._restore_flows(app_name=app_name, api_key=api_key, previous=previous))
                raise
        finally:
            await client.aclose()
        result = FlyDeploymentUpdateResultData(
            display_name=display_name,
            description=description,
            app_name=app_name,
            url=app_url(app_name),
            flows=list(flows.values()),
            loaded_flows=[flows[flow_id] for flow_id in upsert_ids if flow_id in flows],
        )
        return DeploymentUpdateResult(id=app_name, provider_result=result.model_dump(mode="json"))

    async def redeploy(
        self,
        *,
        user_id: IdLike,
        deployment_id: IdLike,
        deployment_type: DeploymentType | None = None,
        db: AsyncSession,
    ) -> RedeployResult:
        _ = (user_id, deployment_id, deployment_type, db)
        msg = "Redeploying a Fly.io deployment is not supported yet."
        raise OperationNotSupportedError(msg)

    async def duplicate(
        self,
        *,
        user_id: IdLike,
        deployment_id: IdLike,
        deployment_type: DeploymentType | None = None,
        db: AsyncSession,
    ) -> DeploymentDuplicateResult:
        _ = (user_id, deployment_id, deployment_type, db)
        msg = "Duplicating a Fly.io deployment is not supported yet."
        raise OperationNotSupportedError(msg)

    async def delete(
        self,
        *,
        user_id: IdLike,
        deployment_id: IdLike,
        deployment_type: DeploymentType | None = None,  # noqa: ARG002
        db: AsyncSession,
    ) -> DeploymentDeleteResult:
        """Destroy the Fly app, with its Machine, volume and secrets."""
        app_name = str(deployment_id).strip()
        logger.info("Deleting Fly deployment app=%s", app_name)
        client = await self._get_client(user_id=user_id, db=db)
        try:
            if not await self._owns_app(client, app_name):
                # The deployment Langflow knew is gone, and the name now belongs to something else.
                # Langflow forgets its record. The app is not this adapter's to destroy.
                logger.warning("Fly app %s was not created by Langflow; it is left in place", app_name)
                raise DeploymentNotFoundError(deployment_id=app_name)
            await client.delete_app(app_name)
        except ResourceNotFoundError as exc:
            raise DeploymentNotFoundError(deployment_id=app_name, cause=exc) from exc
        finally:
            await client.aclose()
        return DeploymentDeleteResult(id=app_name)

    async def get_status(
        self,
        *,
        user_id: IdLike,
        deployment_id: IdLike,
        deployment_type: DeploymentType | None = None,
        db: AsyncSession,
    ) -> DeploymentStatusResult:
        self._require_supported_type(deployment_type)
        app_name = str(deployment_id).strip()
        client = await self._get_client(user_id=user_id, db=db)
        try:
            item = await self._read_item(client, app_name)
        finally:
            await client.aclose()
        return DeploymentStatusResult(id=app_name, provider_data=item.model_dump(mode="json"))

    async def create_execution(
        self,
        *,
        user_id: IdLike,
        payload: ExecutionCreate,
        db: AsyncSession,
    ) -> ExecutionCreateResult:
        """Run a flow of the deployment and return its result. Runs are synchronous."""
        self._require_supported_type(payload.deployment_type)
        app_name = str(payload.deployment_id).strip()
        run_input: FlyExecutionInput = self._parse("execution_input", payload.provider_data or {})
        client = await self._get_client(user_id=user_id, db=db)
        try:
            await _release_db_transaction(db)
            try:
                machines = await client.list_machines(app_name)
            except ResourceNotFoundError as exc:
                raise DeploymentNotFoundError(deployment_id=app_name, cause=exc) from exc
            item = item_from_machines(app_name, machines)
            flow = self._select_flow(item, run_input.flow)
            machine = _managed_machine(app_name, machines)
            machine_id = str(machine["id"])
            # The key is read inside the Machine, which Fly Proxy suspends while the deployment is idle.
            woken = await client.ensure_started(app_name, machine)
            api_key = await client.read_api_key(app_name, machine_id)
        finally:
            await client.aclose()

        # Without a session the server files every run under the flow id, so separate chats would share memory.
        session_id = run_input.session_id or run_input.thread_id or str(uuid4())
        request: dict[str, Any] = {
            "input_value": run_input.input_value or run_input.input or "",
            "input_type": run_input.input_type,
            "output_type": run_input.output_type,
            "session_id": session_id,
        }
        if run_input.tweaks:
            request["tweaks"] = run_input.tweaks
        async with self._server_client(app_name=app_name, api_key=api_key) as server:
            if woken:
                # "started" is the Machine, not Langflow. Fly can drop a suspend snapshot,
                # and the server then boots from cold, which takes about a minute.
                await server.wait_until_healthy()
            run_result = await server.run_flow(flow=flow.endpoint_name, payload=request)

        result = FlyExecutionResultData(
            flow_id=flow.flow_id,
            endpoint_name=flow.endpoint_name,
            session_id=run_result.get("session_id") or session_id,
            thread_id=run_result.get("session_id") or session_id,
            output_text=_message_text(run_result),
            outputs=list(run_result.get("outputs") or []),
        )
        return ExecutionCreateResult(deployment_id=app_name, provider_result=result.model_dump(mode="json"))

    async def _restore_flows(self, *, app_name: str, api_key: str, previous: dict[str, dict[str, Any] | None]) -> None:
        """Best effort: give the deployed server back the flows it had before a failed update."""
        try:
            async with self._server_client(app_name=app_name, api_key=api_key) as server:
                for flow_id, flow in previous.items():
                    if flow is None:
                        await server.delete_flow(flow_id=flow_id)
                        continue
                    await server.upsert_flow(
                        flow_id=flow_id,
                        flow={key: flow.get(key) for key in ("name", "description", "data", "endpoint_name")},
                    )
        except Exception:  # noqa: BLE001 - the original error is the one to report
            logger.warning("Could not restore the flows of Fly deployment %s after a failed update", app_name)

    async def update_snapshot(
        self,
        *,
        user_id: IdLike,
        db: AsyncSession,
        snapshot_id: str,
        flow_artifact: BaseFlowArtifact,
    ) -> SnapshotUpdateResult:
        """Replace the content of one loaded flow. Its endpoint, the URL and the API key stay the same."""
        app_name = snapshot_id.split(":", 1)[0].strip()
        async with _app_lock(app_name):
            return await self._update_snapshot(
                user_id=user_id, db=db, app_name=app_name, snapshot_id=snapshot_id, flow_artifact=flow_artifact
            )

    async def _update_snapshot(
        self,
        *,
        user_id: IdLike,
        db: AsyncSession,
        app_name: str,
        snapshot_id: str,
        flow_artifact: BaseFlowArtifact,
    ) -> SnapshotUpdateResult:
        client = await self._get_client(user_id=user_id, db=db)
        previous: dict[str, dict[str, Any] | None] = {}
        api_key = ""
        try:
            await _release_db_transaction(db)
            try:
                machines = await client.list_machines(app_name)
            except ResourceNotFoundError as exc:
                raise DeploymentNotFoundError(deployment_id=app_name, cause=exc) from exc
            machine_id = str(_managed_machine(app_name, machines)["id"])
            # The lock every worker respects. What was read before it may be stale, so read again.
            await client.acquire_lease(app_name, machine_id)
            machines = await client.list_machines(app_name)
            machine = _managed_machine(app_name, machines)
            item = item_from_machines(app_name, machines)
            bound = next((flow for flow in item.flows if flow.snapshot_id == snapshot_id), None)
            if bound is None or bound.flow_id != str(flow_artifact.id):
                msg = f"The deployment does not serve the flow of snapshot '{snapshot_id}'."
                raise InvalidContentError(msg)
            await client.ensure_started(app_name, machine)
            api_key = await client.read_api_key(app_name, machine_id)
            async with self._server_client(app_name=app_name, api_key=api_key) as server:
                await server.wait_until_healthy()
                # Remember what is served now, to put it back if this update fails part-way.
                previous[bound.flow_id] = await server.get_flow(flow_id=bound.flow_id)
                await server.upsert_flow(
                    flow_id=bound.flow_id,
                    flow={
                        "name": flow_artifact.name,
                        "description": flow_artifact.description,
                        "data": flow_artifact.data,
                        "endpoint_name": bound.endpoint_name,
                    },
                )
            source_ref = str((flow_artifact.provider_data or {}).get("source_ref") or "") or None
            if source_ref and source_ref != bound.source_ref:
                # Record which version is now served. The snapshot id stays the same.
                flows = [
                    flow.model_copy(update={"source_ref": source_ref}) if flow.snapshot_id == snapshot_id else flow
                    for flow in item.flows
                ]
                await client.update_metadata(app_name, machine_id, {METADATA_FLOWS: encode_flows_metadata(flows)})
        except BaseException:
            if previous:
                # The new content is live but the update did not finish: serve the old version again,
                # so the deployment still matches its record on Fly and the attachment in Langflow.
                await asyncio.shield(self._restore_flows(app_name=app_name, api_key=api_key, previous=previous))
            raise
        finally:
            await client.aclose()
        return SnapshotUpdateResult(snapshot_id=snapshot_id)

    @staticmethod
    def _select_flow(item: FlyDeploymentItemData, selector: str | None) -> FlyFlowBinding:
        if not item.flows:
            msg = "This deployment has no flows loaded."
            raise InvalidDeploymentOperationError(msg)
        if selector is None:
            # A caller that names no flow, such as the test chat, gets the first one.
            return item.flows[0]
        wanted = selector.strip()
        for flow in item.flows:
            if wanted in {flow.snapshot_id, flow.flow_id, flow.endpoint_name, flow.source_ref}:
                return flow
        msg = f"The deployment has no flow '{wanted}'."
        raise InvalidContentError(msg)

    async def get_execution(
        self,
        *,
        user_id: IdLike,
        execution_id: IdLike,
        deployment_type: DeploymentType | None = None,
        db: AsyncSession,
    ) -> ExecutionStatusResult:
        _ = (user_id, execution_id, deployment_type, db)
        msg = "Fly.io deployments run flows synchronously. The result is returned when the run is created."
        raise OperationNotSupportedError(msg)

    async def list_configs(
        self,
        *,
        user_id: IdLike,  # noqa: ARG002
        params: ConfigListParams | None = None,  # noqa: ARG002
        db: AsyncSession,  # noqa: ARG002
    ) -> ConfigListResult:
        return ConfigListResult(configs=[])

    async def list_snapshots(
        self,
        *,
        user_id: IdLike,
        params: SnapshotListParams | None = None,
        db: AsyncSession,
    ) -> SnapshotListResult:
        """List the flows loaded in the given deployments."""
        app_names = [str(deployment_id) for deployment_id in (params.deployment_ids or [])] if params else []
        wanted_ids = {str(snapshot_id) for snapshot_id in (params.snapshot_ids or [])} if params else set()
        # A snapshot id starts with the name of the app that holds it.
        app_names.extend(snapshot_id.split(":", 1)[0] for snapshot_id in wanted_ids if ":" in snapshot_id)
        app_names = list(dict.fromkeys(app_names))
        if not app_names:
            return SnapshotListResult(snapshots=[])
        client = await self._get_client(user_id=user_id, db=db)
        try:
            snapshots: list[dict[str, Any]] = []
            for app_name in app_names:
                try:
                    item = await self._read_item(client, app_name)
                except DeploymentNotFoundError:
                    continue
                if not item.flows_readable:
                    # An empty answer would tell Langflow the flows are gone, and it would drop its attachments.
                    msg = f"The flows of Fly.io deployment '{app_name}' could not be read."
                    raise DeploymentError(msg, error_code="deployment_error")
                snapshots.extend(
                    {"id": flow.snapshot_id, "name": flow.name, "provider_data": flow.model_dump(mode="json")}
                    for flow in item.flows
                    if not wanted_ids or flow.snapshot_id in wanted_ids
                )
        finally:
            await client.aclose()
        return SnapshotListResult(snapshots=snapshots)

    async def verify_credentials(
        self,
        *,
        user_id: IdLike,  # noqa: ARG002
        payload: VerifyCredentials,
    ) -> VerifyCredentialsResult:
        """Check that the token works and can see the organization."""
        credentials: FlyVerifyCredentialsPayload = self._parse("verify_credentials", payload.provider_data)
        async with FlyMachinesClient(
            token=credentials.api_key,
            org_slug=credentials.org_slug,
            base_url=payload.base_url,
        ) as client:
            try:
                await client.list_apps()
            except (AuthenticationError, AuthorizationError):
                raise
            except ResourceNotFoundError as exc:
                msg = f"The Fly.io organization '{credentials.org_slug}' was not found for this token."
                raise InvalidContentError(msg, cause=exc) from exc
        return VerifyCredentialsResult(provider_result={"org_slug": credentials.org_slug})

    async def teardown(self) -> None:
        """Nothing to release: clients are created per call."""
