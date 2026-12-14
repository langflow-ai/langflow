"""HTTP clients for the Fly.io deployment adapter.

``FlyMachinesClient`` talks to the Fly Machines API. ``DeployedLangflowClient``
talks to the Langflow server that runs inside a deployment.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, cast

import httpx
from lfx.services.adapters.deployment.exceptions import (
    AuthenticationError,
    AuthorizationError,
    CredentialResolutionError,
    DeploymentError,
    DeploymentServiceError,
    DeploymentTimeoutError,
    InvalidContentError,
    RateLimitError,
    ResourceConflictError,
    ResourceNotFoundError,
    ServiceUnavailableError,
)

from langflow.services.adapters.deployment.context import DeploymentProviderIDContext
from langflow.services.adapters.deployment.fly.constants import (
    BOOT_POLL_INTERVAL_SECONDS,
    BOOT_TIMEOUT_SECONDS,
    FLY_DEFAULT_ORG_SLUG,
    FLY_MACHINES_API_URL,
    HEALTH_CHECK_PATH,
    LEASE_NONCE_HEADER,
    LEASE_POLL_SECONDS,
    LEASE_RENEW_SECONDS,
    LEASE_TTL_SECONDS,
    LEASE_WAIT_SECONDS,
    MACHINE_STATE_STARTED,
    MACHINE_STATE_STOPPED,
    MACHINE_TRANSITIONAL_STATES,
    RATE_LIMIT_BACKOFF_SECONDS,
    RATE_LIMIT_RETRIES,
    REQUEST_TIMEOUT_SECONDS,
    RUN_TIMEOUT_SECONDS,
    SECRET_API_KEY,
    WAKE_TIMEOUT_SECONDS,
)
from langflow.services.auth import utils as auth_utils
from langflow.services.database.models.deployment_provider_account.crud import get_provider_account_by_id

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlmodel.ext.asyncio.session import AsyncSession as SQLModelAsyncSession
    from typing_extensions import Self

logger = logging.getLogger(__name__)

HTTP_UNAUTHORIZED = 401
HTTP_FORBIDDEN = 403
HTTP_NOT_FOUND = 404
HTTP_CONFLICT = 409
HTTP_PRECONDITION_FAILED = 412
HTTP_UNPROCESSABLE = 422
HTTP_TOO_MANY_REQUESTS = 429
HTTP_SERVER_ERROR = 500
_NAME_TAKEN_MARKERS = ("already been taken", "already exists", "has already been taken", "name is taken")


def _error_text(response: httpx.Response) -> str:
    """Return the provider's error message without echoing request data."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:300]
    if isinstance(body, dict):
        for key in ("error", "detail", "message"):
            value = body.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:300]
    return str(body)[:300]


_LEASE_HELD_MARKER = "lease currently held"


def _lease_is_held(response: httpx.Response) -> bool:
    return response.status_code == HTTP_CONFLICT and _LEASE_HELD_MARKER in _error_text(response).lower()


def raise_for_fly_response(response: httpx.Response, *, action: str, resource: str | None = None) -> None:
    """Translate a failed HTTP response into the framework's deployment errors."""
    status_code = response.status_code
    if status_code < httpx.codes.BAD_REQUEST:
        return
    detail = _error_text(response)
    message = f"Fly.io failed while {action}: {detail}"
    if status_code == HTTP_UNAUTHORIZED:
        message = "Fly.io rejected the API token. Check that it is valid and has not expired."
        raise AuthenticationError(message, error_code="authentication_error")
    if status_code == HTTP_FORBIDDEN:
        message = "The Fly.io API token is not allowed to do this. Check which organization and apps it can access."
        raise AuthorizationError(message, error_code="authorization_error")
    if status_code == HTTP_NOT_FOUND:
        raise ResourceNotFoundError(message, resource_id=resource)
    lowered = detail.lower()
    if status_code == HTTP_CONFLICT and _LEASE_HELD_MARKER in lowered:
        message = "Another change to this deployment is in progress. Try again in a moment."
        raise ResourceConflictError(message, resource="deployment", resource_name=resource)
    if status_code == HTTP_CONFLICT or any(marker in lowered for marker in _NAME_TAKEN_MARKERS):
        raise ResourceConflictError(message, resource="app", resource_name=resource)
    if status_code == HTTP_TOO_MANY_REQUESTS:
        raise RateLimitError(message)
    if status_code == HTTP_PRECONDITION_FAILED:
        # The Machines API answers 412 when the Machine is not running.
        raise ServiceUnavailableError(message)
    if status_code in {httpx.codes.BAD_REQUEST, HTTP_UNPROCESSABLE}:
        raise InvalidContentError(message)
    if status_code >= HTTP_SERVER_ERROR:
        raise ServiceUnavailableError(message)
    raise DeploymentError(message, error_code="deployment_error")


class FlyMachinesClient:
    """Thin async client for the Fly Machines API."""

    def __init__(
        self,
        *,
        token: str,
        org_slug: str = FLY_DEFAULT_ORG_SLUG,
        base_url: str = FLY_MACHINES_API_URL,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        token = token.strip()
        # Tokens made by `fly tokens create` carry their own scheme.
        authorization = token if token.startswith("FlyV1 ") else f"Bearer {token}"
        self.org_slug = org_slug
        self._client = httpx.AsyncClient(
            base_url=f"{base_url.rstrip('/')}/v1",
            headers={"Authorization": authorization},
            timeout=REQUEST_TIMEOUT_SECONDS,
            transport=transport,
        )
        self._lease: tuple[str, str, str] | None = None
        self._lease_keeper: asyncio.Task[None] | None = None

    async def aclose(self) -> None:
        await self.release_lease()
        await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        action: str,
        resource: str | None = None,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        headers = None
        if self._lease is not None and f"/machines/{self._lease[1]}" in path:
            headers = {LEASE_NONCE_HEADER: self._lease[2]}
        attempt = 0
        lease_deadline = time.monotonic() + LEASE_WAIT_SECONDS
        while True:
            try:
                response = await self._client.request(method, path, json=json, params=params, headers=headers)
            except httpx.TimeoutException as exc:
                msg = f"Fly.io timed out while {action}."
                raise DeploymentTimeoutError(msg, cause=exc) from exc
            except httpx.HTTPError as exc:
                msg = f"Could not reach Fly.io while {action}."
                raise ServiceUnavailableError(msg, cause=exc) from exc
            if response.status_code == HTTP_TOO_MANY_REQUESTS and attempt < RATE_LIMIT_RETRIES:
                attempt += 1
                await asyncio.sleep(RATE_LIMIT_BACKOFF_SECONDS * attempt)
                continue
            if _lease_is_held(response) and time.monotonic() < lease_deadline:
                # Another worker is changing this deployment. Changes are short, so wait for it.
                await asyncio.sleep(LEASE_POLL_SECONDS)
                continue
            break
        raise_for_fly_response(response, action=action, resource=resource)
        if not response.content.strip():
            return None
        return response.json()

    async def current_token(self) -> dict[str, Any]:
        return await self._request("GET", "/tokens/current", action="checking the API token") or {}

    async def list_apps(self) -> list[dict[str, Any]]:
        body = await self._request(
            "GET",
            "/apps",
            params={"org_slug": self.org_slug},
            action="listing apps",
            resource=self.org_slug,
        )
        return list((body or {}).get("apps") or [])

    async def create_app(self, name: str, *, idempotency_key: str | None = None) -> dict[str, Any]:
        """Create the app. With a key, sending the same call again returns the app the first one made."""
        body = {"name": name, "org_slug": self.org_slug}
        if idempotency_key:
            body["idempotency_key"] = idempotency_key
        return await self._request(
            "POST",
            "/apps",
            json=body,
            action="creating the app",
            resource=name,
        )

    async def get_app(self, name: str) -> dict[str, Any]:
        return await self._request("GET", f"/apps/{name}", action="reading the app", resource=name)

    async def delete_app(self, name: str) -> None:
        await self._request(
            "DELETE", f"/apps/{name}", params={"force": "true"}, action="deleting the app", resource=name
        )

    async def assign_ip(self, name: str, ip_type: str) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/apps/{name}/ip_assignments",
            json={"type": ip_type},
            action="assigning an IP address",
            resource=name,
        )

    async def set_secrets(self, name: str, values: dict[str, str]) -> int | None:
        """Set app secrets and return the secrets version new Machines must wait for."""
        body = await self._request(
            "POST", f"/apps/{name}/secrets", json={"values": values}, action="setting secrets", resource=name
        )
        body = body or {}
        return body.get("version") or body.get("Version")

    async def create_volume(self, name: str, *, volume: dict[str, Any]) -> dict[str, Any]:
        return await self._request(
            "POST", f"/apps/{name}/volumes", json=volume, action="creating the volume", resource=name
        )

    async def create_machine(self, name: str, *, machine: dict[str, Any]) -> dict[str, Any]:
        return await self._request(
            "POST", f"/apps/{name}/machines", json=machine, action="creating the Machine", resource=name
        )

    async def list_volumes(self, name: str) -> list[dict[str, Any]]:
        return list(await self._request("GET", f"/apps/{name}/volumes", action="listing volumes", resource=name) or [])

    async def acquire_lease(self, name: str, machine_id: str) -> None:
        """Take the lock on a deployment. It is held until ``release_lease`` or ``aclose``.

        Fly gives one caller at a time a lease on a Machine and refuses the
        others, whichever worker or host they run on. A lease held by someone
        else is waited for, then reported as a conflict.
        """
        body = await self._request(
            "POST",
            f"/apps/{name}/machines/{machine_id}/lease",
            json={"ttl": LEASE_TTL_SECONDS, "description": "Langflow is changing this deployment"},
            action="locking the deployment",
            resource=name,
        )
        nonce = str(((body or {}).get("data") or {}).get("nonce") or "")
        if not nonce:
            msg = "Fly.io did not return a lease for the deployment."
            raise DeploymentError(msg, error_code="deployment_error")
        self._lease = (name, machine_id, nonce)
        self._lease_keeper = asyncio.create_task(self._keep_lease(name, machine_id))

    async def _keep_lease(self, name: str, machine_id: str) -> None:
        """Renew the lease while the change runs, so a short lease is enough and a dead worker frees it soon."""
        while True:
            await asyncio.sleep(LEASE_RENEW_SECONDS)
            try:
                await self._request(
                    "POST",
                    f"/apps/{name}/machines/{machine_id}/lease",
                    json={"ttl": LEASE_TTL_SECONDS},
                    action="renewing the lock on the deployment",
                    resource=name,
                )
            except DeploymentServiceError:
                logger.warning("Could not renew the lease on Fly deployment %s", name, exc_info=True)

    async def release_lease(self) -> None:
        if self._lease_keeper is not None:
            self._lease_keeper.cancel()
            self._lease_keeper = None
        if self._lease is None:
            return
        name, machine_id, _nonce = self._lease
        try:
            await self._request(
                "DELETE",
                f"/apps/{name}/machines/{machine_id}/lease",
                action="unlocking the deployment",
                resource=name,
            )
        except DeploymentServiceError:
            # It runs out by itself within LEASE_TTL_SECONDS.
            logger.warning("Could not release the lease on Fly deployment %s", name, exc_info=True)
        finally:
            self._lease = None

    async def list_machines(self, name: str) -> list[dict[str, Any]]:
        return list(
            await self._request("GET", f"/apps/{name}/machines", action="listing Machines", resource=name) or []
        )

    async def _wait_for_state(self, name: str, machine_id: str, state: str, *, instance_id: str | None = None) -> None:
        params: dict[str, Any] = {"state": state, "timeout": WAKE_TIMEOUT_SECONDS}
        if instance_id:
            # Fly requires the Machine version when the state waited for is "stopped".
            params["instance_id"] = instance_id
        await self._request(
            "GET",
            f"/apps/{name}/machines/{machine_id}/wait",
            params=params,
            action="waiting for the Machine to wake",
            resource=name,
        )

    async def start_machine(self, name: str, machine_id: str) -> None:
        """Wake a suspended or stopped Machine and wait until it is started."""
        await self._request(
            "POST", f"/apps/{name}/machines/{machine_id}/start", action="waking the Machine", resource=name
        )
        await self._wait_for_state(name, machine_id, MACHINE_STATE_STARTED)

    async def ensure_started(self, name: str, machine: dict[str, Any]) -> bool:
        """Bring the Machine to "started". Return whether it had to be woken or waited for.

        Fly Proxy starts and suspends the Machine on its own, so a call can arrive in the middle of
        a state change. Fly does not document its answer to a start sent then, so the change is
        waited for first: a Machine that is starting needs no start, and one that is stopping or
        suspending is started once it has settled.
        """
        machine_id = str(machine["id"])
        state = machine.get("state")
        if state == MACHINE_STATE_STARTED:
            return False
        settles_in = MACHINE_TRANSITIONAL_STATES.get(str(state))
        if settles_in:
            await self._wait_for_state(
                name,
                machine_id,
                settles_in,
                instance_id=machine.get("instance_id") if settles_in == MACHINE_STATE_STOPPED else None,
            )
        if settles_in != MACHINE_STATE_STARTED:
            await self.start_machine(name, machine_id)
        return True

    async def update_metadata(self, name: str, machine_id: str, metadata: dict[str, str]) -> None:
        await self._request(
            "PATCH",
            f"/apps/{name}/machines/{machine_id}/metadata",
            json={"metadata": metadata},
            action="saving deployment metadata",
            resource=name,
        )

    async def exec(self, name: str, machine_id: str, command: list[str], *, timeout: int = 10) -> dict[str, Any]:
        """Run a command in the Machine. HTTP 412 means the Machine is not running."""
        return await self._request(
            "POST",
            f"/apps/{name}/machines/{machine_id}/exec",
            json={"command": command, "timeout": timeout},
            action="running a command in the Machine",
            resource=name,
        )

    async def read_api_key(self, name: str, machine_id: str) -> str:
        """Read the deployed server's API key from the Machine's environment.

        The key is a secret of the Fly app. Reading it through the Machine
        means Langflow never has to store it.
        """
        result = await self.exec(name, machine_id, ["printenv", SECRET_API_KEY])
        api_key = str((result or {}).get("stdout") or "").strip()
        if not api_key:
            msg = "The deployment has no API key configured."
            raise CredentialResolutionError(msg)
        return api_key


class DeployedLangflowClient:
    """Client for the Langflow server that runs inside a Fly deployment."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers={"x-api-key": api_key},
            timeout=REQUEST_TIMEOUT_SECONDS,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def wait_until_healthy(
        self,
        *,
        timeout_seconds: float = BOOT_TIMEOUT_SECONDS,
        poll_interval_seconds: float = BOOT_POLL_INTERVAL_SECONDS,
    ) -> None:
        """Poll the health check until the server answers. Langflow takes about a minute to boot."""

        async def poll() -> None:
            while True:
                try:
                    response = await self._client.get(HEALTH_CHECK_PATH, timeout=10)
                    if response.status_code == httpx.codes.OK:
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(poll_interval_seconds)

        try:
            # One wall-clock limit for the whole wait, probes and pauses included.
            await asyncio.wait_for(poll(), timeout=timeout_seconds)
        except asyncio.TimeoutError as exc:
            msg = f"The deployment did not become healthy within {int(timeout_seconds)} seconds."
            raise DeploymentTimeoutError(msg, cause=exc) from exc

    async def _request(
        self,
        method: str,
        path: str,
        *,
        action: str,
        json: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        try:
            response = await self._client.request(
                method, path, json=json, timeout=timeout if timeout is not None else REQUEST_TIMEOUT_SECONDS
            )
        except httpx.TimeoutException as exc:
            msg = f"The deployment timed out while {action}."
            raise DeploymentTimeoutError(msg, cause=exc) from exc
        except httpx.HTTPError as exc:
            msg = f"Could not reach the deployment while {action}."
            raise ServiceUnavailableError(msg, cause=exc) from exc
        if response.status_code >= httpx.codes.BAD_REQUEST:
            detail = _error_text(response)
            msg = f"The deployment failed while {action} (HTTP {response.status_code}): {detail}"
            if response.status_code == HTTP_NOT_FOUND:
                raise ResourceNotFoundError(msg)
            if response.status_code >= HTTP_SERVER_ERROR:
                raise ServiceUnavailableError(msg)
            raise InvalidContentError(msg)
        if not response.content.strip():
            return None
        return response.json()

    async def delete_flow(self, *, flow_id: str) -> None:
        """Remove a flow from the server. A flow that is already gone is fine."""
        try:
            await self._request("DELETE", f"/api/v1/flows/{flow_id}", action="removing a flow")
        except ResourceNotFoundError:
            return

    async def get_flow(self, *, flow_id: str) -> dict[str, Any] | None:
        """Read a flow as the server holds it, or ``None`` when it is not there."""
        try:
            return await self._request("GET", f"/api/v1/flows/{flow_id}", action="reading a flow")
        except ResourceNotFoundError:
            return None

    async def upsert_flow(self, *, flow_id: str, flow: dict[str, Any]) -> dict[str, Any]:
        """Create or replace a flow under a fixed id, so its URL survives redeploys."""
        return await self._request("PUT", f"/api/v1/flows/{flow_id}", json=flow, action="loading a flow")

    async def run_flow(self, *, flow: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request(
            "POST", f"/api/v1/run/{flow}", json=payload, action="running the flow", timeout=RUN_TIMEOUT_SECONDS
        )


async def resolve_fly_client(*, user_id: UUID | str, db: AsyncSession) -> FlyMachinesClient:
    """Build a Machines API client from the provider account of the current request."""
    request_context = DeploymentProviderIDContext.get_current()
    if request_context is None:
        msg = "Deployment account context is not available for adapter resolution."
        raise CredentialResolutionError(message=msg)
    try:
        provider_account = await get_provider_account_by_id(
            # The adapter interface is typed with SQLAlchemy's session; Langflow passes SQLModel's subclass.
            cast("SQLModelAsyncSession", db),
            provider_id=request_context.provider_id,
            user_id=user_id,
        )
        if provider_account is None:
            msg = "Failed to find deployment provider account credentials."
            raise CredentialResolutionError(message=msg)
        token = auth_utils.decrypt_api_key((provider_account.api_key or "").strip())
        if not token:
            msg = "A Fly.io API token must be configured."
            raise CredentialResolutionError(message=msg)
    except CredentialResolutionError:
        raise
    except Exception as exc:
        msg = "An unexpected error occurred while resolving Fly.io credentials."
        raise CredentialResolutionError(message=msg) from exc
    return FlyMachinesClient(
        token=token,
        org_slug=(provider_account.provider_tenant_id or FLY_DEFAULT_ORG_SLUG).strip(),
        base_url=(provider_account.provider_url or FLY_MACHINES_API_URL).strip(),
    )
