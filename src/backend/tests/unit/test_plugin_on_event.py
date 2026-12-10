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
from langflow.plugin_routes import _get_route_keys, _PluginAppWrapper, load_plugin_routes, plugin_lifespan_hooks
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
    await asyncio.wait_for(plugin_lifespan_hooks(app, "startup")[0](), timeout=1)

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
