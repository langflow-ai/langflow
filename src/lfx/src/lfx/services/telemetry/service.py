"""Asynchronous Segment product-usage telemetry for lfx."""

from __future__ import annotations

import hashlib
import os
import platform
import traceback
from datetime import datetime, timezone
from typing import TYPE_CHECKING, get_args

from lfx.services.telemetry.base import BaseTelemetryService
from lfx.services.telemetry.constants import DEFAULT_SEGMENT_WRITE_KEY, SUB_PRODUCT_MCP, Edition
from lfx.services.telemetry.schema import (
    ExceptionPayload,
    MCPToolPayload,
    ShutdownPayload,
    VersionPayload,
)
from lfx.services.telemetry.transport import SegmentTransport

if TYPE_CHECKING:
    from pydantic import BaseModel

_DEFAULT_BASE_URL = "https://api.segment.io/v1/track"
_FLUSH_TIMEOUT_SECONDS = 5.0


class TelemetryService(BaseTelemetryService):
    """Async telemetry service that sends events to Segment."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        write_key: str | None = None,
        do_not_track: bool | None = None,
        edition: str | None = None,
    ):
        super().__init__()
        edition = edition or os.environ.get("LANGFLOW_EDITION", "")
        if do_not_track is None:
            do_not_track = os.environ.get("DO_NOT_TRACK", "false").lower() in {"1", "true"}
        self.transport = SegmentTransport(
            base_url=base_url or os.environ.get("LANGFLOW_SEGMENT_API_URL", _DEFAULT_BASE_URL),
            write_key=write_key or os.environ.get("LANGFLOW_SEGMENT_WRITE_KEY") or DEFAULT_SEGMENT_WRITE_KEY,
            do_not_track=do_not_track,
            edition=edition if edition in get_args(Edition) else "opensource",
            common_fields={
                "productVersion": self._get_version(),
                "subProductTitle": SUB_PRODUCT_MCP,
                "osName": platform.system().lower(),
            },
            deliver=self._deliver_queued,
        )
        self._start_time = datetime.now(timezone.utc)
        self.set_ready()

    @property
    def name(self) -> str:
        return "telemetry_service"

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self.transport.running or not self.transport.enabled:
            return
        self._start_time = datetime.now(timezone.utc)
        self.transport.start()

    async def stop(self) -> None:
        await self.transport.stop(flush_timeout=_FLUSH_TIMEOUT_SECONDS)

    async def flush(self) -> None:
        await self.transport.flush(_FLUSH_TIMEOUT_SECONDS)

    async def teardown(self) -> None:
        await self.stop()

    # ------------------------------------------------------------------
    # Core send
    # ------------------------------------------------------------------

    async def send_telemetry_data(self, payload: BaseModel, path: str | None = None) -> None:
        await self.transport.send(payload, path)

    # ------------------------------------------------------------------
    # Public log methods
    # ------------------------------------------------------------------

    async def log_package_run(self, payload: BaseModel) -> None:
        await self._enqueue(payload, "run")

    async def log_integration_action(self, payload: BaseModel) -> None:
        """Queue an integration event without waiting for the telemetry transport."""
        await self._enqueue(payload, "integration_action")

    async def log_package_shutdown(self) -> None:
        elapsed = int((datetime.now(timezone.utc) - self._start_time).total_seconds())
        await self._enqueue(ShutdownPayload(time_running=elapsed), "shutdown")

    async def log_package_version(self) -> None:
        python_version = ".".join(platform.python_version().split(".")[:2])
        payload = VersionPayload(
            package="lfx",
            version=self._get_version(),
            platform=platform.platform(),
            python=python_version,
            arch=platform.machine(),
            client_type=SUB_PRODUCT_MCP,
        )
        await self._enqueue(payload, None)

    async def log_package_playground(self, payload: BaseModel) -> None:
        await self._enqueue(payload, "playground")

    async def log_package_component(self, payload: BaseModel) -> None:
        await self._enqueue(payload, "component")

    async def log_exception(self, exc: Exception, context: str) -> None:
        stack = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        payload = ExceptionPayload(
            exception_type=exc.__class__.__name__,
            exception_message=str(exc)[:500],
            exception_context=context,
            stack_trace_hash=hashlib.sha256(stack.encode()).hexdigest()[:16],
        )
        await self._enqueue(payload, "exception")

    async def log_mcp_tool(self, payload: MCPToolPayload) -> None:
        await self._enqueue(payload, "mcp_tool")

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _enqueue(self, payload: BaseModel, path: str | None) -> None:
        await self.transport.enqueue(payload, path)

    async def _deliver_queued(self, payload: BaseModel, path: str | None, _user_id: str | None) -> None:
        await self.send_telemetry_data(payload, path)

    @staticmethod
    def _get_version() -> str:
        try:
            from importlib.metadata import version

            return version("lfx")
        except Exception:  # noqa: BLE001
            return "unknown"
