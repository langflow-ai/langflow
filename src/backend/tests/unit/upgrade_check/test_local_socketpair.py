"""An event loop's local socket pair is not a network call; every other connect stays refused.

Windows has no native ``socketpair``, so ``socket.socketpair`` is ``socket._fallback_socketpair``
there: it connects a socket to a listener it just opened on the loopback address. Every asyncio
event loop opens one for its self-pipe, so on Windows component discovery used to fail as soon as
the component loader started an event loop. These tests install the fallback on any platform to
reproduce that path.
"""

from __future__ import annotations

import asyncio
import socket
import sys
from types import SimpleNamespace

import pytest
from langflow.upgrade_check import engine

pytestmark = pytest.mark.skipif(
    not hasattr(socket, "_fallback_socketpair"), reason="this Python has no pure-Python socketpair fallback"
)


@pytest.fixture
def windows_socketpair(monkeypatch):
    monkeypatch.setattr(socket, "socketpair", socket._fallback_socketpair)


def test_discovery_allows_an_event_loop_socket_pair(windows_socketpair):  # noqa: ARG001
    def discover():
        asyncio.new_event_loop().close()
        asyncio.run(asyncio.sleep(0))
        return {"custom": {"Fixture": {}}}

    assert engine.discover_offline(discover, timeout_seconds=30) == {"custom": {"Fixture": {}}}
    assert engine._refused_calls == []


def test_discovery_still_refuses_other_loopback_connects(windows_socketpair):  # noqa: ARG001
    def discover():
        asyncio.new_event_loop().close()
        sys.audit("socket.connect", None, ("127.0.0.1", 9))
        return {}

    with pytest.raises(engine.ComponentDiscoveryError, match="refused network"):
        engine.discover_offline(discover, timeout_seconds=30)
    assert engine._refused_calls == ["socket.connect ('127.0.0.1', 9)"]


def test_dry_run_allows_a_component_that_starts_an_event_loop(monkeypatch, windows_socketpair):  # noqa: ARG001
    def build(_component, **_kwargs):
        asyncio.new_event_loop().close()
        return {}, object()

    async def rebuild(_instance, _built, saved, **_kwargs):
        return saved

    monkeypatch.setattr(engine, "build_custom_component_template", build)
    monkeypatch.setattr(engine, "update_rebuilt_node", rebuild)
    engine._install_network_guard()
    outcome, failure = engine._dry_run({"template": {"code": {"value": ""}}}, {}, None)

    assert failure is None
    assert outcome.node == {}
    assert engine._refused_calls == []


@pytest.mark.parametrize(
    ("caller", "address", "allowed"),
    [
        ("fallback", ("127.0.0.1", 50000), True),
        ("fallback", ("::1", 50000, 0, 0), True),
        ("fallback", ("10.0.0.1", 50000), False),
        ("fallback", ("localhost", 50000), False),
        ("fallback", "/synthetic/unused", False),
        ("foreign_globals", ("127.0.0.1", 50000), False),
        ("other_code", ("127.0.0.1", 50000), False),
    ],
)
def test_only_the_socketpair_loopback_connect_is_local(caller, address, allowed):
    code = socket._fallback_socketpair.__code__
    namespace = vars(socket)
    if caller == "foreign_globals":
        namespace = {**namespace}
    elif caller == "other_code":
        code = test_only_the_socketpair_loopback_connect_is_local.__code__
    frame = SimpleNamespace(f_code=code, f_globals=namespace)

    assert engine._is_local_socketpair(frame, address) is allowed
