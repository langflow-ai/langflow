from __future__ import annotations

import asyncio
import hashlib
import os
import platform
import traceback
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from lfx.log.logger import logger
from lfx.services.telemetry.constants import SUB_PRODUCT_DESKTOP, SUB_PRODUCT_OSS
from lfx.services.telemetry.transport import SegmentTransport

from langflow.services.base import Service
from langflow.services.telemetry.context import get_current_telemetry_user_id
from langflow.services.telemetry.opentelemetry import OpenTelemetry
from langflow.services.telemetry.run_event_store import append_run_event
from langflow.services.telemetry.schema import (
    MAX_TELEMETRY_PAYLOAD_SIZE,
    ComponentIndexPayload,
    ComponentInputsPayload,
    ComponentPayload,
    DeploymentPayload,
    EmailPayload,
    ExceptionPayload,
    PlaygroundPayload,
    RunPayload,
    ShutdownPayload,
    VersionPayload,
)
from langflow.utils.version import get_version_info

if TYPE_CHECKING:
    from lfx.services.settings.service import SettingsService
    from pydantic import BaseModel

    from langflow.services.telemetry.schema import IntegrationActionPayload


def database_dialect(database_url: str | None) -> str:
    """Return only the engine name of a database URL, such as ``sqlite`` or ``postgresql``.

    The rest of the URL carries a host and often credentials, so nothing but the
    backend name may reach a telemetry payload.
    """
    if not database_url:
        return "unknown"
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import ArgumentError

    try:
        return make_url(database_url).get_backend_name()
    except (ArgumentError, ValueError):
        return "unknown"


class TelemetryService(Service):
    name = "telemetry_service"

    def __init__(self, settings_service: SettingsService):
        super().__init__()
        self.settings_service = settings_service
        self.transport = SegmentTransport(
            base_url=settings_service.settings.segment_api_url,
            write_key=settings_service.settings.segment_write_key,
            do_not_track=(
                os.getenv("DO_NOT_TRACK", "false").lower() in {"1", "true"} or settings_service.settings.do_not_track
            ),
            edition=settings_service.settings.edition,
            common_fields={
                "productVersion": get_version_info()["version"],
                "osName": platform.system().lower(),
            },
            config_dir=settings_service.settings.config_dir,
            deliver=self._deliver_queued,
        )
        self._start_time = datetime.now(timezone.utc)

        self.ot = OpenTelemetry(prometheus_enabled=settings_service.settings.prometheus_enabled)
        self.architecture: str | None = None
        self.log_package_version_task: asyncio.Task | None = None
        self.log_package_email_task: asyncio.Task | None = None
        self.client_type = self._get_client_type()

    @property
    def anonymous_id(self) -> str:
        return self.transport.anonymous_id

    async def send_telemetry_data(
        self, payload: BaseModel, path: str | None = None, user_id: str | None = None
    ) -> None:
        """Send ``payload`` now, without the queue."""
        await self.transport.send(
            self._with_client_type(payload), path, user_id=user_id, anonymous_id=self._event_anonymous_id(payload)
        )

    async def log_package_run(self, payload: RunPayload) -> None:
        # Recorded before the transport's do-not-track gate: enterprise
        # metering must see every run even when outbound telemetry is off.
        # The store is process-local and bounded; see run_event_store.
        append_run_event(payload)
        await self._queue_event(payload, "run")

    async def log_package_deployment(self, payload: DeploymentPayload) -> None:
        await self._queue_event(payload, "deployment")

    async def log_integration_action(self, payload: IntegrationActionPayload) -> None:
        """Queue an integration event through the normal tracking-consent boundary."""
        await self._queue_event(payload, "integration_action")

    async def log_package_deployment_provider(self, payload: DeploymentPayload) -> None:
        await self._queue_event(payload, "deployment_provider")

    async def log_package_deployment_run(self, payload: DeploymentPayload) -> None:
        await self._queue_event(payload, "deployment_run")

    async def log_package_shutdown(self) -> None:
        payload = ShutdownPayload(time_running=(datetime.now(timezone.utc) - self._start_time).seconds)
        await self._queue_event(payload, "shutdown")

    async def _queue_event(self, payload: BaseModel, path: str | None) -> None:
        await self.transport.enqueue(payload, path, user_id=get_current_telemetry_user_id())

    async def _deliver_queued(self, payload: BaseModel, path: str | None, user_id: str | None) -> None:
        await self.send_telemetry_data(payload, path, user_id)

    def _with_client_type(self, payload: BaseModel) -> BaseModel:
        if payload.client_type is None:
            payload.client_type = self.client_type
        return payload

    @staticmethod
    def _event_anonymous_id(payload: BaseModel) -> str | None:
        """Give each registration email event its own identity, apart from the installation."""
        return str(uuid.uuid4()) if isinstance(payload, EmailPayload) else None

    def _get_langflow_desktop(self) -> bool:
        # Coerce to bool, could be 1, 0, True, False, "1", "0", "True", "False"
        return str(os.getenv("LANGFLOW_DESKTOP", "False")).lower() in {"1", "true"}

    def _get_client_type(self) -> str:
        return SUB_PRODUCT_DESKTOP if self._get_langflow_desktop() else SUB_PRODUCT_OSS

    async def _send_email_telemetry(self) -> None:
        """Send the telemetry event for the registered email address."""
        from langflow.utils.registered_email_util import get_email_model

        payload: EmailPayload | None = get_email_model()

        if not payload:
            await logger.adebug("Aborted operation to send email telemetry event. No registered email address.")
            return

        await logger.adebug(f"Sending email telemetry event: {payload.email}")

        try:
            await self.log_package_email(payload=payload)
        except Exception as err:  # noqa: BLE001
            await logger.aerror(f"Failed to send email telemetry event: {payload.email}: {err}")
            return

        await logger.adebug(f"Successfully sent email telemetry event: {payload.email}")

    async def log_package_version(self) -> None:
        python_version = ".".join(platform.python_version().split(".")[:2])
        version_info = get_version_info()
        if self.architecture is None:
            self.architecture = (await asyncio.to_thread(platform.architecture))[0]
        payload = VersionPayload(
            package=version_info["package"].lower(),
            version=version_info["version"],
            platform=platform.platform(),
            python=python_version,
            cache_type=self.settings_service.settings.cache_type,
            backend_only=self.settings_service.settings.backend_only,
            arch=self.architecture,
            auto_login=self.settings_service.auth_settings.AUTO_LOGIN,
            database_dialect=database_dialect(self.settings_service.settings.database_url),
            client_type=self.client_type,
        )
        await self._queue_event(payload, None)

    async def log_package_email(self, payload: EmailPayload) -> None:
        await self._queue_event(payload, "email")

    async def log_package_playground(self, payload: PlaygroundPayload) -> None:
        await self._queue_event(payload, "playground")

    async def log_package_component(self, payload: ComponentPayload) -> None:
        await self._queue_event(payload, "component")

    async def log_package_component_inputs(self, payload: ComponentInputsPayload) -> None:
        """Log component input values, splitting into multiple requests if needed.

        Args:
            payload: Component inputs payload to log
        """
        chunks = payload.split_if_needed(max_payload_size=MAX_TELEMETRY_PAYLOAD_SIZE)

        # Queue each chunk separately
        for chunk in chunks:
            await self._queue_event(chunk, "component_inputs")

    async def log_component_index(self, payload: ComponentIndexPayload) -> None:
        await self._queue_event(payload, "component_index")

    async def log_exception(self, exc: Exception, context: str) -> None:
        """Log unhandled exceptions to telemetry.

        Args:
            exc: The exception that occurred
            context: Context where exception occurred ("lifespan" or "handler")
        """
        # Get the stack trace and hash it for grouping similar exceptions
        stack_trace = traceback.format_exception(type(exc), exc, exc.__traceback__)
        stack_trace_str = "".join(stack_trace)
        #  Hash stack trace for grouping similar exceptions, truncated to save space
        stack_trace_hash = hashlib.sha256(stack_trace_str.encode()).hexdigest()[:16]

        payload = ExceptionPayload(
            exception_type=exc.__class__.__name__,
            exception_message=str(exc)[:500],  # Truncate long messages
            exception_context=context,
            stack_trace_hash=stack_trace_hash,
        )
        await self._queue_event(payload, "exception")

    def start(self) -> None:
        if self.transport.running or not self.transport.enabled:
            return
        try:
            self._start_time = datetime.now(timezone.utc)
            self.transport.start()
            self.log_package_version_task = asyncio.create_task(self.log_package_version())
            if self._get_langflow_desktop():
                self.log_package_email_task = asyncio.create_task(self._send_email_telemetry())
        except Exception:  # noqa: BLE001
            logger.exception("Error starting telemetry service")

    async def flush(self) -> None:
        await self.transport.flush()

    @staticmethod
    async def _cancel_task(task: asyncio.Task, cancel_msg: str) -> None:
        task.cancel(cancel_msg)
        await asyncio.wait([task])
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                raise exc

    async def stop(self) -> None:
        if not self.transport.running or self.transport.stopping:
            return
        try:
            # Queue the final event before closing the queue to new events.
            await self.log_package_shutdown()
            await self.transport.stop()
            if self.log_package_version_task:
                await self._cancel_task(
                    self.log_package_version_task,
                    "Cancel telemetry log package version task",
                )
            if self.log_package_email_task:
                await self._cancel_task(
                    self.log_package_email_task,
                    "Cancel telemetry log package email task",
                )
        except Exception:  # noqa: BLE001
            await logger.aexception("Error stopping tracing service")

    async def teardown(self) -> None:
        await self.stop()
        # Unconditional, and separate from stop(): the OTLP application telemetry is gated on
        # OTEL_* env, not on do_not_track, so it can be live even when product analytics is off
        # (stop() early-returns in that case). Off the event loop: the final export can block on
        # the network. A no-op when no provider was installed.
        await asyncio.to_thread(self.ot.shutdown)
