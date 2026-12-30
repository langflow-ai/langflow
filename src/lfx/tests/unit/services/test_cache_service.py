"""Regression tests: ThreadingInMemoryCache must never unpickle stored bytes (H1-3982189)."""

import pickle
import threading
import time
import weakref
from collections import OrderedDict

import pytest
from lfx.services.cache.service import ThreadingInMemoryCache

_MARKERS: list[str] = []


def _gadget_side_effect(marker: str) -> str:
    """Module-level callable used as a pickle reduce gadget in the test below."""
    _MARKERS.append(marker)
    return marker


class _Gadget:
    """A picklable object whose deserialization would run _gadget_side_effect."""

    def __init__(self, marker: str) -> None:
        self.marker = marker

    def __reduce__(self):
        return (_gadget_side_effect, (self.marker,))


class TestThreadingInMemoryCacheDeserialization:
    def test_bytes_value_is_returned_as_is_without_unpickling(self):
        _MARKERS.clear()
        cache = ThreadingInMemoryCache()
        payload = pickle.dumps(_Gadget("gadget-ran"))
        cache.set("k", payload)

        result = cache.get("k")

        assert result == payload  # raw bytes returned, never unpickled
        assert _MARKERS == []  # reduce gadget never executed

    def test_normal_values_round_trip(self):
        cache = ThreadingInMemoryCache()
        cache.set("k", {"a": [1, 2]})
        assert cache.get("k") == {"a": [1, 2]}


def test_expired_entry_is_released_when_another_key_is_written(monkeypatch):
    """An entry nobody reads again must not stay in memory for the life of the process."""

    class _Payload:
        pass

    now = 1_000_000.0
    monkeypatch.setattr(time, "time", lambda: now)
    cache = ThreadingInMemoryCache(expiration_time=60)
    payload = _Payload()
    released = weakref.ref(payload)
    cache.set("abandoned", payload)
    del payload

    now += 60
    cache.set("other", "value")

    assert released() is None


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
