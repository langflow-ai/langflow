"""Plugin route discovery and registration with conflict protection.

Plugins register via the ``langflow.plugins`` entry-point group. They receive
a wrapper so they cannot overwrite or shadow existing Langflow routes.
"""

import functools
import inspect
from collections.abc import Awaitable, Callable, Iterable, Iterator
from importlib.metadata import entry_points
from typing import Any

from fastapi import FastAPI
from lfx.extension import filter_component_entry_points
from lfx.log.logger import logger

# Enterprise lifespan hook registry. Plugins register startup/shutdown callables
# at app-construction time (plugin registration runs before the lifespan
# starts); the lifespan awaits "startup" hooks after all services are
# initialized, right before it yields, and "shutdown" hooks first on teardown.
# Hooks are best-effort: a failing hook is logged and never blocks OSS startup
# or shutdown.
_enterprise_lifespan_hooks: dict[str, list[Callable[[], Awaitable[None]]]] = {
    "startup": [],
    "shutdown": [],
}


async def _run_enterprise_lifespan_hooks(phase: str) -> None:
    """Run registered enterprise lifecycle hooks and isolate failures between hooks."""
    for hook in list(_enterprise_lifespan_hooks.get(phase, [])):
        try:
            await hook()
        except Exception as e:  # noqa: BLE001
            hook_name = getattr(hook, "__name__", getattr(hook, "__qualname__", type(hook).__name__))
            await logger.awarning(f"Enterprise lifespan {phase} hook {hook_name} failed: {e}")


def _iter_route_keys(routes: Iterable[Any], prefix: str = "") -> Iterator[tuple[str, str]]:
    """Yield ``(path, method)`` for every concrete route reachable from ``routes``.

    FastAPI >=0.137 includes sub-routers lazily: ``include_router`` stores an
    internal ``_IncludedRouter`` wrapper instead of copying the child
    ``APIRoute`` objects onto the parent. Descend through that wrapper (via its
    public ``original_router`` / ``include_context``) so route discovery sees the
    routes the app will actually serve, on both eager (<=0.136) and lazy
    (>=0.137) FastAPI. ``HEAD`` is skipped (it usually mirrors ``GET``); mounts
    are reported as ``(path, "*")``.
    """
    for route in routes:
        original_router = getattr(route, "original_router", None)
        if original_router is not None:
            include_context = getattr(route, "include_context", None)
            include_prefix = getattr(include_context, "prefix", "") or ""
            yield from _iter_route_keys(original_router.routes, prefix + include_prefix)
            continue
        path = getattr(route, "path", None)
        if path is None:
            continue
        full_path = prefix + path
        methods = getattr(route, "methods", None)
        if methods is not None:
            for method in methods:
                if method != "HEAD":  # often same as GET
                    yield (full_path, method)
        elif hasattr(route, "path_regex"):
            # Mount or similar: reserve path for all methods
            yield (full_path, "*")


def _get_route_keys(app: FastAPI) -> set[tuple[str, str]]:
    """Collect (path, method) for all routes already on the app.

    Used to build the reserved set before loading plugins so that plugin
    routes cannot overwrite or shadow existing Langflow routes.
    """
    return set(_iter_route_keys(app.router.routes))


class RouteConflictError(ValueError):
    """A plugin tried to register a path+method Langflow already serves.

    Distinct from any other ``ValueError`` a plugin's ``register()`` may raise
    (a bad configuration, say): only a genuine conflict should be reported to
    operators as one.
    """


class _PluginAppWrapper:
    """Wrapper around the real FastAPI app that only allows adding routes.

    - Rejects adding a route if (path, method) is already reserved (no shadowing).
    - Does not expose router/routes so plugins cannot remove or reorder routes.
    """

    def __init__(self, app: FastAPI, reserved: set[tuple[str, str]]) -> None:
        self._app = app
        self._reserved = set(reserved)

    def _check_and_reserve(self, path: str, methods: set[str]) -> None:
        for method in methods:
            if method == "HEAD":
                continue
            key = (path, method)
            if key in self._reserved:
                msg = f"Plugin route conflicts with existing route: {path} [{method}]"
                raise RouteConflictError(msg)
            self._reserved.add(key)

    def include_router(self, router, prefix: str = "", **kwargs) -> None:
        # Effective prefix: include_router(prefix=) + router's own prefix (e.g. APIRouter(prefix="/sso"))
        router_prefix = getattr(router, "prefix", "") or ""
        base = (prefix or "") + router_prefix

        for route in router.routes:
            if hasattr(route, "path") and hasattr(route, "methods"):
                full_path = base + route.path
                self._check_and_reserve(full_path, set(route.methods))
            elif hasattr(route, "path"):
                full_path = base + route.path
                self._check_and_reserve(full_path, {"*"})
        self._app.include_router(router, prefix=prefix, **kwargs)

    def get(self, path: str, **kwargs):
        self._check_and_reserve(path, {"GET"})
        return self._app.get(path, **kwargs)

    def post(self, path: str, **kwargs):
        self._check_and_reserve(path, {"POST"})
        return self._app.post(path, **kwargs)

    def put(self, path: str, **kwargs):
        self._check_and_reserve(path, {"PUT"})
        return self._app.put(path, **kwargs)

    def delete(self, path: str, **kwargs):
        self._check_and_reserve(path, {"DELETE"})
        return self._app.delete(path, **kwargs)

    def patch(self, path: str, **kwargs):
        self._check_and_reserve(path, {"PATCH"})
        return self._app.patch(path, **kwargs)

    def on_event(self, event_type: str) -> Callable[[Callable[[], Any]], Callable[[], Any]]:
        if event_type not in _enterprise_lifespan_hooks:
            msg = f"Unsupported event type: {event_type!r}. Expected 'startup' or 'shutdown'."
            raise ValueError(msg)

        def decorator(func: Callable[[], Any]) -> Callable[[], Any]:
            if inspect.iscoroutinefunction(func):
                _enterprise_lifespan_hooks[event_type].append(func)
            else:

                @functools.wraps(func)
                async def _async_wrapper() -> None:
                    result = func()
                    if inspect.isawaitable(result):
                        await result

                _enterprise_lifespan_hooks[event_type].append(_async_wrapper)
            return func

        return decorator

    # Expose other delegates plugins might need (no route mutation)
    @property
    def openapi(self):
        return self._app.openapi

    def add_api_route(self, path: str, endpoint, **kwargs):
        methods = kwargs.get("methods", ["GET"])
        self._check_and_reserve(path, set(methods))
        return self._app.add_api_route(path, endpoint, **kwargs)

    def add_middleware(self, middleware_class, **kwargs):
        """Allow plugins to register ASGI middleware on the host app."""
        self._app.add_middleware(middleware_class, **kwargs)


def _snapshot_registration(app: FastAPI, wrapper: _PluginAppWrapper) -> tuple[int, set[tuple[str, str]]]:
    """Capture enough state to undo one plugin's route registrations.

    Deliberately module-level rather than a wrapper method: the wrapper is
    handed to plugins, and a plugin able to roll back to an arbitrary snapshot
    could delete Langflow's own routes.
    """
    return len(app.router.routes), set(wrapper._reserved)  # noqa: SLF001


def _rollback_registration(
    app: FastAPI,
    wrapper: _PluginAppWrapper,
    snapshot: tuple[int, set[tuple[str, str]]],
) -> int:
    """Undo the routes one failed plugin mounted; return how many were removed.

    A plugin registering several routes can mount some before a later one
    conflicts, which left it half-live: reported as failed while part of its
    surface answered requests. For an authorization plugin in particular, a
    partial route set is worse than none — the app looks functional.

    Only routes are undone. A plugin that installed a lifespan hook, middleware,
    or a dependency override before failing keeps those; FastAPI offers no
    supported way to withdraw them. Plugins should therefore register routes
    before taking any other effect.
    """
    route_count, reserved = snapshot
    removed = len(app.router.routes) - route_count
    if removed > 0:
        del app.router.routes[route_count:]
        # The cached schema, if anything has built one, now describes routes
        # that no longer exist.
        app.openapi_schema = None
    wrapper._reserved = reserved  # noqa: SLF001
    return max(0, removed)


def load_plugin_routes(app: FastAPI) -> None:
    """Discover and register additional routers from authorization plugins.

    Plugins register themselves via the ``langflow.plugins`` entry-point group.
    Each entry point must expose a callable with the signature::

        def register(app: FastAPI) -> None: ...

    """
    reserved = _get_route_keys(app)
    wrapper = _PluginAppWrapper(app, reserved)

    raw_eps = list(entry_points(group="langflow.plugins"))
    # Manifest-first precedence: if a distribution ships an
    # extension manifest, its COMPONENT-typed entry-points are skipped here;
    # the Extension System loader registers those components via the
    # manifest. Non-component entry-points (route registrars like the ones
    # this loader expects) on the same distribution still load normally.
    kept_eps, skipped_eps = filter_component_entry_points(raw_eps)
    for skipped in skipped_eps:
        logger.info(
            "Skipping component entry-point '%s' (manifest-first precedence; loaded via extension instead)",
            skipped.name,
        )
    for ep in sorted(kept_eps, key=lambda e: e.name):
        try:
            plugin_register = ep.load()
        except Exception:  # noqa: BLE001
            logger.error(
                "Failed to load plugin entry point '%s' (broken import or missing dependency)",
                ep.name,
                exc_info=True,
            )
            continue

        # Registration is all-or-nothing, so both messages below can state
        # plainly that the plugin contributed nothing.
        snapshot = _snapshot_registration(app, wrapper)
        try:
            plugin_register(wrapper)
            logger.info(f"Loaded plugin: {ep.name}")
        except RouteConflictError as e:
            rolled_back = _rollback_registration(app, wrapper, snapshot)
            logger.warning(
                "Plugin '%s' rejected (route conflict); %d route(s) rolled back, none are available: %s",
                ep.name,
                rolled_back,
                e,
                exc_info=True,
            )
        except Exception:  # noqa: BLE001
            # Anything else -- a bad plugin config, a failed import inside
            # register() -- is a registration failure, not a route conflict.
            # Reporting every ValueError as a conflict sent operators looking
            # for a duplicate path when the real cause was elsewhere.
            rolled_back = _rollback_registration(app, wrapper, snapshot)
            logger.error(
                "Plugin '%s' failed during registration; %d route(s) rolled back, none are available",
                ep.name,
                rolled_back,
                exc_info=True,
            )
