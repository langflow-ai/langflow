"""Expired entries must leave the in-memory caches without anyone reading them again.

An entry used to be dropped only when its own key was read after the expiration time.
A cached graph holds the inputs and outputs of its last run, so every flow that ran once
kept that data in memory until the process restarted.
"""

import time
import weakref

import pytest
from langflow.services.cache.service import AsyncInMemoryCache, ThreadingInMemoryCache
from langflow.services.chat.service import ChatService

EXPIRATION = 60


class _Payload:
    """Stands in for a cached graph. Unlike a dict, it can be weakly referenced."""


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(time, "time", clock)
    return clock


@pytest.fixture(params=[AsyncInMemoryCache, ThreadingInMemoryCache])
def chat_service(request, monkeypatch):
    """The service that flow runs write to, on each in-memory cache type."""
    cache = request.param(expiration_time=EXPIRATION)
    monkeypatch.setattr("langflow.services.chat.service.get_cache_service", lambda: cache)
    return ChatService()


async def _cache_payload(chat_service: ChatService, key: str) -> weakref.ref:
    payload = _Payload()
    await chat_service.set_cache(key, payload)
    return weakref.ref(payload)


async def test_expired_entry_is_released_when_another_key_is_written(chat_service, clock):
    abandoned = await _cache_payload(chat_service, "flow-run-once")

    clock.advance(EXPIRATION)
    await chat_service.set_cache("other-flow", "value")

    assert abandoned() is None


async def test_unexpired_entries_are_kept(chat_service, clock):
    first = await _cache_payload(chat_service, "first")
    second = await _cache_payload(chat_service, "second")

    clock.advance(EXPIRATION - 1)
    await chat_service.set_cache("other-flow", "value")

    assert (await chat_service.get_cache("first"))["result"] is first()
    assert (await chat_service.get_cache("second"))["result"] is second()


async def test_rewriting_an_entry_restarts_its_expiration(chat_service, clock):
    await chat_service.set_cache("busy-flow", "old")
    clock.advance(EXPIRATION - 1)
    await chat_service.set_cache("busy-flow", "new")

    clock.advance(EXPIRATION - 1)
    await chat_service.set_cache("other-flow", "value")

    assert (await chat_service.get_cache("busy-flow"))["result"] == "new"


async def test_read_entry_is_released_once_older_entries_expire(chat_service, clock):
    """A read makes an entry the most recently used, so it can wait behind younger entries."""
    read = await _cache_payload(chat_service, "read")
    clock.advance(EXPIRATION - 1)
    await chat_service.set_cache("younger", "value")
    await chat_service.get_cache("read")

    clock.advance(EXPIRATION)
    await chat_service.set_cache("other-flow", "value")

    assert read() is None


def test_entries_without_expiration_are_kept(clock):
    cache = ThreadingInMemoryCache(expiration_time=None)
    cache.set("k", "value")

    clock.advance(10 * EXPIRATION)
    cache.set("other", "value")

    assert cache.get("k") == "value"
