from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Union, cast

from langflow.services.schema import ServiceType

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.services.cache.service import AsyncBaseCacheService, CacheService
    from langflow.services.chat.service import ChatService
    from langflow.services.database.service import DatabaseService
    from langflow.services.session.service import SessionService
    from langflow.services.state.service import StateService
    from langflow.services.store.service import StoreService
    from langflow.services.task.service import TaskService
    from langflow.services.tracing.service import TracingService
    from langflow.services.variable.service import VariableService

# These imports MUST be outside TYPE_CHECKING because FastAPI uses eval_str=True
# to evaluate type annotations, and these types are used as return types for
# dependency functions that FastAPI evaluates at module load time.
from lfx.services.auth.base import BaseAuthService  # noqa: TC002
from lfx.services.authorization.base import BaseAuthorizationService  # noqa: TC002
from lfx.services.catalog_policy.base import BaseCatalogPolicyService  # noqa: TC002
from lfx.services.connection.base import BaseConnectionResolverService  # noqa: TC002
from lfx.services.policy_bundle.base import BasePolicyBundleService  # noqa: TC002
from lfx.services.settings.service import SettingsService  # noqa: TC002

from langflow.services.job_queue.service import JobQueueService  # noqa: TC001
from langflow.services.storage.service import StorageService  # noqa: TC001
from langflow.services.telemetry.service import TelemetryService  # noqa: TC001
from langflow.services.triggers.service import TriggerService  # noqa: TC001


def get_service(service_type: ServiceType, default=None, *, default_factory=None):
    """Retrieves the service instance for the given service type.

    Args:
        service_type (ServiceType): The type of service to retrieve.
        default (ServiceFactory, optional): The default ServiceFactory to use if the service is not found.
            Defaults to None.
        default_factory: Zero-argument provider used only when no registered factory or default instance exists.

    Returns:
        Any: The service instance.

    """
    from lfx.services.manager import get_service_manager

    service_manager = get_service_manager()

    if not service_manager.are_factories_registered():
        # ! This is a workaround to ensure that the service manager is initialized
        # ! Not optimal, but it works for now
        from langflow.services.manager import ServiceManager

        service_manager.register_factories(ServiceManager.get_factories())
    if default_factory is None:
        return service_manager.get(service_type, default)
    return service_manager.get(service_type, default, default_factory=default_factory)


def get_telemetry_service() -> TelemetryService:
    """Retrieves the TelemetryService instance from the service manager.

    Returns:
        TelemetryService: The TelemetryService instance.
    """
    from langflow.services.telemetry.factory import TelemetryServiceFactory

    return get_service(ServiceType.TELEMETRY_SERVICE, default_factory=TelemetryServiceFactory)


def get_tracing_service() -> TracingService:
    """Retrieves the TracingService instance from the service manager.

    Returns:
        TracingService: The TracingService instance.
    """
    from langflow.services.tracing.factory import TracingServiceFactory

    return get_service(ServiceType.TRACING_SERVICE, default_factory=TracingServiceFactory)


def get_state_service() -> StateService:
    """Retrieves the StateService instance from the service manager.

    Returns:
        The StateService instance.
    """
    from langflow.services.state.factory import StateServiceFactory

    return get_service(ServiceType.STATE_SERVICE, default_factory=StateServiceFactory)


def get_storage_service() -> StorageService:
    """Retrieves the storage service instance.

    Returns:
        The storage service instance.
    """
    from langflow.services.storage.factory import StorageServiceFactory

    return get_service(ServiceType.STORAGE_SERVICE, default_factory=StorageServiceFactory)


def get_variable_service() -> VariableService:
    """Retrieves the VariableService instance from the service manager.

    Returns:
        The VariableService instance.

    """
    from langflow.services.variable.factory import VariableServiceFactory

    return get_service(ServiceType.VARIABLE_SERVICE, default_factory=VariableServiceFactory)


def is_settings_service_initialized() -> bool:
    """Check if the SettingsService is already initialized without triggering initialization.

    Returns:
        bool: True if the SettingsService is already initialized, False otherwise.
    """
    from lfx.services.manager import get_service_manager

    return ServiceType.SETTINGS_SERVICE in get_service_manager().services


def get_settings_service() -> SettingsService:
    """Retrieves the SettingsService instance.

    If the service is not yet initialized, it will be initialized before returning.

    Returns:
        The SettingsService instance.

    Raises:
        ValueError: If the service cannot be retrieved or initialized.
    """
    from lfx.services.settings.factory import SettingsServiceFactory

    return get_service(ServiceType.SETTINGS_SERVICE, default_factory=SettingsServiceFactory)


def get_db_service() -> DatabaseService:
    """Retrieves the DatabaseService instance from the service manager.

    Returns:
        The DatabaseService instance.

    """
    from langflow.services.database.factory import DatabaseServiceFactory

    return get_service(ServiceType.DATABASE_SERVICE, default_factory=DatabaseServiceFactory)


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    msg = "get_session is deprecated, use session_scope instead"
    raise NotImplementedError(msg)


@asynccontextmanager
async def session_scope() -> AsyncGenerator[AsyncSession, None]:
    """Context manager for managing an async session scope.

    This context manager is used to manage an async session scope for database operations.
    It ensures that the session is properly committed if no exceptions occur,
    and rolled back if an exception is raised.

    Yields:
        AsyncSession: The async session object.

    Raises:
        Exception: If an error occurs during the session scope.

    """
    from lfx.services.deps import session_scope as lfx_session_scope

    async with lfx_session_scope() as session:
        yield session


@asynccontextmanager
async def session_scope_readonly() -> AsyncGenerator[AsyncSession, None]:
    """A read-only session scope, typed as the SQLModel session that the database service creates."""
    from lfx.services.deps import session_scope_readonly as lfx_session_scope_readonly

    async with lfx_session_scope_readonly() as session:
        # lfx types the session as SQLAlchemy's, but the database service creates SQLModel sessions.
        yield cast("AsyncSession", session)


def get_cache_service() -> Union[CacheService, AsyncBaseCacheService]:  # noqa: UP007
    """Retrieves the cache service from the service manager.

    Returns:
        The cache service instance.
    """
    from langflow.services.cache.factory import CacheServiceFactory

    return get_service(ServiceType.CACHE_SERVICE, default_factory=CacheServiceFactory)


def get_shared_component_cache_service() -> CacheService:
    """Retrieves the cache service from the service manager.

    Returns:
        The cache service instance.
    """
    from langflow.services.shared_component_cache.factory import SharedComponentCacheServiceFactory

    return get_service(ServiceType.SHARED_COMPONENT_CACHE_SERVICE, default_factory=SharedComponentCacheServiceFactory)


def get_session_service() -> SessionService:
    """Retrieves the session service from the service manager.

    Returns:
        The session service instance.
    """
    from langflow.services.session.factory import SessionServiceFactory

    return get_service(ServiceType.SESSION_SERVICE, default_factory=SessionServiceFactory)


def get_task_service() -> TaskService:
    """Retrieves the TaskService instance from the service manager.

    Returns:
        The TaskService instance.

    """
    from langflow.services.task.factory import TaskServiceFactory

    return get_service(ServiceType.TASK_SERVICE, default_factory=TaskServiceFactory)


def get_chat_service() -> ChatService:
    """Get the chat service instance.

    Returns:
        ChatService: The chat service instance.
    """
    return get_service(ServiceType.CHAT_SERVICE)


def get_store_service() -> StoreService:
    """Retrieves the StoreService instance from the service manager.

    Returns:
        StoreService: The StoreService instance.
    """
    return get_service(ServiceType.STORE_SERVICE)


def get_queue_service() -> JobQueueService:
    """Retrieves the QueueService instance from the service manager."""
    from langflow.services.job_queue.factory import JobQueueServiceFactory

    return get_service(ServiceType.JOB_QUEUE_SERVICE, default_factory=JobQueueServiceFactory)


def _is_lfx_no_op_auth_service(service: object) -> bool:
    """Report whether ``service`` is LFX's no-op auth stub.

    Resolved through ``sys.modules`` rather than a direct import so that merely asking the
    question cannot import ``lfx.services.auth.service`` -- that import is what registers
    the stub for the ``auth_service`` slot in the first place. If the module was never
    imported the stub cannot be the resolved service anyway.
    """
    lfx_auth_module = sys.modules.get("lfx.services.auth.service")
    return lfx_auth_module is not None and isinstance(service, lfx_auth_module.AuthService)


def get_auth_service() -> BaseAuthService:
    """Retrieve the authentication service.

    LFX's no-op ``AuthService`` claims the ``auth_service`` slot at import time via
    ``@register_service(..., override=True)``, and a registered service class always wins
    over the factory passed here as a fallback. That stub must never be the resolved
    service in a Langflow process: it raises ``NotImplementedError`` for user/token
    operations and answers API-key checks with ``None``. ``register_all_service_factories()``
    overrides it during startup, so anything touching auth before (or without) that call
    would otherwise get the stub -- swap it out for Langflow's implementation here.

    A plugin-provided auth service (e.g. SSO, registered through ``lfx.toml``) is a
    different class and is left untouched.
    """
    from langflow.services.auth.factory import AuthServiceFactory

    service = get_service(ServiceType.AUTH_SERVICE, default_factory=AuthServiceFactory)
    if not _is_lfx_no_op_auth_service(service):
        return service

    from lfx.services.manager import get_service_manager

    from langflow.services.auth.service import AuthService

    service_manager = get_service_manager()
    service_manager.register_service_class(ServiceType.AUTH_SERVICE, AuthService, override=True)
    service_manager.update(ServiceType.AUTH_SERVICE)
    return get_service(ServiceType.AUTH_SERVICE, default_factory=AuthServiceFactory)


def get_authorization_service() -> BaseAuthorizationService:
    """Retrieve the authorization service."""
    from langflow.services.authorization.factory import AuthorizationServiceFactory

    return get_service(ServiceType.AUTHORIZATION_SERVICE, default_factory=AuthorizationServiceFactory)


def get_connection_resolver_service() -> BaseConnectionResolverService:
    """Retrieve Langflow's active host-pluggable connection resolver."""
    from langflow.services.connection.factory import ConnectionResolverServiceFactory

    return get_service(ServiceType.CONNECTION_RESOLVER_SERVICE, default_factory=ConnectionResolverServiceFactory)


def get_trigger_service() -> TriggerService:
    """Retrieve the trigger persistence service."""
    from langflow.services.triggers.factory import TriggerServiceFactory

    return get_service(ServiceType.TRIGGER_SERVICE, default_factory=TriggerServiceFactory)


def get_catalog_policy_service() -> BaseCatalogPolicyService:
    """Retrieve catalog policy through LFX's validated fail-open dependency."""
    from lfx.services.deps import get_catalog_policy_service as get_lfx_catalog_policy_service

    return get_lfx_catalog_policy_service()


def get_policy_bundle_service() -> BasePolicyBundleService:
    """Retrieve the shared process-local policy bundle coordinator."""
    from lfx.services.deps import get_policy_bundle_service as get_lfx_policy_bundle_service

    return get_lfx_policy_bundle_service()


def get_job_service():
    """Retrieves the JobService instance from the service manager.

    Returns:
        JobService: The JobService instance.
    """
    from langflow.services.jobs.factory import JobServiceFactory

    return get_service(ServiceType.JOB_SERVICE, default_factory=JobServiceFactory)


def get_flow_events_service():
    from langflow.services.flow_events.factory import FlowEventsServiceFactory

    return get_service(ServiceType.FLOW_EVENTS_SERVICE, default_factory=FlowEventsServiceFactory)


def get_memory_base_service():
    """Retrieves the MemoryBaseService instance from the service manager."""
    from langflow.services.memory_base.factory import MemoryBaseServiceFactory

    return get_service(ServiceType.MEMORY_BASE_SERVICE, default_factory=MemoryBaseServiceFactory)


def get_background_execution_service():
    """Retrieves the BackgroundExecutionService instance from the service manager."""
    from langflow.services.background_execution.factory import BackgroundExecutionServiceFactory

    return get_service(ServiceType.BACKGROUND_EXECUTION_SERVICE, default_factory=BackgroundExecutionServiceFactory)


def get_telemetry_writer_service():
    """Return the TelemetryWriterService instance (always registered when langflow is installed)."""
    from langflow.services.telemetry_writer.factory import TelemetryWriterServiceFactory

    return get_service(ServiceType.TELEMETRY_WRITER_SERVICE, default_factory=TelemetryWriterServiceFactory)
