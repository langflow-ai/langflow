"""Audit trail for supervised steps."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from lfx.log.logger import logger


class AuditEvent(str, Enum):
    PROBE = "probe"
    """The step is still running at a probe interval."""
    FAILED = "failed"
    """An attempt failed or stalled."""
    ROLLED_BACK = "rolled_back"
    """The step's state was put back to what it was before the failed attempt."""
    RESTARTED = "restarted"
    """A new attempt is about to start."""
    RECOVERED = "recovered"
    """A restarted step succeeded."""
    GAVE_UP = "gave_up"
    """The failure was handed back to the run."""


class AuditRecord(BaseModel):
    """One supervisor action.

    Records carry identifiers and error types, never inputs, outputs or exception
    messages, because those can hold flow data and a sink may leave the server.
    """

    model_config = ConfigDict(frozen=True)

    event: AuditEvent
    run_id: str
    flow_id: str | None = None
    vertex_id: str
    component_type: str
    attempt: int
    elapsed_s: float
    error_type: str | None = None
    reason: str | None = None
    delay_s: float | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class AuditSink(Protocol):
    """Receives every audit record. A sink that raises is logged and never fails the run."""

    async def write(self, record: AuditRecord) -> None: ...


class LogAuditSink:
    """Writes records to the application log. Probes are debug noise; everything else is a warning or info."""

    async def write(self, record: AuditRecord) -> None:
        message = f"Run supervisor: {record.model_dump_json(exclude_none=True)}"
        if record.event is AuditEvent.PROBE:
            await logger.adebug(message)
        elif record.event in {AuditEvent.FAILED, AuditEvent.GAVE_UP}:
            await logger.awarning(message)
        else:
            await logger.ainfo(message)
