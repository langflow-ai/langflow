from __future__ import annotations

import sqlite3
import tempfile
import threading
import time
from abc import abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, get_args
from uuid import uuid4

from langflow.services.base import Service

if TYPE_CHECKING:
    from collections.abc import Iterable

FLOW_EVENT_TYPES = Literal[
    "component_added",
    "component_removed",
    "component_configured",
    "connection_added",
    "connection_removed",
    "flow_updated",
    "flow_settled",
]

# Pages an agent may open in the person's browser. The browser maps each one to its route,
# so a request can never carry an address of its own.
NAVIGATION_PAGES = Literal[
    "flows",
    "flow",
    "components",
    "project_mcp_server",
    "files",
    "knowledge_bases",
    "datasets",
    "evaluations",
    "settings",
    "global_variables",
    "model_providers",
    "database_providers",
    "mcp_servers",
    "connections",
    "triggers",
    "mcp_client",
    "api_keys",
    "shortcuts",
    "messages",
]
NAVIGATION_OUTCOMES = Literal["opened", "unavailable"]
NavigationStatus = Literal["pending", "opened", "unavailable", "expired"]


@dataclass(frozen=True)
class FlowEvent:
    type: str
    timestamp: float
    summary: str = ""


@dataclass(frozen=True)
class FinishedWork:
    flow_id: str
    finished_at: float


@dataclass(frozen=True)
class OpenFlow:
    flow_id: str
    seen_at: float
    on_screen: bool


@dataclass(frozen=True)
class NavigationRequest:
    id: str
    page: str
    flow_id: str | None
    expires_at: float
    outcome: str | None

    def status(self, now: float) -> NavigationStatus:
        if self.outcome == "opened":
            return "opened"
        if self.outcome == "unavailable":
            return "unavailable"
        return "expired" if now > self.expires_at else "pending"


_SCHEMA = """
CREATE TABLE IF NOT EXISTS flow_events (
    flow_id    TEXT NOT NULL,
    ts         REAL NOT NULL,
    type       TEXT NOT NULL,
    summary    TEXT NOT NULL DEFAULT '',
    expires_at REAL NOT NULL,
    user_id    TEXT
);
CREATE INDEX IF NOT EXISTS idx_flow_events_flow_ts ON flow_events(flow_id, ts);
CREATE INDEX IF NOT EXISTS idx_flow_events_expires ON flow_events(expires_at);
CREATE TABLE IF NOT EXISTS flow_viewers (
    user_id   TEXT NOT NULL,
    flow_id   TEXT NOT NULL,
    seen_at   REAL NOT NULL,
    on_screen INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, flow_id)
);
CREATE TABLE IF NOT EXISTS navigation_requests (
    id         TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    page       TEXT NOT NULL,
    flow_id    TEXT,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    outcome    TEXT
);
CREATE INDEX IF NOT EXISTS idx_navigation_requests_user ON navigation_requests(user_id, created_at);
"""


class BaseFlowEventsService(Service):
    """The events, open flows, and page requests that tie an outside agent to the person's browser.

    Every record is short-lived: it only drives transient UI state (banner, canvas lock,
    navigation), so a backend may lose it on restart.
    """

    name = "flow_events_service"

    TTL_SECONDS: float = 60.0
    SETTLE_TIMEOUT: float = 10.0
    # A finish notice waits longer than the canvas settle, so a model that pauses
    # mid-run is not announced as done.
    NOTICE_QUIET_SECONDS: float = 30.0
    # An event can commit up to the busy timeout after its timestamp, so the
    # finished-work cursor trails the clock; callers drop repeats.
    CURSOR_GRACE_SECONDS: float = 10.0
    # The flow page polls every 5 s while idle, so a flow it polled within this
    # window is still open in a tab.
    OPEN_WINDOW_SECONDS: float = 15.0
    # A steady poll refreshes a viewer row at most this often per worker.
    VIEW_WRITE_INTERVAL: float = 4.0
    # Tabs poll every few seconds; a request nobody takes in this window is dropped, so a tab
    # brought into view later never jumps to a page the agent already gave up on.
    NAVIGATION_TTL_SECONDS: float = 10.0
    _VIEW_CACHE_LIMIT: int = 1024
    MAX_EVENTS_PER_FLOW: int = 1000

    _VALID_EVENT_TYPES: frozenset[str] = frozenset(get_args(FLOW_EVENT_TYPES))

    def __init__(self) -> None:
        self._last_view_writes: dict[tuple[str, str], tuple[float, bool]] = {}
        # The routes call these methods from worker threads.
        self._view_lock = threading.Lock()

    def _check_event_type(self, event_type: str) -> None:
        if event_type not in self._VALID_EVENT_TYPES:
            msg = f"Invalid event type: {event_type!r}. Must be one of {sorted(self._VALID_EVENT_TYPES)}"
            raise ValueError(msg)

    def _settle(self, all_events: list[FlowEvent], since: float, now: float) -> tuple[list[FlowEvent], bool]:
        after = [e for e in all_events if e.timestamp > since]
        if not after and not all_events:
            return [], True
        if any(e.type == "flow_settled" for e in after):
            return after, True
        return after, now - all_events[-1].timestamp >= self.SETTLE_TIMEOUT

    def _finished(
        self, rows: Iterable[tuple[str, float, str]], since: float, now: float
    ) -> tuple[list[FinishedWork], float]:
        last_by_flow: dict[str, tuple[float, str]] = {}
        for flow_id, ts, event_type in rows:
            last_by_flow[flow_id] = (ts, event_type)

        finished = []
        for flow_id, (ts, event_type) in last_by_flow.items():
            finished_at = ts if event_type == "flow_settled" else ts + self.NOTICE_QUIET_SECONDS
            if since < finished_at <= now:
                finished.append(FinishedWork(flow_id=flow_id, finished_at=finished_at))
        return finished, now - self.CURSOR_GRACE_SECONDS

    def _view_is_fresh(self, key: tuple[str, str], now: float, *, on_screen: bool) -> bool:
        with self._view_lock:
            last = self._last_view_writes.get(key)
        return last is not None and last[1] == on_screen and now - last[0] < self.VIEW_WRITE_INTERVAL

    def _remember_view(self, key: tuple[str, str], now: float, *, on_screen: bool) -> None:
        with self._view_lock:
            self._last_view_writes[key] = (now, on_screen)
            if len(self._last_view_writes) > self._VIEW_CACHE_LIMIT:
                cutoff = now - self.TTL_SECONDS
                self._last_view_writes = {k: v for k, v in self._last_view_writes.items() if v[0] >= cutoff}

    @abstractmethod
    def append(self, flow_id: str, event_type: str, summary: str = "", user_id: str | None = None) -> FlowEvent: ...

    @abstractmethod
    def get_since(self, flow_id: str, since: float) -> tuple[list[FlowEvent], bool]: ...

    @abstractmethod
    def finished_since(self, user_id: str, since: float) -> tuple[list[FinishedWork], float]: ...

    @abstractmethod
    def mark_viewed(self, user_id: str, flow_id: str, *, on_screen: bool) -> None: ...

    @abstractmethod
    def open_flows(self, user_id: str) -> list[OpenFlow]: ...

    @abstractmethod
    def request_navigation(self, user_id: str, page: str, flow_id: str | None = None) -> NavigationRequest: ...

    @abstractmethod
    def pending_navigation(self, user_id: str) -> list[NavigationRequest]: ...

    @abstractmethod
    def get_navigation(self, user_id: str, request_id: str) -> NavigationRequest | None: ...

    @abstractmethod
    def claim_navigation(self, user_id: str, request_id: str, outcome: str) -> NavigationRequest | None: ...


class FlowEventsService(BaseFlowEventsService):
    """SQLite-backed event queue keyed by flow_id.

    Uses Python's stdlib sqlite3 in WAL mode for cross-worker visibility (multiple
    uvicorn/gunicorn workers share the same on-disk database file). TTL-based
    cleanup is performed lazily on each write and read.

    Limitations:
    - Events are ephemeral: lost on disk cleanup or container restart.
    - Replicas with their own cache folders do not share it; with a Redis cache the
      factory uses RedisFlowEventsService instead.
      This is acceptable since events only drive transient UI state (banner, canvas lock).
    - Multiple browser tabs polling the same flow will each see events independently
      but may show slightly different banner/lock state due to independent polling cycles.
    """

    def __init__(self, cache_dir: str | Path | None = None) -> None:
        super().__init__()
        if cache_dir is None:
            cache_dir = Path(tempfile.gettempdir()) / "langflow_flow_events"
        cache_dir = Path(cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = cache_dir / "flow_events.sqlite"
        # isolation_level=None puts pysqlite in autocommit mode so we manage
        # transactions explicitly via BEGIN/COMMIT.
        self._conn = sqlite3.connect(
            str(self._db_path),
            isolation_level=None,
            check_same_thread=False,
            timeout=5.0,
        )
        # Serialize use of the single connection across asyncio tasks / FastAPI threads
        # in this worker. WAL handles cross-worker concurrency.
        self._lock = threading.Lock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(_SCHEMA)
            self._ensure_user_column()

    def _has_user_column(self) -> bool:
        columns = self._conn.execute("PRAGMA table_info(flow_events)").fetchall()
        return any(column[1] == "user_id" for column in columns)

    def _ensure_user_column(self) -> None:
        # A store written by an older version has no user_id column. Another
        # worker may add it between our check and our ALTER, so a duplicate is fine.
        if not self._has_user_column():
            try:
                self._conn.execute("ALTER TABLE flow_events ADD COLUMN user_id TEXT")
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc).lower():
                    raise
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_flow_events_user_ts ON flow_events(user_id, ts)")

    def append(self, flow_id: str, event_type: str, summary: str = "", user_id: str | None = None) -> FlowEvent:
        self._check_event_type(event_type)

        now = time.time()
        event = FlowEvent(type=event_type, timestamp=now, summary=summary)
        expires_at = now + self.TTL_SECONDS

        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                # Opportunistic TTL cleanup across all flows.
                self._conn.execute("DELETE FROM flow_events WHERE expires_at < ?", (now,))
                self._conn.execute(
                    "INSERT INTO flow_events (flow_id, ts, type, summary, expires_at, user_id)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (flow_id, now, event_type, summary, expires_at, user_id),
                )
                # Bound per-flow size: keep only the most recent MAX_EVENTS_PER_FLOW rows.
                # Order by (ts, rowid) so events appended in the same microsecond have a
                # stable, insertion-aware ordering when picking which rows to drop.
                self._conn.execute(
                    """
                    DELETE FROM flow_events
                    WHERE rowid IN (
                        SELECT rowid FROM flow_events
                        WHERE flow_id = ?
                        ORDER BY ts DESC, rowid DESC
                        LIMIT -1 OFFSET ?
                    )
                    """,
                    (flow_id, self.MAX_EVENTS_PER_FLOW),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

        return event

    def get_since(self, flow_id: str, since: float) -> tuple[list[FlowEvent], bool]:
        """Return (events_after_since, settled).

        settled is True if:
        - No events exist for this flow, OR
        - A flow_settled event exists after `since`, OR
        - The most recent event is older than SETTLE_TIMEOUT seconds.
        """
        now = time.time()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT type, ts, summary
                FROM flow_events
                WHERE flow_id = ? AND expires_at >= ?
                ORDER BY ts ASC, rowid ASC
                """,
                (flow_id, now),
            ).fetchall()

        all_events = [FlowEvent(type=r[0], timestamp=r[1], summary=r[2]) for r in rows]
        return self._settle(all_events, since, time.time())

    def finished_since(self, user_id: str, since: float) -> tuple[list[FinishedWork], float]:
        """Return the flows where this user's agent finished after `since`, and the next cursor.

        Work on a flow ends with a flow_settled event, or NOTICE_QUIET_SECONDS
        after its last event. Pass the returned cursor as the next `since`; it
        trails the clock, so a recent end can be returned twice.
        """
        now = time.time()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT flow_id, ts, type
                FROM flow_events
                WHERE user_id = ? AND expires_at >= ?
                ORDER BY ts ASC, rowid ASC
                """,
                (user_id, now),
            ).fetchall()

        return self._finished(rows, since, now)

    def mark_viewed(self, user_id: str, flow_id: str, *, on_screen: bool) -> None:
        """Record that this user's browser has the flow open, and whether that tab is in view."""
        now = time.time()
        key = (user_id, flow_id)
        if self._view_is_fresh(key, now, on_screen=on_screen):
            return
        with self._lock:
            self._conn.execute(
                "INSERT INTO flow_viewers (user_id, flow_id, seen_at, on_screen) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(user_id, flow_id)"
                " DO UPDATE SET seen_at = excluded.seen_at, on_screen = excluded.on_screen",
                (user_id, flow_id, now, int(on_screen)),
            )
            self._conn.execute("DELETE FROM flow_viewers WHERE seen_at < ?", (now - self.TTL_SECONDS,))
        self._remember_view(key, now, on_screen=on_screen)

    def open_flows(self, user_id: str) -> list[OpenFlow]:
        """Return the flows this user's browser polled recently, the one in view first."""
        now = time.time()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT flow_id, seen_at, on_screen
                FROM flow_viewers
                WHERE user_id = ? AND seen_at >= ?
                ORDER BY on_screen DESC, seen_at DESC
                """,
                (user_id, now - self.OPEN_WINDOW_SECONDS),
            ).fetchall()
        return [
            OpenFlow(flow_id=flow_id, seen_at=seen_at, on_screen=bool(on_screen))
            for flow_id, seen_at, on_screen in rows
        ]

    def request_navigation(self, user_id: str, page: str, flow_id: str | None = None) -> NavigationRequest:
        """Ask this user's browser to open a page; the first tab in view that polls takes it."""
        now = time.time()
        request = NavigationRequest(
            id=str(uuid4()), page=page, flow_id=flow_id, expires_at=now + self.NAVIGATION_TTL_SECONDS, outcome=None
        )
        with self._lock:
            # Ended requests stay one more TTL so the agent can still read how they ended.
            self._conn.execute(
                "DELETE FROM navigation_requests WHERE expires_at < ?", (now - self.NAVIGATION_TTL_SECONDS,)
            )
            self._conn.execute(
                "INSERT INTO navigation_requests (id, user_id, page, flow_id, created_at, expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (request.id, user_id, page, flow_id, now, request.expires_at),
            )
        return request

    def pending_navigation(self, user_id: str) -> list[NavigationRequest]:
        """Return this user's requests no tab has taken yet, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, page, flow_id, expires_at, outcome FROM navigation_requests"
                " WHERE user_id = ? AND outcome IS NULL AND expires_at >= ?"
                " ORDER BY created_at ASC, rowid ASC",
                (user_id, time.time()),
            ).fetchall()
        return [NavigationRequest(*row) for row in rows]

    def get_navigation(self, user_id: str, request_id: str) -> NavigationRequest | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, page, flow_id, expires_at, outcome FROM navigation_requests WHERE id = ? AND user_id = ?",
                (request_id, user_id),
            ).fetchone()
        return NavigationRequest(*row) if row else None

    def claim_navigation(self, user_id: str, request_id: str, outcome: str) -> NavigationRequest | None:
        """Record how a tab handled the request; only the first tab, before it expires, gets it."""
        with self._lock:
            claimed = self._conn.execute(
                "UPDATE navigation_requests SET outcome = ?"
                " WHERE id = ? AND user_id = ? AND outcome IS NULL AND expires_at >= ?",
                (outcome, request_id, user_id, time.time()),
            ).rowcount
        return self.get_navigation(user_id, request_id) if claimed else None

    async def teardown(self) -> None:
        with self._lock:
            self._conn.close()
