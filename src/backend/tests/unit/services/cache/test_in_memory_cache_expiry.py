"""Expired entries must leave the in-memory caches without anyone reading them again.

An entry used to be dropped only when its own key was read after the expiration time.
A cached graph holds the inputs and outputs of its last run, so every flow that ran once
kept that data in memory until the process restarted.
"""

import threading
import time
import weakref
from collections import OrderedDict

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


class _OtherThread:
    """Uses the cache from another thread, with a lock of its own, in the middle of an operation of the test."""

    def __init__(self, operation) -> None:
        self._thread = threading.Thread(target=self._run, args=(operation,))
        self.error: Exception | None = None

    def _run(self, operation) -> None:
        try:
            operation()
        except Exception as exc:
            self.error = exc

    def is_current(self) -> bool:
        return threading.current_thread() is self._thread

    def interrupt(self) -> None:
        """Start once, and give it the time to finish unless the cache makes it wait."""
        if self._thread.ident is None:
            self._thread.start()
            self._thread.join(0.2)

    def finish(self) -> None:
        self._thread.join(5)
        assert not self._thread.is_alive()
        assert self.error is None


def test_read_returns_the_value_when_another_thread_cleans_up_meanwhile(monkeypatch):
    """The entry expires after the read has checked it, and a write of another key then removes it."""
    cache = ThreadingInMemoryCache(expiration_time=60)
    monkeypatch.setattr(time, "time", lambda: 0.0)
    cache.set("read", "value")
    writer = _OtherThread(lambda: cache.set("other", "value", lock=threading.Lock()))

    def clock() -> float:
        if writer.is_current():
            return 60.0
        writer.interrupt()
        return 59.0

    monkeypatch.setattr(time, "time", clock)

    assert cache.get("read", lock=threading.Lock()) == "value"
    writer.finish()


@pytest.mark.parametrize("max_size", [None, 2])
def test_write_succeeds_when_another_thread_uses_the_cache_meanwhile(monkeypatch, max_size):
    """A read and a write run while a write is about to remove an expired entry."""
    monkeypatch.setattr(time, "time", lambda: 0.0)
    cache = ThreadingInMemoryCache(max_size=max_size, expiration_time=60)
    cache.set("expired", "value")
    monkeypatch.setattr(time, "time", lambda: 60.0)

    def use_cache() -> None:
        cache.get("expired", lock=threading.Lock())
        cache.set("second", "value", lock=threading.Lock())

    other = _OtherThread(use_cache)

    class _Interrupted(OrderedDict):
        def __delitem__(self, key) -> None:
            if not other.is_current():
                other.interrupt()
            super().__delitem__(key)

    cache._cache = _Interrupted(cache._cache)

    cache.set("first", "value", lock=threading.Lock())
    other.finish()

    assert cache.get("first") == "value"
    assert cache.get("second") == "value"
    assert "expired" not in cache


def test_eviction_succeeds_when_another_thread_empties_the_cache_meanwhile():
    """A full cache evicts its oldest entry, unless another thread has just removed it."""
    cache = ThreadingInMemoryCache(max_size=1, expiration_time=None)
    cache.set("oldest", "value")
    other = _OtherThread(lambda: cache.delete("oldest", lock=threading.Lock()))

    class _Interrupted(OrderedDict):
        def __len__(self) -> int:
            size = super().__len__()
            if not other.is_current():
                other.interrupt()
            return size

    cache._cache = _Interrupted(cache._cache)

    cache.set("new", "value", lock=threading.Lock())
    other.finish()

    assert cache.get("new") == "value"
