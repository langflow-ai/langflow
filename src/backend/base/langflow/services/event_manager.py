"""Event Manager for Webhook Real-Time Updates.

This module provides an in-memory event broadcasting system for webhook builds.
When a UI is connected via SSE, it receives real-time build events.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from loguru import logger

if TYPE_CHECKING:
    from lfx.events.event_manager import EventManager

# Constants
SSE_QUEUE_MAX_SIZE = 100
SSE_EMIT_TIMEOUT_SECONDS = 1.0
SECONDS_PER_MINUTE = 60


class WebhookEventManager:
    """Manages SSE connections and broadcasts build events for webhooks.

    When a flow is open in the UI, it subscribes to webhook events.
    When a webhook is triggered, events are emitted to all subscribers.

    This provides the same visual experience as clicking "Play" in the UI,
    but triggered by external webhook calls.
    """

    def __init__(self) -> None:
        """Initialize the event manager with empty listeners."""
        self._listeners: dict[str, set[asyncio.Queue]] = defaultdict(set)
        self._vertex_start_times: dict[str, dict[str, float]] = defaultdict(dict)
        self._lock = asyncio.Lock()

    def record_build_start(self, flow_id: str, vertex_id: str) -> None:
        """Record when a vertex build starts for duration calculation."""
        self._vertex_start_times[flow_id][vertex_id] = time.time()

    def get_build_duration(self, flow_id: str, vertex_id: str) -> str | None:
        """Get the formatted build duration for a vertex."""
        start_time = self._vertex_start_times.get(flow_id, {}).get(vertex_id)
        if start_time is None:
            return None
        elapsed = time.time() - start_time
        # Clean up
        self._vertex_start_times[flow_id].pop(vertex_id, None)
        return self._format_duration(elapsed)

    @staticmethod
    def _format_duration(seconds: float) -> str:
        """Format duration in a human-readable way."""
        if seconds < 1:
            return f"{int(seconds * 1000)} ms"
        if seconds < SECONDS_PER_MINUTE:
            return f"{seconds:.1f} s"
        minutes = int(seconds // SECONDS_PER_MINUTE)
        secs = seconds % SECONDS_PER_MINUTE
        return f"{minutes}m {secs:.1f}s"

    async def subscribe(self, flow_id: str) -> asyncio.Queue:
        """Subscribe to receive events for a specific flow.

        Args:
            flow_id: The flow ID to subscribe to

        Returns:
            Queue that will receive events for this flow
        """
        queue: asyncio.Queue = asyncio.Queue(maxsize=SSE_QUEUE_MAX_SIZE)
        async with self._lock:
            self._listeners[flow_id].add(queue)
            listener_count = len(self._listeners[flow_id])

        logger.info(f"New subscriber for flow {flow_id}. Total listeners: {listener_count}")
        return queue

    async def unsubscribe(self, flow_id: str, queue: asyncio.Queue) -> None:
        """Unsubscribe from flow events.

        Args:
            flow_id: The flow ID to unsubscribe from
            queue: The queue to remove
        """
        async with self._lock:
            if flow_id in self._listeners:
                self._listeners[flow_id].discard(queue)
                listener_count = len(self._listeners[flow_id])

                # Clean up empty sets
                if not self._listeners[flow_id]:
                    del self._listeners[flow_id]
                    logger.info(f"All subscribers disconnected for flow {flow_id}")
                else:
                    logger.info(f"Subscriber disconnected from flow {flow_id}. Remaining: {listener_count}")

    async def emit(self, flow_id: str, event_type: str, data: Any) -> None:
        """Emit an event to all subscribers of a flow.

        Args:
            flow_id: The flow ID to emit to
            event_type: Type of event (build_start, end_vertex, etc.)
            data: Event data (will be JSON serialized)
        """
        async with self._lock:
            listeners = self._listeners.get(flow_id, set()).copy()

        if not listeners:
            # No one listening, skip emission (performance optimization)
            return

        # Prepare event
        event = {
            "event": event_type,
            "data": data,
            "timestamp": time.time(),
        }

        # Send to all queues
        dead_queues: set[asyncio.Queue] = set()

        for queue in listeners:
            try:
                await asyncio.wait_for(queue.put(event), timeout=SSE_EMIT_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                # Queue is full (slow consumer), skip this event
                logger.warning(f"Queue full for flow {flow_id}, dropping event {event_type}")
            except Exception as e:  # noqa: BLE001
                # Queue is closed or broken, mark for removal
                logger.error(f"Error putting event in queue for flow {flow_id}: {e}")
                dead_queues.add(queue)

        # Clean up dead queues
        if dead_queues:
            async with self._lock:
                if flow_id in self._listeners:
                    self._listeners[flow_id] -= dead_queues
                    if not self._listeners[flow_id]:
                        del self._listeners[flow_id]

    def has_listeners(self, flow_id: str) -> bool:
        """Check if there are any active listeners for a flow."""
        return flow_id in self._listeners and len(self._listeners[flow_id]) > 0


# Module-level instance (can be replaced in tests via dependency injection)
# TODO: Consider migrating to langflow's service manager pattern for better DI
_webhook_event_manager: WebhookEventManager | None = None


def get_webhook_event_manager() -> WebhookEventManager:
    """Get the webhook event manager instance.

    Returns:
        The WebhookEventManager singleton instance.
    """
    global _webhook_event_manager  # noqa: PLW0603
    if _webhook_event_manager is None:
        _webhook_event_manager = WebhookEventManager()
    return _webhook_event_manager


# Backwards compatibility alias
webhook_event_manager = get_webhook_event_manager()


class WebhookForwardingQueue:
    """Queue adapter that forwards events to the webhook SSE.

    This class implements the queue interface expected by EventManager,
    forwarding events to connected SSE clients instead of storing them.
    """

    def __init__(self, flow_id: str, run_id: str | None = None):
        self.flow_id = flow_id
        self.run_id = run_id
        self._manager = get_webhook_event_manager()

    def put_nowait(self, item: tuple[str, bytes, float]) -> None:
        """Forward event to webhook SSE.

        Args:
            item: Tuple of (event_id, data_bytes, timestamp) from EventManager
        """
        _event_id, data_bytes, _timestamp = item
        try:
            data_str = data_bytes.decode("utf-8").strip()
            if not data_str:
                return

            event_data = json.loads(data_str)
            event_type = event_data.get("event")
            event_payload = event_data.get("data", {})

            if self.run_id and isinstance(event_payload, dict):
                event_payload["run_id"] = self.run_id

            self._emit_async(event_type, event_payload)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"Failed to forward event to webhook SSE: flow_id={self.flow_id}, error={exc}")

    def _emit_async(self, event_type: str, event_payload: Any) -> None:
        """Emit event asynchronously (fire and forget)."""
        _emit_soon(self.flow_id, event_type, event_payload)


def _emit_soon(flow_id: str, event_type: str, event_payload: Any) -> None:
    """Emit an event to the flow's SSE subscribers without waiting (fire and forget)."""
    try:
        loop = asyncio.get_running_loop()
        task = loop.create_task(get_webhook_event_manager().emit(flow_id, event_type, event_payload))
        # Suppress exceptions from fire-and-forget task
        task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
    except RuntimeError:
        pass  # No running loop


_CANVAS_PROGRESS_EVENTS = frozenset({"build_start", "end_vertex", "build_end"})


class CanvasMirrorQueue:
    """Queue for an API run that also shows the run on the flow's open canvas.

    Every event reaches the caller's queue unchanged. Build progress is copied to
    the flow's SSE, and the canvas gets one verdict ``{"run_id", "success"}`` per
    run: when the stream ends, or from ``report_verdict`` for a run without one.
    The stream's own ``end`` carries the result instead, which the UI would read
    as a failure, and a component's error message does not end the run.
    """

    def __init__(self, queue: asyncio.Queue | None, flow_id: str, run_id: str) -> None:
        self._queue = queue
        self._flow_id = flow_id
        self._run_id = run_id
        self._progress = WebhookForwardingQueue(flow_id, run_id)
        self._ended = False
        self._error: str | None = None
        self._reported = False

    def put_nowait(self, item: tuple[str, bytes, float]) -> None:
        if self._queue is not None:
            self._queue.put_nowait(item)
        self._mirror(item)

    async def put(self, item: tuple[str, bytes, float]) -> None:
        if self._queue is not None:
            await self._queue.put(item)
        self._mirror(item)

    def report_verdict(self, *, success: bool, default_error: str = "The run failed") -> None:
        """Tell the canvas how the run ended; only the first verdict counts."""
        if self._reported:
            return
        self._reported = True
        payload: dict[str, Any] = {"run_id": self._run_id, "success": success}
        if not success:
            payload["error"] = self._error or default_error
        _emit_soon(self._flow_id, "end", payload)

    def _mirror(self, item: tuple[str, bytes, float]) -> None:
        # The stream ends with (None, None, ...); a run that never reached its end was stopped.
        if not item[0]:
            self.report_verdict(success=self._ended, default_error="The run stopped")
            return
        # EventManager names each item "<event type>-<uuid>"; tokens skip decoding.
        event_type = item[0].partition("-")[0]
        if event_type in _CANVAS_PROGRESS_EVENTS:
            self._progress.put_nowait(item)
        elif event_type == "end":
            self._ended = True
        elif event_type == "error":
            self._error = _error_text(item)


def _error_text(item: tuple[str, bytes, float]) -> str:
    try:
        data = json.loads(item[1].decode("utf-8")).get("data") or {}
    except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
        return "Run failed"
    if isinstance(data, dict):
        return str(data.get("error") or data.get("text") or "Run failed")
    return str(data) or "Run failed"


def create_webhook_event_manager(flow_id: str, run_id: str | None = None) -> EventManager:
    """Create an EventManager that forwards events to the webhook SSE.

    This allows webhook execution to emit real-time build events
    (end_vertex with build_data, build_start, etc.) to connected UI clients.

    Args:
        flow_id: The flow ID to emit events for
        run_id: Optional run ID to include in events

    Returns:
        EventManager configured to forward events to webhook SSE
    """
    from lfx.events.event_manager import EventManager

    queue = WebhookForwardingQueue(flow_id, run_id)
    manager = EventManager(queue)

    # Register all standard events
    manager.register_event("on_token", "token")
    manager.register_event("on_vertices_sorted", "vertices_sorted")
    manager.register_event("on_error", "error")
    manager.register_event("on_end", "end")
    manager.register_event("on_message", "add_message")
    manager.register_event("on_remove_message", "remove_message")
    manager.register_event("on_end_vertex", "end_vertex")
    manager.register_event("on_build_start", "build_start")
    manager.register_event("on_build_end", "build_end")

    return manager
