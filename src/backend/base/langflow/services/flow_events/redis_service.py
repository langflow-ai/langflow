from __future__ import annotations

import json
import math
import time
from typing import cast
from uuid import uuid4

import redis
from redis.exceptions import WatchError

from langflow.services.flow_events.service import (
    BaseFlowEventsService,
    FinishedWork,
    FlowEvent,
    NavigationRequest,
    OpenFlow,
)

_PREFIX = "langflow:flow_events"
# Bounds a call when Redis stalls; the routes run these calls in a worker thread.
_SOCKET_TIMEOUT_SECONDS = 5.0


def _ms(seconds: float) -> int:
    return max(math.ceil(seconds * 1000), 1)


def _event_member(seq: int, flow_id: str, ts: float, event_type: str, summary: str) -> str:
    # The zero-padded sequence keeps events written in the same instant in write order.
    return f"{seq:020d}|{json.dumps([flow_id, ts, event_type, summary])}"


def _decode_event(member: str) -> tuple[str, float, str, str]:
    flow_id, ts, event_type, summary = json.loads(member.split("|", 1)[1])
    return flow_id, ts, event_type, summary


class RedisFlowEventsService(BaseFlowEventsService):
    """Flow events in Redis, so every replica that shares the Redis sees the same open flows and requests.

    Each key expires on its own, and every read also filters by time, so a record is gone for
    readers as soon as its window ends even before Redis drops the key.
    """

    def __init__(self, client: redis.Redis) -> None:
        super().__init__()
        self._redis = client

    @classmethod
    def connect(cls, *, url: str | None, host: str, port: int, db: int) -> RedisFlowEventsService:
        if url:
            client = redis.Redis.from_url(
                url,
                decode_responses=True,
                socket_timeout=_SOCKET_TIMEOUT_SECONDS,
                socket_connect_timeout=_SOCKET_TIMEOUT_SECONDS,
            )
        else:
            client = redis.Redis(
                host=host,
                port=port,
                db=db,
                decode_responses=True,
                socket_timeout=_SOCKET_TIMEOUT_SECONDS,
                socket_connect_timeout=_SOCKET_TIMEOUT_SECONDS,
            )
        return cls(client)

    @staticmethod
    def _key(*parts: str) -> str:
        return ":".join((_PREFIX, *parts))

    # redis-py types its client for sync and async use; this client is sync and decodes to str.
    def _range(self, key: str, low: float) -> list[str]:
        return cast("list[str]", self._redis.zrangebyscore(key, low, "+inf"))

    def _hash(self, key: str) -> dict[str, str]:
        return cast("dict[str, str]", self._redis.hgetall(key))

    def append(self, flow_id: str, event_type: str, summary: str = "", user_id: str | None = None) -> FlowEvent:
        self._check_event_type(event_type)
        now = time.time()
        member = _event_member(cast("int", self._redis.incr(self._key("seq"))), flow_id, now, event_type, summary)
        keys = [self._key("flow", flow_id)]
        if user_id:
            keys.append(self._key("user", user_id, "events"))
        pipe = self._redis.pipeline()
        for key in keys:
            pipe.zadd(key, {member: now})
            pipe.zremrangebyscore(key, "-inf", f"({now - self.TTL_SECONDS}")
            pipe.zremrangebyrank(key, 0, -(self.MAX_EVENTS_PER_FLOW + 1))
            pipe.pexpire(key, _ms(self.TTL_SECONDS))
        pipe.execute()
        return FlowEvent(type=event_type, timestamp=now, summary=summary)

    def _recent_events(self, key: str, now: float) -> list[tuple[str, float, str, str]]:
        return [_decode_event(m) for m in self._range(key, now - self.TTL_SECONDS)]

    def get_since(self, flow_id: str, since: float) -> tuple[list[FlowEvent], bool]:
        now = time.time()
        events = [
            FlowEvent(type=event_type, timestamp=ts, summary=summary)
            for _, ts, event_type, summary in self._recent_events(self._key("flow", flow_id), now)
        ]
        return self._settle(events, since, now)

    def finished_since(self, user_id: str, since: float) -> tuple[list[FinishedWork], float]:
        now = time.time()
        rows = [
            (flow_id, ts, event_type)
            for flow_id, ts, event_type, _ in self._recent_events(self._key("user", user_id, "events"), now)
        ]
        return self._finished(rows, since, now)

    def mark_viewed(self, user_id: str, flow_id: str, *, on_screen: bool) -> None:
        now = time.time()
        view = (user_id, flow_id)
        if self._view_is_fresh(view, now, on_screen=on_screen):
            return
        key = self._key("user", user_id, "viewers")
        pipe = self._redis.pipeline()
        pipe.hset(key, flow_id, json.dumps([now, on_screen]))
        pipe.pexpire(key, _ms(self.TTL_SECONDS))
        pipe.execute()
        self._remember_view(view, now, on_screen=on_screen)

    def open_flows(self, user_id: str) -> list[OpenFlow]:
        now = time.time()
        key = self._key("user", user_id, "viewers")
        open_now, stale = [], []
        for flow_id, value in self._hash(key).items():
            seen_at, on_screen = json.loads(value)
            if seen_at < now - self.TTL_SECONDS:
                stale.append(flow_id)
            elif seen_at >= now - self.OPEN_WINDOW_SECONDS:
                open_now.append(OpenFlow(flow_id=flow_id, seen_at=seen_at, on_screen=bool(on_screen)))
        if stale:
            self._redis.hdel(key, *stale)
        return sorted(open_now, key=lambda flow: (not flow.on_screen, -flow.seen_at))

    def request_navigation(self, user_id: str, page: str, flow_id: str | None = None) -> NavigationRequest:
        now = time.time()
        request = NavigationRequest(
            id=str(uuid4()), page=page, flow_id=flow_id, expires_at=now + self.NAVIGATION_TTL_SECONDS, outcome=None
        )
        # Ended requests stay one more TTL so the agent can still read how they ended.
        keep = 2 * self.NAVIGATION_TTL_SECONDS
        record = self._key("navigation", request.id)
        index = self._key("user", user_id, "navigation")
        pipe = self._redis.pipeline()
        pipe.hset(
            record,
            mapping={
                "user_id": user_id,
                "page": page,
                "flow_id": flow_id or "",
                "created_at": now,
                "expires_at": request.expires_at,
            },
        )
        pipe.pexpire(record, _ms(keep))
        pipe.zadd(index, {request.id: now})
        pipe.zremrangebyscore(index, "-inf", f"({now - keep}")
        pipe.pexpire(index, _ms(keep))
        pipe.execute()
        return request

    def _navigation(self, data: dict[str, str], request_id: str, user_id: str, now: float) -> NavigationRequest | None:
        if not data or data.get("user_id") != user_id:
            return None
        expires_at = float(data["expires_at"])
        if now > expires_at + self.NAVIGATION_TTL_SECONDS:
            return None
        return NavigationRequest(
            id=request_id,
            page=data["page"],
            flow_id=data["flow_id"] or None,
            expires_at=expires_at,
            outcome=data.get("outcome"),
        )

    def pending_navigation(self, user_id: str) -> list[NavigationRequest]:
        now = time.time()
        index = self._key("user", user_id, "navigation")
        ids = self._range(index, now - 2 * self.NAVIGATION_TTL_SECONDS)
        pipe = self._redis.pipeline()
        for request_id in ids:
            pipe.hgetall(self._key("navigation", request_id))
        requests = [
            self._navigation(data, request_id, user_id, now)
            for request_id, data in zip(ids, cast("list[dict[str, str]]", pipe.execute()), strict=True)
        ]
        return [r for r in requests if r is not None and r.outcome is None and r.expires_at >= now]

    def get_navigation(self, user_id: str, request_id: str) -> NavigationRequest | None:
        data = self._hash(self._key("navigation", request_id))
        return self._navigation(data, request_id, user_id, time.time())

    def claim_navigation(self, user_id: str, request_id: str, outcome: str) -> NavigationRequest | None:
        record = self._key("navigation", request_id)
        with self._redis.pipeline() as pipe:
            try:
                # WATCH makes the claim fail if another tab claims, or the record expires, first.
                pipe.watch(record)
                now = time.time()
                request = self._navigation(cast("dict[str, str]", pipe.hgetall(record)), request_id, user_id, now)
                if request is None or request.outcome is not None or now > request.expires_at:
                    return None
                pipe.multi()
                pipe.hset(record, "outcome", outcome)
                pipe.execute()
            except WatchError:
                return None
        return self.get_navigation(user_id, request_id)

    async def teardown(self) -> None:
        self._redis.close()
