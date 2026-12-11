"""A plugin's ``on_event`` handlers run with Langflow's lifespan.

Langflow builds its app with its own lifespan, and FastAPI never calls ``app.on_event`` handlers
on such an app, so the plugin wrapper keeps them on the app and the lifespan runs them.
"""

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from langflow.main import _enterprise_lifespan_hooks, _run_enterprise_lifespan_hooks, create_app
from langflow.plugin_routes import (
    PluginStartupError,
    _get_route_keys,
    _PluginAppWrapper,
    load_plugin_routes,
    plugin_lifespan_hooks,
)
from sqlmodel import select


def _plugin(name: str, register) -> MagicMock:
    entry_point = MagicMock()
    entry_point.name = name
    entry_point.load.return_value = register
    return entry_point


@pytest.fixture
def plugin_startup_calls():
    calls: list[str] = []

    def register(app):
        @app.on_event("startup")
        async def started():
            from langflow.services.deps import session_scope

            async with session_scope() as session:
                await session.exec(select(1))
            calls.append("startup")

    with patch("langflow.plugin_routes.entry_points", return_value=[_plugin("events", register)]):
        yield calls


async def test_a_plugin_startup_handler_runs_once_services_are_up(plugin_startup_calls, client):  # noqa: ARG001
    assert plugin_startup_calls == ["startup"]


@pytest.fixture
def late_shutdown_handler():
    """A plugin that keeps its wrapper; the test registers a shutdown handler after startup."""
    plugin: dict = {"calls": []}

    def register(app):
        plugin["app"] = app

    with patch("langflow.plugin_routes.entry_points", return_value=[_plugin("events", register)]):
        yield plugin
    # Teardown runs after the client fixture shut the app down.
    assert plugin["calls"] == ["shutdown"]


async def test_a_shutdown_handler_registered_after_startup_still_runs(late_shutdown_handler, client):  # noqa: ARG001
    @late_shutdown_handler["app"].on_event("shutdown")
    async def stopped():
        late_shutdown_handler["calls"].append("shutdown")


@pytest.fixture
def plugin_warnings(monkeypatch) -> list[tuple[str, dict]]:
    """The warnings the plugin runners log, as ``(message, keyword arguments)``."""
    warnings: list[tuple[str, dict]] = []

    class Recorder:
        async def awarning(self, message: str, **kwargs) -> None:
            warnings.append((message, kwargs))

    monkeypatch.setattr("langflow.plugin_routes.logger", Recorder())
    return warnings


def _app_with_handlers(phase: str, *handlers) -> FastAPI:
    app = FastAPI()
    wrapper = _PluginAppWrapper(app, set())
    wrapper._plugin_name = "sso"
    for handler in handlers:
        wrapper.on_event(phase)(handler)
    return app


async def test_a_failing_plugin_startup_handler_stops_langflow_from_starting():
    calls: list[str] = []

    async def connect_idp():
        msg = "identity provider unreachable"
        raise RuntimeError(msg)

    async def later():
        calls.append("later")

    app = _app_with_handlers("startup", connect_idp, later)

    with pytest.raises(PluginStartupError) as raised:
        await _run_enterprise_lifespan_hooks("startup", plugin_lifespan_hooks(app, "startup"))

    # Startup errors reach telemetry, so the plugin's own text stays in the chained cause only.
    assert str(raised.value) == "Plugin sso startup handler connect_idp failed with RuntimeError"
    assert str(raised.value.__cause__) == "identity provider unreachable"
    assert calls == []


def _broken_sync():
    msg = "webhook rejected"
    raise RuntimeError(msg)


async def _broken_async():
    _broken_sync()


@pytest.mark.parametrize("broken", [_broken_async, _broken_sync], ids=["async", "sync"])
async def test_a_failing_shutdown_handler_is_logged_with_its_plugin_and_the_next_one_runs(broken, plugin_warnings):
    calls: list[str] = []

    async def ok():
        calls.append("ok")

    app = _app_with_handlers("shutdown", broken, ok)

    await _run_enterprise_lifespan_hooks("shutdown", plugin_lifespan_hooks(app, "shutdown"))

    assert calls == ["ok"]
    [(message, kwargs)] = plugin_warnings
    assert message == f"Plugin sso shutdown handler {broken.__name__} failed: webhook rejected"
    # The exception itself: the async logger formats in a worker thread, where exc_info=True finds none.
    assert isinstance(kwargs["exc_info"], RuntimeError)


async def test_a_shutdown_handler_that_never_returns_is_cut_off(monkeypatch, plugin_warnings):
    monkeypatch.setattr("langflow.plugin_routes.PLUGIN_SHUTDOWN_TIMEOUT_SECONDS", 0.05)
    calls: list[str] = []

    async def hangs():
        await asyncio.Event().wait()

    async def ok():
        calls.append("ok")

    app = _app_with_handlers("shutdown", hangs, ok)

    await asyncio.wait_for(
        _run_enterprise_lifespan_hooks("shutdown", plugin_lifespan_hooks(app, "shutdown")), timeout=5
    )

    assert calls == ["ok"]
    assert [message for message, _ in plugin_warnings] == [
        "Plugin sso shutdown handler hangs timed out after 0.05 seconds"
    ]


async def test_a_shutdown_handler_that_suppresses_cancellation_is_left_behind(monkeypatch, plugin_warnings):
    monkeypatch.setattr("langflow.plugin_routes.PLUGIN_SHUTDOWN_TIMEOUT_SECONDS", 0.05)
    calls: list[str] = []
    release = asyncio.Event()

    async def stubborn():
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue

    async def ok():
        calls.append("ok")

    app = _app_with_handlers("shutdown", stubborn, ok)
    try:
        await asyncio.wait_for(
            _run_enterprise_lifespan_hooks("shutdown", plugin_lifespan_hooks(app, "shutdown")), timeout=5
        )
        assert calls == ["ok"]
        assert [message for message, _ in plugin_warnings] == [
            "Plugin sso shutdown handler stubborn timed out after 0.05 seconds"
        ]
    finally:
        release.set()


async def test_a_shutdown_handler_that_cancels_itself_is_logged_and_the_next_one_runs(plugin_warnings):
    calls: list[str] = []

    async def gives_up():
        raise asyncio.CancelledError

    async def ok():
        calls.append("ok")

    app = _app_with_handlers("shutdown", gives_up, ok)

    await _run_enterprise_lifespan_hooks("shutdown", plugin_lifespan_hooks(app, "shutdown"))

    assert calls == ["ok"]
    assert [message for message, _ in plugin_warnings] == ["Plugin sso shutdown handler gives_up was cancelled"]


async def test_a_plugin_shutdown_handler_runs_with_the_shutdown_hooks():
    calls: list[str] = []
    app = FastAPI()
    wrapper = _PluginAppWrapper(app, set())

    @wrapper.on_event("shutdown")
    async def stopped():
        calls.append("shutdown")

    await _run_enterprise_lifespan_hooks("shutdown", plugin_lifespan_hooks(app, "shutdown"))

    assert calls == ["shutdown"]


async def test_a_sync_handler_runs_without_awaiting_what_it_returns():
    calls: list[str] = []
    app = FastAPI()
    wrapper = _PluginAppWrapper(app, set())

    def started():
        calls.append("sync startup")
        # FastAPI ignores a sync handler's result; awaiting this future would never return.
        return asyncio.get_running_loop().create_future()

    # FastAPI returns the handler, so plugin code keeps its name.
    assert wrapper.on_event("startup")(started) is started
    await asyncio.wait_for(plugin_lifespan_hooks(app, "startup")[0].run(), timeout=1)

    assert calls == ["sync startup"]


async def test_plugin_handlers_start_after_and_stop_before_the_enterprise_hooks():
    calls: list[str] = []
    app = FastAPI()
    wrapper = _PluginAppWrapper(app, set())

    async def enterprise():
        calls.append("enterprise")

    @wrapper.on_event("startup")
    async def plugin_started():
        calls.append("plugin")

    @wrapper.on_event("shutdown")
    async def plugin_stopped():
        calls.append("plugin")

    saved = {phase: list(hooks) for phase, hooks in _enterprise_lifespan_hooks.items()}
    try:
        _enterprise_lifespan_hooks["startup"].append(enterprise)
        _enterprise_lifespan_hooks["shutdown"].append(enterprise)
        await _run_enterprise_lifespan_hooks("startup", plugin_lifespan_hooks(app, "startup"))
        await _run_enterprise_lifespan_hooks("shutdown", plugin_lifespan_hooks(app, "shutdown"))
    finally:
        for phase, hooks in saved.items():
            _enterprise_lifespan_hooks[phase][:] = hooks

    assert calls == ["enterprise", "plugin", "plugin", "enterprise"]


async def test_a_plugin_shutdown_handler_is_skipped_when_startup_failed_first(monkeypatch, tmp_path):
    calls: list[str] = []

    def register(app):
        @app.on_event("shutdown")
        async def stopped():
            calls.append("shutdown")

    async def failing_services(**_kwargs):
        msg = "database unavailable"
        raise RuntimeError(msg)

    monkeypatch.setenv("LANGFLOW_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("LANGFLOW_DATABASE_URL", f"sqlite:///{tmp_path / 'lf.db'}")
    monkeypatch.setattr("langflow.main.initialize_services", failing_services)
    with patch("langflow.plugin_routes.entry_points", return_value=[_plugin("events", register)]):
        app = create_app()
    with pytest.raises(RuntimeError, match="database unavailable"):
        async with LifespanManager(app, startup_timeout=60):
            pass

    assert calls == []


def test_each_app_runs_only_the_handlers_registered_on_it():
    def register(app):
        @app.on_event("startup")
        async def started():
            return None

    with patch("langflow.plugin_routes.entry_points", return_value=[_plugin("events", register)]):
        first, second = FastAPI(), FastAPI()
        load_plugin_routes(first)
        load_plugin_routes(second)

    assert len(plugin_lifespan_hooks(first, "startup")) == 1
    assert len(plugin_lifespan_hooks(second, "startup")) == 1


def test_handlers_are_named_after_the_plugin_that_registered_them():
    kept: dict = {}

    def register(app):
        kept["app"] = app

        @app.on_event("shutdown")
        async def stopped():
            return None

    app = FastAPI()
    with patch("langflow.plugin_routes.entry_points", return_value=[_plugin("sso", register)]):
        load_plugin_routes(app)

    # Registered after loading, through the wrapper the plugin kept: no plugin is loading now.
    @kept["app"].on_event("shutdown")
    async def late():
        return None

    assert [hook.plugin for hook in plugin_lifespan_hooks(app, "shutdown")] == ["sso", late.__module__]


def test_a_plugin_that_fails_registration_leaves_no_handler():
    def register(app):
        @app.on_event("startup")
        async def started():
            return None

        msg = "bad plugin config"
        raise RuntimeError(msg)

    app = FastAPI()
    with patch("langflow.plugin_routes.entry_points", return_value=[_plugin("broken", register)]):
        load_plugin_routes(app)

    assert plugin_lifespan_hooks(app, "startup") == []


def test_rollback_still_removes_the_routes_when_a_handler_is_already_gone():
    def register(app):
        @app.get("/api/v1/demo-plugin")
        def demo():
            return "demo"

        @app.on_event("startup")
        async def started():
            return None

        app._app.state.plugin_lifespan_hooks["startup"].clear()
        msg = "bad plugin config"
        raise RuntimeError(msg)

    app = FastAPI()
    with patch("langflow.plugin_routes.entry_points", return_value=[_plugin("broken", register)]):
        load_plugin_routes(app)

    assert ("/api/v1/demo-plugin", "GET") not in _get_route_keys(app)


def test_an_unknown_event_type_is_refused_as_fastapi_does():
    wrapper = _PluginAppWrapper(FastAPI(), set())

    with pytest.raises(AssertionError):
        wrapper.on_event("reload")(lambda: None)
