"""Regression tests: ThreadingInMemoryCache must never unpickle stored bytes (H1-3982189)."""

import pickle
import time
import weakref
from collections import OrderedDict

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


def test_write_succeeds_when_another_thread_reorders_the_cache():
    """Callers can pass a lock per key, so a read may move an entry while a write looks for expired ones."""

    class _ReorderedWhileIterating(OrderedDict):
        def __iter__(self):
            keys = super().__iter__()
            self.move_to_end("read")
            return keys

    cache = ThreadingInMemoryCache(expiration_time=60)
    cache._cache = _ReorderedWhileIterating()
    cache._cache["read"] = {"value": "value", "time": 0}
    cache._cache["other"] = {"value": "value", "time": 0}

    cache.set("new", "value")

    assert cache.get("new") == "value"
