"""HTTP clients for the Fly.io deployment adapter.

``FlyMachinesClient`` talks to the Fly Machines API. ``DeployedLangflowClient``
talks to the Langflow server that runs inside a deployment.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, cast

import httpx
from lfx.services.adapters.deployment.exceptions import (
    AuthenticationError,
    AuthorizationError,
    CredentialResolutionError,
    DeploymentError,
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
    MACHINE_STATE_STARTED,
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

    async def aclose(self) -> None:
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
        for attempt in range(RATE_LIMIT_RETRIES + 1):
            try:
                response = await self._client.request(method, path, json=json, params=params)
            except httpx.TimeoutException as exc:
                msg = f"Fly.io timed out while {action}."
                raise DeploymentTimeoutError(msg, cause=exc) from exc
            except httpx.HTTPError as exc:
                msg = f"Could not reach Fly.io while {action}."
                raise ServiceUnavailableError(msg, cause=exc) from exc
            if response.status_code != HTTP_TOO_MANY_REQUESTS or attempt == RATE_LIMIT_RETRIES:
                break
            await asyncio.sleep(RATE_LIMIT_BACKOFF_SECONDS * (attempt + 1))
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

    async def create_app(self, name: str) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/apps",
            json={"name": name, "org_slug": self.org_slug},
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

    async def list_machines(self, name: str) -> list[dict[str, Any]]:
        return list(
            await self._request("GET", f"/apps/{name}/machines", action="listing Machines", resource=name) or []
        )

    async def start_machine(self, name: str, machine_id: str) -> None:
        """Wake a suspended or stopped Machine and wait until it is started."""
        await self._request(
            "POST", f"/apps/{name}/machines/{machine_id}/start", action="waking the Machine", resource=name
        )
        await self._request(
            "GET",
            f"/apps/{name}/machines/{machine_id}/wait",
            params={"state": MACHINE_STATE_STARTED, "timeout": WAKE_TIMEOUT_SECONDS},
            action="waiting for the Machine to wake",
            resource=name,
        )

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
