"""The one Segment transport for product-usage telemetry, shared by lfx and the Langflow backend."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import httpx

from lfx.log.logger import logger
from lfx.services.telemetry.constants import IBM_PRODUCT_PROPERTIES, get_ibm_common_event
from lfx.services.telemetry.identity import get_hashed_user_id, get_or_create_anonymous_id, is_installation_user_id
from lfx.services.telemetry.plan import to_plan_properties
from lfx.services.telemetry.privacy import get_safe_payload_properties

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping
    from pathlib import Path

    from pydantic import BaseModel


class SegmentTransport:
    """Queue, HTTP client and request body for Segment ``track`` calls.

    Callers choose the events and build the payloads. They pass in what only they know:
    the user id captured when the event was queued, an ``anonymous_id`` for an event with
    its own identity, the common properties of the sending package and the settings.
    ``deliver`` receives each queued event; callers pass their own send method so that
    queued events take the same path as direct sends.
    """

    def __init__(
        self,
        *,
        base_url: str,
        write_key: str | None,
        do_not_track: bool,
        edition: str,
        common_fields: Mapping[str, Any],
        config_dir: str | Path | None = None,
        deliver: Callable[[BaseModel, str | None, str | None], Awaitable[None]] | None = None,
    ):
        self.base_url = base_url
        self.write_key = write_key or ""
        self.do_not_track = do_not_track
        self.edition = edition
        self.common_fields = dict(common_fields)
        self.anonymous_id = get_or_create_anonymous_id(config_dir) if self.enabled else ""

        self.deliver = deliver or self._send_queued
        self.queue: asyncio.Queue[tuple[BaseModel, str | None, str | None]] = asyncio.Queue()
        self.client: httpx.AsyncClient | None = None
        self.worker_task: asyncio.Task | None = None
        self.running = False
        self.stopping = False

    @property
    def enabled(self) -> bool:
        return not self.do_not_track and bool(self.write_key)

    def start(self) -> None:
        if self.running or not self.enabled:
            return
        self.running = True
        self.stopping = False
        self.client = httpx.AsyncClient(timeout=10.0)
        self.worker_task = asyncio.create_task(self._worker())

    async def enqueue(
        self,
        payload: BaseModel,
        path: str | None,
        *,
        user_id: str | None = None,
    ) -> None:
        if not self.enabled or self.stopping:
            return
        await self.queue.put((payload, path, user_id))

    async def flush(self, timeout: float | None = None) -> None:
        if self.do_not_track:
            return
        try:
            await asyncio.wait_for(self.queue.join(), timeout=timeout)
        except Exception:  # noqa: BLE001
            await logger.adebug("Telemetry flush did not finish")

    async def stop(self, *, flush_timeout: float | None = None) -> None:
        """Send what is queued, then close the client. Events queued after this are dropped."""
        if not self.running or self.stopping:
            return
        self.stopping = True
        await self.flush(flush_timeout)
        self.running = False
        if self.worker_task:
            self.worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.worker_task
            self.worker_task = None
        if self.client:
            await self.client.aclose()
            self.client = None
        self.queue = asyncio.Queue()

    def build_body(
        self,
        payload: BaseModel,
        path: str | None = None,
        *,
        user_id: str | None = None,
        anonymous_id: str | None = None,
    ) -> dict[str, Any]:
        """Return the ``track`` body for ``payload`` sent on ``path``.

        ``anonymous_id`` gives the event its own identity and user id; otherwise the event
        belongs to this installation, and ``user_id`` is kept only when it is an installation
        user id.
        """
        event_anonymous_id = anonymous_id or self.anonymous_id
        properties = to_plan_properties(get_safe_payload_properties(payload))
        for key, value in self.common_fields.items():
            properties.setdefault(key, value)
        properties.update(IBM_PRODUCT_PROPERTIES)
        properties["productPlanName"] = self.edition
        properties["instanceId"] = event_anonymous_id
        properties["subscriptionId"] = event_anonymous_id
        event, process_type, legacy_event = get_ibm_common_event(path)
        properties["object"] = legacy_event
        if process_type is not None:
            properties["processType"] = process_type
        else:
            properties.update({"action": "registered", "name": "Email", "namespace": "Langflow"})
        if anonymous_id:
            event_user_id = get_hashed_user_id(anonymous_id)
        elif is_installation_user_id(user_id):
            event_user_id = user_id
        else:
            event_user_id = get_hashed_user_id(self.anonymous_id)
        return {
            "anonymousId": event_anonymous_id,
            "userId": event_user_id,
            "event": event,
            "messageId": str(uuid.uuid4()),
            "properties": properties,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    async def send(
        self,
        payload: BaseModel,
        path: str | None = None,
        *,
        user_id: str | None = None,
        anonymous_id: str | None = None,
    ) -> None:
        if not self.enabled or self.client is None:
            return
        try:
            body = self.build_body(payload, path, user_id=user_id, anonymous_id=anonymous_id)
            response = await self.client.post(self.base_url, auth=(self.write_key, ""), json=body)
            if not response.is_success:
                await logger.awarning(f"Telemetry request failed with status {response.status_code}")
        except Exception as err:  # noqa: BLE001
            await logger.adebug(f"Telemetry send failed: {type(err).__name__}")

    async def _send_queued(self, payload: BaseModel, path: str | None, user_id: str | None) -> None:
        await self.send(payload, path, user_id=user_id)

    async def _worker(self) -> None:
        while self.running:
            got_item = False
            try:
                payload, path, user_id = await self.queue.get()
                got_item = True
                await self.deliver(payload, path, user_id)
            except asyncio.CancelledError:
                break
            except Exception:  # noqa: BLE001
                with contextlib.suppress(Exception):
                    await logger.adebug("Telemetry worker error")
            finally:
                if got_item:
                    self.queue.task_done()
