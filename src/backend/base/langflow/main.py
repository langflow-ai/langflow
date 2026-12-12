import asyncio
import json
import os
import re
import sys
import tempfile
import warnings
from collections.abc import Awaitable, Callable, Iterable
from contextlib import asynccontextmanager, suppress
from http import HTTPStatus
from inspect import isawaitable
from pathlib import Path
from typing import TYPE_CHECKING, cast
from urllib.parse import urlencode

import anyio
import httpx
import sqlalchemy
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi_pagination import add_pagination
from filelock import FileLock
from lfx.interface.utils import setup_llm_caching
from lfx.log.logger import configure, logger
from lfx.observability import (
    EXECUTION_CLIENT_HEADER,
    execution_client,
    instrument_fastapi_app,
    start_event_loop_lag_monitor,
    stop_event_loop_lag_monitor,
)
from pydantic import PydanticDeprecatedSince20
from pydantic_core import PydanticSerializationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES, GZipMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from langflow.api import log_router
from langflow.api.health_check_router import health_check_router
from langflow.api.router import router
from langflow.api.utils.migration_pause import MigrationPauseMiddleware
from langflow.api.v1 import connections
from langflow.api.v1.audit_reads import VERBATIM_QUERY_PARAMS
from langflow.api.v1.mcp_projects import init_mcp_servers
from langflow.api.validation_errors import request_validation_exception_handler
from langflow.api.warm_graph import is_warm_registry_enabled
from langflow.cli.preflight import PreflightAbortError, ensure_production_preflight
from langflow.initial_setup.setup import (
    copy_profile_pictures,
    create_or_update_starter_projects,
    load_bundles_from_urls,
    load_flows_from_directory,
    sync_flows_from_fs,
)
from langflow.middleware import ContentSizeLimitMiddleware, CookieOriginMiddleware
from langflow.plugin_routes import (
    PluginLifespanHook,
    load_plugin_routes,
    run_plugin_shutdown_hooks,
    run_plugin_startup_hooks,
)
from langflow.services.audit.attribution import AuditRequestContextMiddleware
from langflow.services.audit.represented import AuditIdentityError, UntrustedAuditIdentityError
from langflow.services.creation_hooks import ERROR_CODE_HEADER
from langflow.services.database.models.deployment.exceptions import DeploymentGuardError
from langflow.services.database.service import UnsupportedPostgreSQLVersionError
from langflow.services.deps import (
    get_background_execution_service,
    get_db_service,
    get_queue_service,
    get_service,
    get_settings_service,
    get_telemetry_service,
    session_scope,
)
from langflow.services.schema import ServiceType
from langflow.services.telemetry.opentelemetry import instrument_db_pool
from langflow.services.upgrade_reports.workspace import sweep_run_folders_periodically
from langflow.services.utils import initialize_services, initialize_settings_service, teardown_services
from langflow.utils.frontend import render_frontend_index
from langflow.utils.mcp_cleanup import cleanup_mcp_sessions

if TYPE_CHECKING:
    from lfx.services.mcp_composer.service import MCPComposerService

# Ignore Pydantic deprecation warnings from Langchain
warnings.filterwarnings("ignore", category=PydanticDeprecatedSince20)

# Suppress ResourceWarning from anyio streams (SSE connections)
warnings.filterwarnings("ignore", category=ResourceWarning, message=".*MemoryObjectReceiveStream.*")
warnings.filterwarnings("ignore", category=ResourceWarning, message=".*MemoryObjectSendStream.*")

_tasks: list[asyncio.Task] = []

MAX_PORT = 65535
GZIP_MINIMUM_SIZE = 1000
GZIP_COMPRESS_LEVEL = 6
# application/x-ndjson is deliberately absent: build event streams compress 78-99% and,
# being streamed, bypass GZIP_MINIMUM_SIZE entirely.
GZIP_ALREADY_COMPRESSED_CONTENT_TYPES = (
    "application/octet-stream",
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
)
GZIP_EXCLUDED_CONTENT_TYPES = (*DEFAULT_EXCLUDED_CONTENT_TYPES, *GZIP_ALREADY_COMPRESSED_CONTENT_TYPES)

# Enterprise lifespan hook registry. Enterprise plugins append async callables
# at app-construction time (plugin registration runs before the lifespan
# starts); the lifespan awaits "startup" hooks after all services are
# initialized, right before it yields, and "shutdown" hooks first on teardown.
# Hooks are best-effort: a failing hook is logged and never blocks OSS startup
# or shutdown.
_enterprise_lifespan_hooks: dict[str, list[Callable[[], Awaitable[None]]]] = {
    "startup": [],
    "shutdown": [],
}


async def _run_enterprise_lifespan_hooks(phase: str, app_hooks: Iterable[PluginLifespanHook] = ()) -> None:
    """Run registered enterprise lifecycle hooks and the app's plugin ``on_event`` handlers.

    Plugin handlers start after the enterprise hooks and shut down before them. Enterprise hook
    failures are isolated between hooks; plugin handlers follow ``run_plugin_startup_hooks`` and
    ``run_plugin_shutdown_hooks``.
    """
    if phase == "shutdown":
        await run_plugin_shutdown_hooks(app_hooks)
    for hook in tuple(_enterprise_lifespan_hooks.get(phase, ())):
        try:
            result = hook()
            if isawaitable(result):
                await result
        except Exception as e:  # noqa: BLE001
            hook_name = getattr(hook, "__name__", getattr(hook, "__qualname__", type(hook).__name__))
            await logger.awarning(f"Enterprise lifespan {phase} hook {hook_name} failed: {e}")
    if phase == "startup":
        await run_plugin_startup_hooks(app_hooks)


async def log_exception_to_telemetry(exc: Exception, context: str) -> None:
    """Helper to safely log exceptions to telemetry without raising."""
    try:
        telemetry_service = get_telemetry_service()
        await telemetry_service.log_exception(exc, context)
    except (httpx.HTTPError, asyncio.QueueFull):
        await logger.awarning(f"Failed to log {context} exception to telemetry")


class RequestCancelledMiddleware(BaseHTTPMiddleware):
    def __init__(self, app) -> None:
        """Initialize middleware that tracks client disconnections."""
        super().__init__(app)

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        """Race request handling against a client-disconnection watcher."""
        sentinel = object()

        async def cancel_handler():
            """Wait until the requesting client disconnects."""
            while True:
                if await request.is_disconnected():
                    return sentinel
                await asyncio.sleep(0.1)

        handler_task = asyncio.create_task(call_next(request))
        cancel_task = asyncio.create_task(cancel_handler())

        done, pending = await asyncio.wait([handler_task, cancel_task], return_when=asyncio.FIRST_COMPLETED)

        for task in pending:
            task.cancel()

        if cancel_task in done:
            return Response("Request was cancelled", status_code=499)
        return await handler_task


class JavaScriptMIMETypeMiddleware:
    """Serve ``.js`` paths as ``text/javascript`` and report response serialization failures.

    Pure ASGI: a BaseHTTPMiddleware layer adds task and stream work to every request.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = URL(scope=scope).path
        if "files/" in path or not path.endswith(".js"):
            send_response = send
        else:

            async def send_response(message: Message) -> None:
                if message["type"] == "http.response.start" and message["status"] == HTTPStatus.OK:
                    message["headers"] = list(message.get("headers", []))
                    MutableHeaders(raw=message["headers"])["Content-Type"] = "text/javascript"
                await send(message)

        try:
            await self.app(scope, receive, send_response)
        except PydanticSerializationError as exc:
            message = (
                "Something went wrong while serializing the response. Please share this error on our GitHub repository."
            )
            error_messages = json.dumps([message, str(exc)])
            raise HTTPException(status_code=HTTPStatus.INTERNAL_SERVER_ERROR, detail=error_messages) from exc


async def check_boundary(request: Request, call_next: RequestResponseEndpoint) -> Response:
    """Require a multipart boundary for file-upload requests."""
    content_type = request.headers.get("Content-Type")

    if not content_type or "multipart/form-data" not in content_type or "boundary=" not in content_type:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": "Content-Type header must be 'multipart/form-data' with a boundary parameter."},
        )

    boundary = content_type.split("boundary=")[-1].strip()

    if not re.match(r"^[\w\-]{1,70}$", boundary):
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": "Invalid boundary format"},
        )

    body = await request.body()

    boundary_start = f"--{boundary}".encode()
    # The multipart/form-data spec doesn't require a newline after the boundary, however many clients do
    # implement it that way
    boundary_end = f"--{boundary}--\r\n".encode()
    boundary_end_no_newline = f"--{boundary}--".encode()

    if not body.startswith(boundary_start) or not body.endswith((boundary_end, boundary_end_no_newline)):
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": "Invalid multipart formatting"},
        )

    return await call_next(request)


class RequestContextMiddleware:
    """Per-request scope preparation, in this order (outermost first).

    1. Locale: parse ``Accept-Language`` into ``request.state.locale``. Quality values
       ("fr-FR,fr;q=0.9,en;q=0.8" -> "fr") are handled, zh-Hans stays a full tag, and any
       other locale is reduced to its language code. Unknown values fall back to "en", so
       client headers cannot pollute the per-locale cache.
    2. Query lists: expand comma-separated query values into repeated parameters.
    3. Forwarded prefix: honour ``X-Forwarded-Prefix`` from a reverse proxy, only when
       ``root_path`` is configured (the operator opted into reverse-proxy mode). The prefix
       goes into the ASGI ``root_path``, so transports like MCP SSE include it in the
       POST-back URLs they hand to clients. The header wins over the static setting.
    4. Upload boundary: file uploads must carry a valid multipart boundary
       (``check_boundary``). That check needs the buffered body, so only upload requests
       pass through a BaseHTTPMiddleware.
    5. Execution client: bind the caller's self-declared client (a header, because the v2
       run model rejects extra body fields) for the request. It is self-reported and
       spoofable, and ``execution_client`` drops unknown values: never use it for
       authorization.

    Pure ASGI: these were five ``@app.middleware("http")`` layers, each a BaseHTTPMiddleware
    that adds task and stream work to every request.
    """

    def __init__(self, app: ASGIApp, settings) -> None:
        self.app = app
        self.settings = settings
        self.supported_locales: frozenset[str] | None = None
        self.upload_guard = BaseHTTPMiddleware(self.bind_execution_client, dispatch=check_boundary)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        scope.setdefault("state", {})["locale"] = self.locale(headers.get("Accept-Language", "en"))

        flattened: list[tuple[str, str]] = []
        for key, value in QueryParams(scope["query_string"]).multi_items():
            if key in VERBATIM_QUERY_PARAMS:
                flattened.append((key, value))
            else:
                flattened.extend((key, entry) for entry in value.split(","))
        scope["query_string"] = urlencode(flattened, doseq=True).encode("utf-8")

        if self.settings.root_path:
            prefix = headers.get("X-Forwarded-Prefix", "").rstrip("/")
            # Restrict transport URLs to path segments that cannot change their origin.
            if re.fullmatch(r"(?:/[a-zA-Z0-9._~-]+)+", prefix) and not any(
                part in {".", ".."} for part in prefix.split("/")
            ):
                scope["root_path"] = prefix

        if "/api/v1/files/upload" in URL(scope=scope).path:
            await self.upload_guard(scope, receive, send)
        else:
            await self.bind_execution_client(scope, receive, send)

    async def bind_execution_client(self, scope: Scope, receive: Receive, send: Send) -> None:
        with execution_client(Headers(scope=scope).get(EXECUTION_CLIENT_HEADER)):
            await self.app(scope, receive, send)

    def locale(self, accept_lang: str) -> str:
        if self.supported_locales is None:
            from langflow.utils.i18n import get_supported_locales

            self.supported_locales = frozenset(get_supported_locales())
        primary = accept_lang.split(",")[0].strip()
        locale = "zh-Hans" if primary.lower().startswith("zh-hans") else primary.split("-")[0]
        return locale if locale in self.supported_locales else "en"


async def load_bundles_with_error_handling(*, components_only: bool = False):
    """Load configured bundles and fall back to an empty result on network errors."""
    try:
        return await load_bundles_from_urls(components_only=components_only)
    except (httpx.TimeoutException, httpx.HTTPError, httpx.RequestError) as exc:
        await logger.aerror(f"Error loading bundles from URLs: {exc}")
        return [], []


def cors_origins_contain_wildcard(origins) -> bool:
    """Return True if the configured CORS origins include a wildcard (`*`).

    `LANGFLOW_CORS_ORIGINS="*"` is parsed as the raw string on some Python versions
    and as a single-element list (`["*"]`) on others, and an operator may also mix a
    wildcard into a list of specific origins (e.g. `"https://app.com,*"` ->
    `["https://app.com", "*"]`). All of these mean "all origins"; treat them the same
    so wildcard detection stays consistent everywhere it is used.
    """
    return origins == "*" or (isinstance(origins, list) and "*" in origins)


def warn_about_future_cors_changes(settings):
    """Warn users about upcoming CORS security changes in version 1.7."""
    # Shares the wildcard predicate with the middleware configuration so the
    # warning and the permissive CORS setup fire for the same set of origins.
    using_permissive = cors_origins_contain_wildcard(settings.cors_origins) and settings.cors_allow_credentials is True

    if using_permissive:
        logger.warning(
            "CORS: Using permissive defaults (all origins + credentials). "
            "Set LANGFLOW_CORS_ORIGINS for production. Stricter defaults in v2.0."
        )


def get_lifespan(*, fix_migration=False, version=None, plugin_hooks=None):
    """Build the application startup and shutdown context for services and background workers."""
    initialize_settings_service()
    if plugin_hooks is None:
        plugin_hooks = {"startup": [], "shutdown": []}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        """Start application services and stop their owned background tasks on shutdown."""
        from lfx.interface.components import component_cache, get_and_cache_all_types_dict

        from langflow.preload import (
            PreloadStep,
            get_owned_temp_dirs,
            initialize_environment_variables,
            is_step_complete,
        )

        configure()

        # Startup message
        if version:
            await logger.adebug(f"Starting Langflow v{version}...")
        else:
            await logger.adebug("Starting Langflow...")

        sync_flows_from_fs_task = None
        mcp_init_task = None
        models_dev_refresh_task = None
        upgrade_check_sweep_task = None
        # Same reason as ``temp_dirs`` below: the shutdown path stops this, so it must exist
        # even when startup fails before it is created.
        lag_monitor = None
        warm_registry_task = None
        flow_write_workers_started = False
        # Started per worker below when trigger_dispatcher_enabled; the loops it
        # owns are DB-leased singletons, so every replica may run one.
        trigger_dispatcher = None
        # The listener child, in subprocess mode only. Exactly one API worker
        # hosts it (a named lease elects which), because the API defaults to
        # several workers and N listeners would fight over every connection.
        trigger_listeners = None
        # Bind ``temp_dirs`` before the ``try`` so the shutdown cleanup in the
        # ``finally`` block (which iterates it) never raises ``UnboundLocalError``
        # when startup fails before bundle loading assigns it below. Otherwise an
        # early failure (e.g. an unresolvable LANGFLOW_DATABASE_URL) is masked by a
        # secondary error during cleanup. See issue #13634.
        temp_dirs: list = []
        # As in FastAPI, plugin shutdown handlers run only once every plugin startup handler ran.
        plugin_startup_finished = False

        try:
            start_time = asyncio.get_event_loop().time()

            if get_settings_service().settings.sentry_dsn:
                try:
                    import sentry_sdk
                except ImportError:
                    await logger.awarning(
                        "LANGFLOW_SENTRY_DSN is set but sentry-sdk is not installed; "
                        "Sentry will not be initialized. Install it with: pip install sentry-sdk"
                    )
                else:
                    try:
                        sentry_settings = get_settings_service().settings
                        sentry_sdk.init(
                            dsn=sentry_settings.sentry_dsn,
                            traces_sample_rate=sentry_settings.sentry_traces_sample_rate,
                            profiles_sample_rate=sentry_settings.sentry_profiles_sample_rate,
                        )
                        await logger.adebug("Sentry SDK initialized in worker")
                    except Exception as e:  # noqa: BLE001
                        await logger.awarning(f"Failed to initialize Sentry SDK (check LANGFLOW_SENTRY_DSN): {e}")

            # Production preflight safety net and universal enforcement point.
            # On the `langflow run` route the CLI parent already ran this before
            # forking (the LANGFLOW_PREFLIGHT_COMPLETED sentinel makes it a no-op
            # here); for entrypoints that bypass the CLI (make backend, uvicorn
            # --factory, raw gunicorn) this is where the checks actually execute.
            # Placed before initialize_services so a missing required dependency
            # aborts before we open the database or apply migrations. No-op in dev.
            await ensure_production_preflight(
                get_settings_service(),
                verbose=os.getenv("LANGFLOW_LOG_LEVEL", "info").lower() == "debug",
            )

            await logger.adebug("Initializing services")
            # Even when preload state is inherited via fork, initialize_services() must run
            # so each worker rebuilds its own connection pool (idempotent otherwise).
            await initialize_services(fix_migration=fix_migration)
            await initialize_environment_variables()
            upgrade_check_sweep_task = asyncio.create_task(sweep_run_folders_periodically())
            from langflow.services.knowledge_base_storage.coordinator import fence_legacy_records, schedule_upgrade

            await fence_legacy_records()
            await logger.adebug(f"Services initialized in {asyncio.get_event_loop().time() - start_time:.2f}s")

            # Surface the custom-component execution posture. Component code is exec()'d on
            # the server at flow-build time (the feature); in multi-user mode with the
            # permissive defaults every active non-admin user can therefore run arbitrary
            # code. Warn once so operators discover the two lockdown settings rather than
            # learning about the exposure from a report. No-op for the single-user default
            # and for any deployment that already restricted this. Never raises.
            from langflow.utils.security_posture import log_custom_component_execution_posture

            await log_custom_component_execution_posture(get_settings_service())

            # Surface env-driven pgVector so operators can confirm the deployment
            # snap-configured to Postgres as the default Knowledge Base vector store.
            try:
                from lfx.base.knowledge_bases.backends.postgres import postgres_env_configured

                if postgres_env_configured():
                    await logger.ainfo(
                        "pgVector detected via PGVECTOR_CONNECTION_STRING — "
                        "default Knowledge Base vector store is Postgres (pgvector)."
                    )
            except Exception as exc:  # noqa: BLE001 — never block startup on a detection log
                await logger.adebug(f"pgVector detection skipped: {exc}")

            # Start the telemetry writer (no-op when telemetry_writer_enabled is False).
            try:
                from langflow.services.deps import get_telemetry_writer_service

                telemetry_writer = get_telemetry_writer_service()
                if telemetry_writer is not None and telemetry_writer.is_enabled():
                    await telemetry_writer.start()
            except Exception as exc:  # noqa: BLE001
                # Explicit opt-in + failed startup is an error, not a warning: writes would
                # silently fall back to the legacy direct-write path.
                await logger.aerror(
                    f"Failed to start telemetry writer; transactions and vertex_build "
                    f"writes will use the legacy direct-write path: {exc}"
                )

            # Periodic authz audit-log retention sweep (no-op unless enabled); the boot
            # sweep already pruned, this keeps long-running instances bounded.
            try:
                from langflow.services.task.audit_cleanup import audit_log_cleanup_worker

                await audit_log_cleanup_worker.start()
            except Exception as exc:  # noqa: BLE001 — never block startup on cleanup scheduling
                await logger.awarning(f"Failed to start authz audit-log cleanup worker: {exc}")
            try:
                from langflow.services.audit.retention import audit_event_cleanup_worker

                await audit_event_cleanup_worker.start()
            except Exception as exc:  # noqa: BLE001
                await logger.awarning(f"Failed to start audit event cleanup worker: {exc}")
            # Shareable-playground visitors can upload without signing in; this frees their expired files.
            try:
                from langflow.services.task.temp_flow_cleanup import visitor_upload_cleanup_worker

                await visitor_upload_cleanup_worker.start()
            except Exception as exc:  # noqa: BLE001
                await logger.awarning(f"Failed to start visitor upload cleanup worker: {exc}")
            from langflow.services.audit.exclusions import warn_about_ignored_exclusions

            await warn_about_ignored_exclusions()

            try:
                from langflow.services.data_subjects.worker import data_subject_erase_worker

                await data_subject_erase_worker.start()
            except Exception as exc:  # noqa: BLE001 — never block startup on the erase worker
                await logger.awarning(f"Failed to start the data subject erase worker: {exc}")

            # Keep the default OSS provider ceiling coherent across backend
            # worker processes after an administrator commits a replacement.
            # This worker is part of policy enforcement, so a scheduling failure
            # must fail startup rather than leave a worker stale indefinitely.
            from langflow.services.task.model_provider_policy_refresh import (
                model_provider_policy_refresh_worker,
            )

            await model_provider_policy_refresh_worker.start()

            current_time = asyncio.get_event_loop().time()
            await logger.adebug("Setting up LLM caching")
            setup_llm_caching()
            await logger.adebug(f"LLM caching setup in {asyncio.get_event_loop().time() - current_time:.2f}s")

            # Gate: Copy profile pictures
            if is_step_complete(PreloadStep.PROFILE_PICTURES):
                await logger.adebug("Skipping profile-picture copy: master already completed it during preload")
            else:
                current_time = asyncio.get_event_loop().time()
                await logger.adebug("Copying profile pictures")
                await copy_profile_pictures()
                await logger.adebug(f"Profile pictures copied in {asyncio.get_event_loop().time() - current_time:.2f}s")

            # Disk reconciliation is opt-in. The ``knowledge_base`` row is the sole
            # authority for KB metadata, so this scan exists only to adopt directories
            # left behind by a version that still wrote the on-disk sidecar. Operators
            # who need it can flip LANGFLOW_KB_DISK_RECONCILE_ENABLED or run
            # ``langflow reconcile-kb-from-disk`` once, instead of paying a filesystem
            # walk on every boot forever.
            if get_settings_service().settings.kb_disk_reconcile_enabled:
                current_time = asyncio.get_event_loop().time()
                await logger.adebug("Reconciling knowledge base rows from disk")
                try:
                    from langflow.api.utils import knowledge_base_service

                    inserted = await knowledge_base_service.backfill_all_users_from_disk()
                    elapsed = asyncio.get_event_loop().time() - current_time
                    await logger.adebug(
                        f"Knowledge base reconciliation completed in {elapsed:.2f}s ({inserted} rows inserted)"
                    )
                except Exception as exc:  # noqa: BLE001
                    await logger.awarning("Knowledge base reconciliation skipped after startup error: %s", exc)

            # Memory Bases resolve their backend + embedding purely from the
            # knowledge_base row (no on-disk sidecar), so ensure every Memory Base
            # has one. Sourced from the memory_base table, not disk, so it's
            # replica-safe; only Memory Bases missing a row are touched.
            #
            # Deliberately NOT gated behind kb_disk_reconcile_enabled: this is a
            # DB->DB reconcile that reads no filesystem. Skipping it would leave a
            # legacy Memory Base with no knowledge_base row, which makes backend and
            # embedding resolution raise and makes ``check_mismatch`` report a false
            # mismatch — prompting a regenerate that resets every session cursor.
            try:
                from langflow.api.utils import knowledge_base_service

                mb_inserted = await knowledge_base_service.backfill_memory_base_rows()
                if mb_inserted:
                    await logger.adebug(f"Memory Base row reconciliation inserted {mb_inserted} rows")
            except Exception as exc:  # noqa: BLE001
                await logger.awarning("Memory Base row reconciliation skipped after startup error: %s", exc)

            # Include reconstructed Memory backing rows in the same automatic
            # upgrade. No ingestion-status update can remove their storage fence.
            await fence_legacy_records()
            schedule_upgrade()

            prometheus_started = False
            if get_settings_service().settings.prometheus_enabled:
                try:
                    from prometheus_client import start_http_server

                    start_http_server(get_settings_service().settings.prometheus_port)
                    prometheus_started = True
                    await logger.adebug(
                        f"Started Prometheus server on port {get_settings_service().settings.prometheus_port}"
                    )
                except ImportError:
                    await logger.aerror(
                        "prometheus_client is not installed. Install it with: pip install prometheus-client"
                    )
                except OSError as e:
                    import errno

                    if e.errno == errno.EADDRINUSE:
                        await logger.adebug(
                            f"Prometheus port {get_settings_service().settings.prometheus_port} already in use "
                            "(may be running in another worker)"
                        )
                    else:
                        await logger.awarning(f"Failed to start Prometheus server: {e}")

            # Only the process that actually bound the Prometheus port runs the DB-derived
            # collector, so `gunicorn -w N` does not spawn N collectors all querying the
            # database while only one of them exposes anything to scrape.
            from langflow.services.background_execution.metrics_collector import maybe_start_metrics_collector

            await maybe_start_metrics_collector(
                _app, get_settings_service().settings, prometheus_started=prometheus_started
            )

            telemetry_service = get_telemetry_service()

            # Gate: Load bundles
            if is_step_complete(PreloadStep.BUNDLES):
                # get_owned_temp_dirs() is empty for workers — they inherit bundle paths
                # via COW and must NOT clean up the master's temp_dirs.
                temp_dirs = get_owned_temp_dirs()
                await logger.adebug("Skipping bundle load: inherited from master")
            else:
                current_time = asyncio.get_event_loop().time()
                await logger.adebug("Loading bundles")
                temp_dirs, bundles_components_paths = await load_bundles_with_error_handling()
                get_settings_service().settings.components_path.extend(bundles_components_paths)
                await logger.adebug(f"Bundles loaded in {asyncio.get_event_loop().time() - current_time:.2f}s")

            # Dev extensions load later via import_extension_components alongside
            # installed ones (shared BundleRegistry/palette/reload); nothing to wire here.

            # Gate: cache component types. Workers inherit the cache via COW but still need a
            # local handle for create_or_update_starter_projects (master may have failed mid-way).
            if is_step_complete(PreloadStep.TYPES_CACHED):
                await logger.adebug("Skipping types cache: inherited from master")
                all_types_dict = component_cache.all_types_dict
                if all_types_dict is None:
                    # Inconsistent inherited state (e.g. rare fork/COW edge cases): rebuild instead of
                    # skipping starter projects with an empty cache.
                    await logger.awarning(
                        "Component types cache is empty but preload marked types cached; "
                        "rebuilding cache in this worker."
                    )
                    all_types_dict = await get_and_cache_all_types_dict(get_settings_service(), telemetry_service)
            else:
                current_time = asyncio.get_event_loop().time()
                await logger.adebug("Caching types")
                all_types_dict = await get_and_cache_all_types_dict(get_settings_service(), telemetry_service)
                await logger.adebug(f"Types cached in {asyncio.get_event_loop().time() - current_time:.2f}s")

            # Gate: Create/update starter projects
            if is_step_complete(PreloadStep.STARTER_PROJECTS):
                await logger.adebug("Skipping starter projects: inherited from master")
            else:
                # File-based lock keeps workers from creating starter projects concurrently;
                # the operation is idempotent so a lock handoff only duplicates work.
                current_time = asyncio.get_event_loop().time()
                await logger.adebug("Creating/updating starter projects")

                if all_types_dict is None:
                    await logger.awarning(
                        "Skipping starter projects: component types cache is still empty after cache build. "
                        "Starter projects will not be created or updated."
                    )
                else:
                    lock_file = Path(tempfile.gettempdir()) / "langflow_starter_projects.lock"
                    lock = FileLock(lock_file, timeout=1)
                    try:
                        with lock:
                            await create_or_update_starter_projects(all_types_dict)
                            elapsed = asyncio.get_event_loop().time() - current_time
                            await logger.adebug(f"Starter projects created/updated in {elapsed:.2f}s")
                    except TimeoutError:
                        await logger.adebug("Another worker is creating starter projects, skipping")
                    except Exception as e:  # noqa: BLE001
                        await logger.awarning(
                            f"Failed to create or update starter projects: {e}. "
                            "Starter projects may not be created or updated."
                        )

            # Gate: Initialize agentic global variables (when agentic_experience enabled)
            if get_settings_service().settings.agentic_experience:
                if is_step_complete(PreloadStep.AGENTIC_GLOBALS):
                    await logger.adebug("Skipping agentic global variables: master already completed it during preload")
                else:
                    from langflow.api.utils.mcp.agentic_mcp import initialize_agentic_global_variables

                    current_time = asyncio.get_event_loop().time()
                    await logger.ainfo("Initializing agentic global variables...")
                    try:
                        async with session_scope() as session:
                            await initialize_agentic_global_variables(session)
                        elapsed = asyncio.get_event_loop().time() - current_time
                        await logger.adebug(f"Agentic global variables initialized in {elapsed:.2f}s")
                    except Exception as e:  # noqa: BLE001
                        await logger.awarning(f"Failed to initialize agentic global variables: {e}")

            current_time = asyncio.get_event_loop().time()
            await logger.adebug("Starting telemetry service")
            telemetry_service.start()
            await logger.adebug(f"started telemetry service in {asyncio.get_event_loop().time() - current_time:.2f}s")

            current_time = asyncio.get_event_loop().time()
            await logger.adebug("Starting MCP Composer service")
            mcp_composer_service = cast("MCPComposerService", get_service(ServiceType.MCP_COMPOSER_SERVICE))
            await mcp_composer_service.start()
            await logger.adebug(
                f"started MCP Composer service in {asyncio.get_event_loop().time() - current_time:.2f}s"
            )

            # Backfill MCP servers from the legacy per-user JSON file into the
            # mcp_server table (idempotent + multi-replica-safe; existing file-based
            # users are migrated to the DB store automatically on upgrade).
            try:
                from langflow.api.utils.mcp.backfill import backfill_mcp_servers_from_files

                async with session_scope() as session:
                    await backfill_mcp_servers_from_files(session)
            except Exception as e:  # noqa: BLE001
                await logger.awarning(f"Failed to backfill MCP servers from legacy files: {e}")

            # Gate: Load flows from directory
            current_time = asyncio.get_event_loop().time()
            if is_step_complete(PreloadStep.FLOWS):
                await logger.adebug("Skipping flows load: master already completed it during preload")
            else:
                await logger.adebug("Loading flows")
                await load_flows_from_directory()
                await logger.adebug(f"Flows loaded in {asyncio.get_event_loop().time() - current_time:.2f}s")

            # Opt-in execution cache: warm flows into the in-memory
            # registry, then run the background reconcile loop that keeps this machine
            # in sync with the shared ``flow`` table (add new / swap changed / evict
            # deleted) with no Redis. Placed here — after the component-type cache,
            # starter projects, and flow sources are loaded — so graph builds have every
            # dependency they need (an earlier placement made hardened configs fail every
            # build). Preload is outside readiness and machine-serialized; reconciliation
            # starts after this worker's attempt, including when preload fails. Runs once
            # per worker (app "lifespan"); the settings service is safe here.
            if is_warm_registry_enabled(get_settings_service().settings):
                from langflow.services.warm_registry.reconcile import reconcile_loop, warm_all

                async def run_warm_registry() -> None:
                    """Preload off readiness, then keep cached entries reconciled."""
                    try:
                        # Best effort and intentionally off the readiness path: one
                        # large or malformed stored flow must not hold the worker's
                        # health endpoint hostage during deployment.
                        await warm_all()
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001 — the loop self-heals
                        await logger.aerror(f"warm flow registry: initial warm failed: {exc}")
                    await reconcile_loop()

                # One supervised handle keeps shutdown cancellation simple.
                warm_registry_task = asyncio.create_task(run_warm_registry())

            # Per-worker setup: sync_flows_from_fs and queue service
            # (MUST be started per-worker: they create asyncio tasks bound to this event loop)
            sync_flows_from_fs_task = asyncio.create_task(sync_flows_from_fs())
            queue_service = get_queue_service()
            if not queue_service.is_started():
                queue_service.start()

            # Reconcile background-execution jobs left behind by a crashed worker:
            # fail orphaned IN_PROGRESS rows, re-enqueue QUEUED rows. Best-effort
            # so a reconcile hiccup never blocks boot.
            with suppress(Exception):
                await get_background_execution_service().sweep_orphans_on_startup()

            # Triggers: the dispatcher and the schedule tick producer. Both are
            # singletons held by a ``trigger_lease`` row, so starting one in
            # every API replica still fires each schedule once and runs each
            # ledger event once. Best-effort: a trigger loop that cannot start
            # must never stop the API from booting.
            with suppress(Exception):
                from langflow.services.triggers.dispatcher import start_dispatcher_if_enabled

                trigger_dispatcher = start_dispatcher_if_enabled()

            # Track B listeners. Off unless LANGFLOW_LISTENERS_MODE=subprocess:
            # the supported multi-replica shape is a separate `langflow
            # listeners` service, which the API neither starts nor knows about.
            with suppress(Exception):
                from langflow.services.triggers.listeners.subprocess_host import (
                    start_listener_subprocess_if_enabled,
                )

                trigger_listeners = start_listener_subprocess_if_enabled()

            total_time = asyncio.get_event_loop().time() - start_time
            await logger.adebug(f"Total initialization time: {total_time:.2f}s")

            async def delayed_init_mcp_servers():
                """Initialize project MCP servers after starter-project setup has had time to finish."""
                await asyncio.sleep(10.0)  # Increased delay to allow starter projects to be created
                current_time = asyncio.get_event_loop().time()
                await logger.adebug("Loading MCP servers for projects")
                try:
                    await init_mcp_servers()
                    await logger.adebug(f"MCP servers loaded in {asyncio.get_event_loop().time() - current_time:.2f}s")
                except Exception as e:  # noqa: BLE001
                    await logger.awarning(f"First MCP server initialization attempt failed: {e}")
                    await asyncio.sleep(5.0)  # Increased retry delay
                    current_time = asyncio.get_event_loop().time()
                    await logger.adebug("Retrying MCP servers initialization")
                    try:
                        await init_mcp_servers()
                        await logger.adebug(
                            f"MCP servers loaded on retry in {asyncio.get_event_loop().time() - current_time:.2f}s"
                        )
                    except Exception as e2:  # noqa: BLE001
                        await logger.aexception(f"Failed to initialize MCP servers after retry: {e2}")

            # Start the delayed initialization as a background task
            # Allows the server to start first to avoid race conditions with MCP Server startup
            if get_settings_service().settings.skip_mcp_auto_init:
                await logger.adebug("Skipping MCP server auto-initialization (skip_mcp_auto_init=True)")
            else:
                mcp_init_task = asyncio.create_task(delayed_init_mcp_servers())

            async def refresh_models_dev_periodically() -> None:
                """Hydrate the models.dev catalog at startup and refresh daily.

                Loads any disk snapshot first so the in-memory catalog reflects
                last-known-good metadata immediately, then attempts a live
                fetch. On failure the disk snapshot (or bundled static lists)
                stays in effect — startup is never blocked by models.dev
                availability.
                """
                from lfx.base.models.models_dev_catalog import (
                    fetch_models_dev_snapshot,
                    invalidate_catalog_cache,
                    load_models_dev_snapshot,
                    save_models_dev_snapshot,
                    set_active_snapshot,
                )

                refresh_interval_seconds = 24 * 60 * 60

                disk_snapshot = load_models_dev_snapshot()
                if disk_snapshot is not None:
                    set_active_snapshot(disk_snapshot)
                    invalidate_catalog_cache()
                    await logger.adebug("Loaded models.dev snapshot from disk")

                while True:
                    try:
                        fresh = await fetch_models_dev_snapshot()
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:  # noqa: BLE001
                        await logger.awarning(f"models.dev refresh failed: {e}")
                        fresh = None

                    if fresh is not None:
                        set_active_snapshot(fresh)
                        invalidate_catalog_cache()
                        try:
                            save_models_dev_snapshot(fresh)
                        except Exception as e:  # noqa: BLE001
                            await logger.awarning(f"models.dev snapshot save failed: {e}")
                        else:
                            await logger.adebug("models.dev snapshot refreshed")

                    await asyncio.sleep(refresh_interval_seconds)

            # LANGFLOW_MODELS_DEV_REFRESH=false disables the live models.dev fetch; tests set
            # it because the background fetch hits the network and trips pyleak detectors.
            if os.getenv("LANGFLOW_MODELS_DEV_REFRESH", "true").lower() not in ("false", "0", "no"):
                models_dev_refresh_task = asyncio.create_task(refresh_models_dev_periodically())
            else:
                await logger.adebug("models.dev refresh disabled via LANGFLOW_MODELS_DEV_REFRESH")

            # v1 and project MCP server context managers. With the MCP server off the
            # transports answer 404, so nothing would ever use them; the matching stop
            # calls at shutdown are no-ops when these never started.
            if get_settings_service().settings.mcp_server_enabled:
                from langflow.api.v1.mcp import start_streamable_http_manager
                from langflow.api.v1.mcp_projects import start_project_task_group

                await start_streamable_http_manager()
                await start_project_task_group()
            else:
                await logger.adebug("MCP server disabled; skipping MCP session managers (mcp_server_enabled=False)")

            # Started in the lifespan rather than with the rest of the telemetry setup: it
            # needs the running loop, and under gunicorn the services are initialized in the
            # master before the fork, so a task created there would not exist in the workers.
            # Best-effort, like every other optional subsystem here: instrumentation must
            # never be the reason the server fails to boot.
            try:
                lag_monitor = start_event_loop_lag_monitor(telemetry_service.ot.meter_provider)
            except Exception as e:  # noqa: BLE001
                await logger.awarning(f"Event loop lag monitor failed to start: {e}")
            # Pool saturation is read from the live engine at collection time, so it has to be
            # registered after the database service exists.
            try:
                instrument_db_pool(telemetry_service.ot.meter_provider, get_db_service().engine)
            except Exception as e:  # noqa: BLE001
                await logger.awarning(f"DB pool metrics failed to register: {e}")

            # Enterprise startup hooks run last: every service they may touch
            # is initialized by this point.
            await _run_enterprise_lifespan_hooks("startup", plugin_hooks["startup"])
            plugin_startup_finished = True

            from langflow.services.flow_multiplayer import config as multiplayer_config

            if multiplayer_config.batching_enabled():
                from langflow.services.flow_multiplayer import batch_pool

                flow_write_workers_started = await batch_pool.start()

            yield
        except asyncio.CancelledError:
            await logger.adebug("Lifespan received cancellation signal")
        except UnsupportedPostgreSQLVersionError:
            # Normally caught by the pre-flight check in __main__.py; on direct uvicorn
            # invocation exit immediately and tell the parent (reloader) to stop.
            import signal

            sys.stdout.flush()
            sys.stderr.flush()
            with suppress(ProcessLookupError, PermissionError):
                os.kill(os.getppid(), signal.SIGTERM)
            os._exit(3)
        except PreflightAbortError:
            # Same rationale as UnsupportedPostgreSQLVersionError above: on the
            # `langflow run` route this is caught before the server starts. If we
            # reach here, boot came via a CLI-bypassing entrypoint (make backend,
            # uvicorn --factory) with deployment_profile=prod and a required
            # dependency missing. The summary has already been printed — exit
            # immediately and tell the parent (reloader) to stop.
            import signal

            sys.stdout.flush()
            sys.stderr.flush()
            with suppress(ProcessLookupError, PermissionError):
                os.kill(os.getppid(), signal.SIGTERM)
            os._exit(3)
        except Exception as exc:
            if "langflow migration --fix" not in str(exc):
                logger.exception(exc)

                await log_exception_to_telemetry(exc, "lifespan")
            raise
        finally:
            if flow_write_workers_started:
                await batch_pool.stop()

            # CRITICAL: Cleanup MCP sessions FIRST, before any other shutdown logic.
            # This ensures MCP subprocesses are killed even if shutdown is interrupted.
            await cleanup_mcp_sessions()

            # Stop the background-execution metrics collector. No-op when it never
            # started, and it swallows its own errors: a collector that fails to stop
            # must not be the reason shutdown does not finish.
            from langflow.services.background_execution.metrics_collector import stop_metrics_collector

            await stop_metrics_collector(_app)

            # Stop the last producer of deletion events before draining them. The hooks
            # can still use the extension's services and the database at this point.
            try:
                from langflow.services.data_subjects.worker import data_subject_erase_worker

                await data_subject_erase_worker.stop()
            except Exception as exc:  # noqa: BLE001
                await logger.aerror(f"Failed to stop the data subject erase worker: {exc}")
            try:
                from langflow.services.deletion_hooks import wait_for_post_deletion_runs

                await asyncio.wait_for(wait_for_post_deletion_runs(), timeout=5.0)
            except asyncio.TimeoutError:
                await logger.awarning("Post-deletion hook drain timed out after 5 seconds.")

            # Enterprise shutdown hooks run before service teardown so they can
            # still flush through live services. Also reached when startup
            # failed before the hooks ran — enterprise stop() paths must (and
            # do) tolerate never having started.
            await _run_enterprise_lifespan_hooks(
                "shutdown", plugin_hooks["shutdown"] if plugin_startup_finished else ()
            )
            from langflow.services.knowledge_base_storage.coordinator import stop_upgrade

            try:
                await stop_upgrade()
            except Exception as exc:  # noqa: BLE001 -- storage shutdown must not skip other cleanup
                await logger.awarning("Failed to stop storage upgrade: %s", type(exc).__name__)
            from langflow.services.knowledge_base_storage.runtime import close_coordination_pools

            try:
                await close_coordination_pools()
            except Exception as exc:  # noqa: BLE001 -- failed disposal must not skip service and sandbox cleanup
                await logger.awarning("Failed to close storage coordination pools: %s", type(exc).__name__)

            # After the MCP cleanup above, deliberately: stopping the sampler awaits a
            # cancellation, and parking there first would both delay that guarantee and give
            # the supervisor's own cancellation somewhere to be swallowed.
            await stop_event_loop_lag_monitor(lag_monitor)

            # Clean shutdown with progress indicator
            # Create shutdown progress (show verbose timing if log level is DEBUG)
            from langflow.__main__ import get_number_of_workers
            from langflow.cli.progress import create_langflow_shutdown_progress

            log_level = os.getenv("LANGFLOW_LOG_LEVEL", "info").lower()
            num_workers = get_number_of_workers(get_settings_service().settings.workers)
            shutdown_progress = create_langflow_shutdown_progress(
                verbose=log_level == "debug", multiple_workers=num_workers > 1
            )

            try:
                # Step 0: Stopping Server
                with shutdown_progress.step(0):
                    await logger.adebug("Stopping server gracefully...")
                    # The actual server stopping is handled by the lifespan context
                    await asyncio.sleep(0.1)  # Brief pause for visual effect

                # Step 1: Cancelling Background Tasks
                with shutdown_progress.step(1):
                    from langflow.api.v1.mcp import stop_streamable_http_manager
                    from langflow.api.v1.mcp_projects import stop_project_task_group

                    # Shutdown MCP project servers
                    try:
                        await stop_project_task_group()
                    except Exception as e:  # noqa: BLE001
                        await logger.aerror(f"Failed to stop MCP Project servers: {e}")
                    # Close MCP server streamable-http session manager .run() context manager
                    try:
                        await stop_streamable_http_manager()
                    except Exception as e:  # noqa: BLE001
                        await logger.aerror(f"Failed to stop MCP server streamable-http session manager: {e}")
                    try:
                        from langflow.api.v1.agentic_mcp import stop_agentic_streamable_http_manager

                        await stop_agentic_streamable_http_manager()
                    except Exception as e:  # noqa: BLE001
                        await logger.aerror(f"Failed to stop agentic MCP streamable-http session manager: {e}")
                    # Close the shared A2A push-notification webhook client.
                    try:
                        from langflow.api.v1.a2a import close_push_client

                        await close_push_client()
                    except Exception as e:  # noqa: BLE001
                        await logger.aerror(f"Failed to close A2A push notification client: {e}")
                    # Stop the authz audit-log retention worker (best-effort;
                    # no-op when it was never scheduled).
                    try:
                        from langflow.services.task.audit_cleanup import audit_log_cleanup_worker

                        await audit_log_cleanup_worker.stop()
                    except Exception as e:  # noqa: BLE001
                        await logger.aerror(f"Failed to stop authz audit-log cleanup worker: {e}")
                    try:
                        from langflow.services.audit.retention import audit_event_cleanup_worker

                        await audit_event_cleanup_worker.stop()
                    except Exception as e:  # noqa: BLE001
                        await logger.aerror(f"Failed to stop audit event cleanup worker: {e}")
                    try:
                        from langflow.services.task.temp_flow_cleanup import visitor_upload_cleanup_worker

                        await visitor_upload_cleanup_worker.stop()
                    except Exception as e:  # noqa: BLE001
                        await logger.aerror(f"Failed to stop visitor upload cleanup worker: {e}")
                    try:
                        from langflow.services.task.model_provider_policy_refresh import (
                            model_provider_policy_refresh_worker,
                        )

                        await model_provider_policy_refresh_worker.stop()
                    except Exception as e:  # noqa: BLE001
                        await logger.aerror(f"Failed to stop model-provider policy refresh worker: {e}")

                    # Cancel background tasks
                    tasks_to_cancel = []
                    if sync_flows_from_fs_task:
                        sync_flows_from_fs_task.cancel()
                        tasks_to_cancel.append(sync_flows_from_fs_task)
                    if mcp_init_task and not mcp_init_task.done():
                        mcp_init_task.cancel()
                        tasks_to_cancel.append(mcp_init_task)
                    if upgrade_check_sweep_task and not upgrade_check_sweep_task.done():
                        upgrade_check_sweep_task.cancel()
                        tasks_to_cancel.append(upgrade_check_sweep_task)
                    if models_dev_refresh_task and not models_dev_refresh_task.done():
                        models_dev_refresh_task.cancel()
                        tasks_to_cancel.append(models_dev_refresh_task)
                    # Shutdown cleanup: cancel the reconcile loop if running and await it
                    # below (cancel() raises CancelledError inside the loop) so shutdown
                    # waits for it to actually finish.
                    if warm_registry_task and not warm_registry_task.done():
                        warm_registry_task.cancel()
                        tasks_to_cancel.append(warm_registry_task)
                    # SIGTERM the listener child and wait for it, so its
                    # connection leases are released rather than left to expire.
                    if trigger_listeners is not None:
                        with suppress(Exception):
                            await trigger_listeners.stop()
                    # Stops the loop AND hands the lease back, so another
                    # replica takes over without waiting out the TTL.
                    if trigger_dispatcher is not None:
                        with suppress(Exception):
                            await trigger_dispatcher.stop()
                    if tasks_to_cancel:
                        # Wait for all tasks to complete, capturing exceptions
                        results = await asyncio.gather(*tasks_to_cancel, return_exceptions=True)
                        # Log any non-cancellation exceptions
                        for result in results:
                            if isinstance(result, Exception) and not isinstance(result, asyncio.CancelledError):
                                await logger.aerror(f"Error during task cleanup: {result}", exc_info=result)

                # Step 2: Cleaning Up Services
                with shutdown_progress.step(2):
                    # Drain pending audit writes here (not teardown_services) because the
                    # DB session factory must still be alive.
                    try:
                        from langflow.services.authorization.utils import drain_pending_audit_writes

                        await drain_pending_audit_writes(timeout=5.0)
                    except Exception as drain_exc:  # noqa: BLE001 — never block shutdown on audit
                        await logger.awarning(f"drain_pending_audit_writes failed: {drain_exc}")
                    try:
                        await asyncio.wait_for(teardown_services(), timeout=30)
                    except asyncio.TimeoutError:
                        await logger.awarning("Teardown services timed out after 30s.")
                    finally:
                        # Shut down the code-execution sandbox VMs even when
                        # teardown_services fails, and in addition to the
                        # module's atexit hook: QEMU only reaps guests on
                        # parent death from 10.2+, so an uvicorn worker
                        # recycling without a full interpreter exit could
                        # otherwise leave microVMs running (issue #12029).
                        try:
                            from lfx.utils.sandbox import shutdown_sandbox

                            await asyncio.to_thread(shutdown_sandbox)
                        except Exception as sandbox_exc:  # noqa: BLE001 — never block shutdown on sandbox teardown
                            await logger.awarning(f"Sandbox teardown failed: {sandbox_exc}")

                # Step 3: Clearing Temporary Files
                with shutdown_progress.step(3):
                    temp_dir_cleanups = [asyncio.to_thread(temp_dir.cleanup) for temp_dir in temp_dirs]
                    try:
                        await asyncio.wait_for(asyncio.gather(*temp_dir_cleanups), timeout=10)
                    except asyncio.TimeoutError:
                        await logger.awarning("Temporary file cleanup timed out after 10s.")

                # Step 4: Finalizing Shutdown
                with shutdown_progress.step(4):
                    await logger.adebug("Langflow shutdown complete")

                # Show completion summary and farewell
                shutdown_progress.print_shutdown_summary()

            except (sqlalchemy.exc.OperationalError, sqlalchemy.exc.DBAPIError) as e:
                # Case where the database connection is closed during shutdown
                await logger.awarning(f"Database teardown failed due to closed connection: {e}")
            except asyncio.CancelledError:
                # Swallow this - it's normal during shutdown
                await logger.adebug("Teardown cancelled during shutdown.")
            except Exception as e:  # noqa: BLE001
                await logger.aexception(f"Unhandled error during cleanup: {e}")
                await log_exception_to_telemetry(e, "lifespan_cleanup")

    return lifespan


# The Workflow API's documented error shape is a top-level {error, code, message}.
_WORKFLOW_API_PATH = "/api/v2/workflows"


async def backend_only_not_found_handler(request: Request, exc: Exception) -> JSONResponse:
    """Give a Workflow API 404 its documented top-level shape when no frontend is served.

    When the frontend is served, ``setup_static_files`` replaces this handler with one that
    copies a dict detail to the top level for every /api path. Here only the Workflow API's dict detail goes to
    the top level, and it is kept under ``detail`` too, because backend-only clients read
    ``body["detail"]["code"]``. Every other 404 keeps FastAPI's ``{"detail": ...}``.
    """
    # Starlette's base class, so a StaticFiles or mounted-app 404 keeps its own message.
    detail = exc.detail if isinstance(exc, StarletteHTTPException) else "Not Found"
    headers = getattr(exc, "headers", None)
    path = request.url.path
    root_path = request.scope.get("root_path", "").rstrip("/")
    if root_path and path.startswith(f"{root_path}/"):
        path = path[len(root_path) :]
    if isinstance(detail, dict) and (path == _WORKFLOW_API_PATH or path.startswith(f"{_WORKFLOW_API_PATH}/")):
        return JSONResponse(status_code=HTTPStatus.NOT_FOUND, content={**detail, "detail": detail}, headers=headers)
    return JSONResponse(status_code=HTTPStatus.NOT_FOUND, content={"detail": detail}, headers=headers)


def create_app():
    """Create the FastAPI app and include the router."""
    from langflow.services.triggers.listeners.guard import is_listener_process

    if is_listener_process():
        # decisions/process-model.md: "The boot path asserts that no FastAPI app
        # is created in the listener process, so the two never converge again by
        # accident." Both prior trigger attempts converged here.
        msg = (
            "This process is a Langflow trigger listener and must not host the API. "
            "Run the API and 'langflow listeners' as separate processes."
        )
        raise RuntimeError(msg)

    from langflow.utils.version import get_version_info

    __version__ = get_version_info()["version"]
    configure()
    # Each app owns the handlers its plugin entry points register during construction.
    plugin_hooks: dict[str, list[PluginLifespanHook]] = {"startup": [], "shutdown": []}
    lifespan = get_lifespan(version=__version__, plugin_hooks=plugin_hooks)

    settings = get_settings_service().settings

    app = FastAPI(
        title="Langflow",
        version=__version__,
        lifespan=lifespan,
        root_path=settings.root_path,
    )
    app.state.plugin_lifespan_hooks = plugin_hooks
    # Registered first so it sits innermost: the BaseHTTPMiddleware layers above turn every
    # response into a stream, and a streamed response carries no Content-Length to test.
    app.add_middleware(
        GZipMiddleware,
        minimum_size=GZIP_MINIMUM_SIZE,
        compresslevel=GZIP_COMPRESS_LEVEL,
        exclude_content_types=GZIP_EXCLUDED_CONTENT_TYPES,
    )
    app.add_middleware(
        ContentSizeLimitMiddleware,
    )
    # Database maintenance is independent of the instance migration feature.
    # CORS wraps the refusal so a browser on another origin can read it.
    app.add_middleware(MigrationPauseMiddleware)

    add_sentry_middleware(app)

    # Warn about future CORS changes
    warn_about_future_cors_changes(settings)

    # Configure CORS using settings (with backward compatible defaults)
    origins = settings.cors_origins
    allow_credentials = settings.cors_allow_credentials
    # Security: wildcard origin + credentials lets any site make credentialed
    # cross-origin requests (CSRF / token theft), so force credentials off.
    if cors_origins_contain_wildcard(origins):
        if allow_credentials:
            # Surface the override so operators see why credentialed requests
            # stopped working (wildcard origin is the cause).
            logger.warning(
                "CORS: wildcard origin ('*') is configured together with "
                "LANGFLOW_CORS_ALLOW_CREDENTIALS=true; disabling credentials because a "
                "wildcard origin with credentials enables cross-site credentialed "
                "requests (CSRF / token theft) and is invalid per the CORS spec. "
                "Set LANGFLOW_CORS_ORIGINS to explicit origins to keep credentials enabled."
            )
        allow_credentials = False
    if isinstance(origins, str) and origins != "*":
        origins = [origins]

    # CORS controls whether the browser can read a response. Check writes before routing.
    app.add_middleware(CookieOriginMiddleware, trusted_origins=origins if allow_credentials else ())

    # Apply current CORS configuration (maintains backward compatibility)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=allow_credentials,
        allow_methods=settings.cors_allow_methods,
        allow_headers=settings.cors_allow_headers,
    )
    app.add_middleware(JavaScriptMIMETypeMiddleware)
    app.add_middleware(AuditRequestContextMiddleware)

    @app.middleware("http")
    async def bind_execution_client(request: Request, call_next):
        """Bind the caller's self-declared client for the life of the request.

        Middleware rather than per-route wiring because every surface wants it and a route that
        forgot would silently report nothing. The value is read from a header rather than the
        request body: the v2 run model rejects extra fields, so a body field would be a public
        schema change, and this is advisory metadata rather than part of the contract.

        Self-reported, so it is spoofable, and execution_client drops anything outside the known
        vocabulary. Never use it for authorization.
        """
        with execution_client(request.headers.get(EXECUTION_CLIENT_HEADER)):
            return await call_next(request)

    @app.middleware("http")
    async def forwarded_prefix_middleware(request: Request, call_next):
        """Honour X-Forwarded-Prefix set by a reverse proxy.

        When a reverse proxy (e.g. Nginx) strips a URL prefix before forwarding
        the request, it can advertise the original prefix via X-Forwarded-Prefix.
        We propagate this into the ASGI ``root_path`` so that transports like
        MCP SSE include the prefix in the POST-back URLs they hand to clients.

        This middleware is only active when ``root_path`` is configured in
        settings (i.e. the operator has explicitly opted into reverse-proxy
        mode).  The header value takes precedence over the static setting
        because the proxy is the runtime source of truth for the prefix.
        """
        if not settings.root_path:
            return await call_next(request)

        prefix = request.headers.get("X-Forwarded-Prefix", "").rstrip("/")
        # Restrict transport URLs to path segments that cannot change their origin.
        if re.fullmatch(r"(?:/[a-zA-Z0-9._~-]+)+", prefix) and not any(
            part in {".", ".."} for part in prefix.split("/")
        ):
            request.scope["root_path"] = prefix
        return await call_next(request)

    @app.middleware("http")
    async def flatten_query_string_lists(request: Request, call_next):
        """Expand comma-separated query values into repeated query parameters."""
        flattened: list[tuple[str, str]] = []
        for key, value in request.query_params.multi_items():
            if key in VERBATIM_QUERY_PARAMS:
                flattened.append((key, value))
            else:
                flattened.extend((key, entry) for entry in value.split(","))

        request.scope["query_string"] = urlencode(flattened, doseq=True).encode("utf-8")

        return await call_next(request)

    _supported_locales: frozenset[str] | None = None

    @app.middleware("http")
    async def set_locale(request: Request, call_next):
        """Parse Accept-Language header and store normalised locale in request.state.

        Handles quality values ("fr-FR,fr;q=0.9,en;q=0.8" → "fr") and preserves
        zh-Hans as a full tag. All other locales are reduced to the language code.
        Validates against the loaded locale files and falls back to "en" for unknown
        values — prevents client-supplied headers from polluting the per-locale cache.
        Result is available as request.state.locale in any endpoint.
        """
        nonlocal _supported_locales
        if _supported_locales is None:
            from langflow.utils.i18n import get_supported_locales

            _supported_locales = frozenset(get_supported_locales())

        accept_lang = request.headers.get("Accept-Language", "en")
        primary = accept_lang.split(",")[0].strip()
        locale = "zh-Hans" if primary.lower().startswith("zh-hans") else primary.split("-")[0]
        if locale not in _supported_locales:
            locale = "en"
        request.state.locale = locale
        return await call_next(request)

    if prome_port_str := os.environ.get("LANGFLOW_PROMETHEUS_PORT"):
        # set here for create_app() entry point
        prome_port = int(prome_port_str)
        if prome_port > 0 and prome_port < MAX_PORT:
            logger.debug(f"Prometheus server port configured as {prome_port}...")
            settings.prometheus_enabled = True
            settings.prometheus_port = prome_port
        else:
            msg = f"Invalid port number {prome_port_str}"
            raise ValueError(msg)

    if settings.mcp_server_enabled:
        from langflow.api.v1 import mcp_router

        router.include_router(mcp_router)

    app.include_router(router)
    app.include_router(health_check_router)
    app.include_router(log_router)

    # Discover and register additional routers from plugins (langflow.plugins entry-point)
    load_plugin_routes(app)

    # Replaces FastAPI's default 422 handler, which echoes each submitted value
    # (credentials included) back in the error body.
    app.add_exception_handler(RequestValidationError, request_validation_exception_handler)

    app.add_exception_handler(404, backend_only_not_found_handler)

    @app.exception_handler(AuditIdentityError)
    async def audit_identity_exception_handler(_request: Request, exc: AuditIdentityError):
        """Translate audit identity domain errors at the HTTP boundary."""
        untrusted = isinstance(exc, UntrustedAuditIdentityError)
        return JSONResponse(
            status_code=HTTPStatus.FORBIDDEN if untrusted else HTTPStatus.BAD_REQUEST,
            content={"detail": str(exc)},
            headers={ERROR_CODE_HEADER: "REPRESENTED_IDENTITY_NOT_ALLOWED" if untrusted else "INVALID_AUDIT_CONTEXT"},
        )

    @app.exception_handler(DeploymentGuardError)
    async def deployment_guard_exception_handler(_request: Request, exc: DeploymentGuardError):
        """Return a conflict response when a deployment guard rejects an operation."""
        return JSONResponse(
            status_code=HTTPStatus.CONFLICT,
            content={"detail": exc.detail},
        )

    from lfx.exceptions.tweaks import TweakRefusedError

    @app.exception_handler(TweakRefusedError)
    async def tweak_refused_exception_handler(_request: Request, exc: TweakRefusedError):
        """Refused tweaks are a 422 naming the keys, not a silent drop.

        Mirrors the detail shape of the existing output-selection validator so a
        caller parses one error format across the run API.
        """
        return JSONResponse(
            status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
            content={
                "detail": {
                    "error": "Refused tweaks",
                    "code": "TWEAKS_REFUSED",
                    "message": exc.reason,
                    "fields": exc.refused,
                }
            },
        )

    # Add rate limit exception handler
    from slowapi.errors import RateLimitExceeded

    @app.exception_handler(RateLimitExceeded)
    async def rate_limit_exception_handler(request: Request, _exc: RateLimitExceeded):
        """Handle rate limit exceeded errors with structured logging."""
        from langflow.services.rate_limit.service import get_limiter_key

        # Default to 60 seconds for "/minute" window
        retry_after_seconds = "60"

        client_ip = get_limiter_key(request)
        logger.warning(
            "Rate limit exceeded",
            auth_event="rate_limit_exceeded",
            client_ip=client_ip,
            path=request.url.path,
            method=request.method,
        )
        if request.scope.get("endpoint") in (
            connections.complete_connection_oauth,
            connections.bind_connection_oauth_browser,
        ):
            return connections.oauth_rate_limit_response(int(retry_after_seconds))
        return JSONResponse(
            status_code=HTTPStatus.TOO_MANY_REQUESTS,
            content={
                "detail": "Too many requests. Please try again later.",
                "retry_after": retry_after_seconds,
            },
            headers={
                "Retry-After": retry_after_seconds,
            },
        )

    from fastapi.exceptions import ResponseValidationError

    @app.exception_handler(ResponseValidationError)
    async def response_validation_exception_handler(_request: Request, exc: ResponseValidationError):
        """A route returned what its response_model rejects: log it in full, answer generically.

        str(exc) lists each pydantic error with its ``input`` -- the server-side value
        that failed to serialize, or for a missing field the whole object -- then the
        endpoint's file, line and function. The catch-all below sent all of it to the
        client and to telemetry.
        """
        # exc_info renders the full errors to the console and log file; the message is the
        # field OTel log export can carry, so it names the failure without the values.
        await logger.aerror("Response validation failed", exc_info=exc)
        # Telemetry leaves the server. Send a copy that keeps the type, the traceback and
        # the route template, and reduces each error to its type and location. A location
        # is field names, list indexes and dict keys, never the value.
        located = ResponseValidationError(
            [{"type": error.get("type"), "loc": error.get("loc")} for error in exc.errors()],
            endpoint_ctx={"path": exc.endpoint_path} if exc.endpoint_path else None,
        )
        await log_exception_to_telemetry(located.with_traceback(exc.__traceback__), "handler")
        return JSONResponse(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            content={"message": "Internal server error: the response failed validation"},
        )

    @app.exception_handler(Exception)
    async def exception_handler(_request: Request, exc: Exception):
        """Convert uncaught application exceptions into API responses."""
        if isinstance(exc, HTTPException):
            await logger.aerror(f"HTTPException: {exc}", exc_info=exc)
            return JSONResponse(
                status_code=exc.status_code,
                content={"message": str(exc.detail)},
            )
        await logger.aerror(f"unhandled error: {exc}", exc_info=exc)

        await log_exception_to_telemetry(exc, "handler")

        return JSONResponse(
            status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
            content={"message": str(exc)},
        )

    # Instrument this app for HTTP server telemetry (stable semconv + the FastAPI >=0.137
    # lazy-include route patch + instrument_app). The helper lives in lfx so lfx serve
    # instruments its own app the same way.
    instrument_fastapi_app(app)

    add_pagination(app)

    # Add SlowAPI state to app for rate limiting
    from langflow.services.rate_limit import get_rate_limiter

    limiter = get_rate_limiter()
    app.state.limiter = limiter

    # Multiplayer flow-ops measurement (LANGFLOW_OPS_BENCH=1): wraps response middleware and sends.
    from langflow.services.flow_multiplayer import config as flow_multiplayer_config

    if flow_multiplayer_config.bench_enabled():
        from langflow.services.flow_multiplayer.bench import BenchMiddleware

        app.add_middleware(BenchMiddleware)

    # This pure-ASGI scope must wrap every response transformation and send.
    from langflow.services.flow_multiplayer.serialization_response import SerializationResponseMiddleware

    app.add_middleware(SerializationResponseMiddleware)
    return app


def add_sentry_middleware(app: FastAPI) -> None:
    """Attach SentryAsgiMiddleware to the app.

    Only the ASGI middleware is registered here so it is available at request time.
    The actual ``sentry_sdk.init()`` call is deferred to the worker lifespan
    (see ``get_lifespan``) to avoid ghost transactions across pre-fork workers.
    """
    settings = get_settings_service().settings
    if settings.sentry_dsn:
        try:
            from sentry_sdk.integrations.asgi import SentryAsgiMiddleware
        except ImportError:
            logger.warning(
                "LANGFLOW_SENTRY_DSN is set but sentry-sdk is not installed; "
                "SentryAsgiMiddleware will not be added. Install it with: pip install sentry-sdk"
            )
            return
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Failed to import SentryAsgiMiddleware: {e}")
            return

        app.add_middleware(SentryAsgiMiddleware)


def setup_static_files(app: FastAPI, static_files_dir: Path) -> None:
    """Setup the static files directory.

    Args:
        app (FastAPI): FastAPI app.
        static_files_dir (str): Path to the static files directory.
    """
    frontend_html = render_frontend_index((static_files_dir / "index.html").read_text(encoding="utf-8"), app.root_path)

    @app.api_route("/", include_in_schema=False, methods=["GET", "HEAD"])
    @app.api_route("/index.html", include_in_schema=False, methods=["GET", "HEAD"])
    async def frontend_index():
        """Serve the frontend with the prefix selected at backend startup."""
        return HTMLResponse(frontend_html, headers={"Cache-Control": "no-store"})

    # Unknown /api/* GETs must return a JSON 404 instead of the SPA shell.
    # Reserve /api GET/HEAD to force a 404 that the handler below shapes as JSON.
    # Only GET/HEAD are claimed: wrong-method requests to real endpoints still
    # get a native 405, and real API routes are registered earlier so they win.
    @app.api_route("/api/{_path:path}", include_in_schema=False, methods=["GET", "HEAD"])
    async def api_not_found(_path: str):
        """Reject unknown API routes before the frontend catch-all route."""
        raise HTTPException(status_code=404, detail="Not Found")

    # Serve the favicon from an explicit high-priority route instead of relying on
    # the low-priority app.frontend() static route. Browsers request /favicon.ico
    # with an image Accept header, which app.frontend() does not treat as a
    # navigation request; if the file is ever missed there the request falls
    # through to the 404 handler, which returns index.html (HTML) and the browser
    # renders no icon. A dedicated route always answers with the file and the
    # correct media type, or a clean 404 when it is absent, independent of the
    # frontend fallback heuristics.
    favicon_path = static_files_dir / "favicon.ico"

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        """Serve the frontend favicon when the asset exists."""
        if await anyio.Path(favicon_path).exists():
            return FileResponse(favicon_path, media_type="image/x-icon")
        raise HTTPException(status_code=404, detail="Not Found")

    # FastAPI >=0.138 serves the frontend build as low-priority routes: path
    # operations are matched first, static files only if nothing else matched.
    # All client-side routes use the handler below so they receive the same
    # runtime base as the entrypoint, including routes with dotted segments.
    app.frontend("/", directory=str(static_files_dir), fallback=None)

    @app.exception_handler(404)
    async def custom_404_handler(_request, _exc):
        # Return JSON for all API endpoints to prevent HTML responses
        """Return JSON for missing API routes and preserve frontend page handling."""
        path = _request.url.path
        root_path = _request.scope.get("root_path", "").rstrip("/")
        if root_path and path.startswith(f"{root_path}/"):
            path = path[len(root_path) :]
        if path == "/api" or path.startswith("/api/"):
            # Extract detail from HTTPException if available
            detail = _exc.detail if isinstance(_exc, HTTPException) else "Not Found"
            return JSONResponse(
                status_code=404,
                content={**detail, "detail": detail} if isinstance(detail, dict) else {"detail": detail},
            )

        return await frontend_index()


def get_static_files_dir():
    """Get the static files directory relative to Langflow's main.py file."""
    frontend_path = Path(__file__).parent
    return frontend_path / "frontend"


def setup_app(static_files_dir: Path | None = None, *, backend_only: bool = False) -> FastAPI:
    """Setup the FastAPI app."""
    # get the directory of the current file
    if not static_files_dir:
        static_files_dir = get_static_files_dir()

    if not backend_only and (not static_files_dir or not static_files_dir.exists()):
        msg = f"Static files directory {static_files_dir} does not exist."
        raise RuntimeError(msg)
    app = create_app()

    if not backend_only and static_files_dir is not None:
        setup_static_files(app, static_files_dir)
    return app


if __name__ == "__main__":
    import uvicorn

    from langflow.__main__ import get_number_of_workers

    configure()
    uvicorn.run(
        "langflow.main:create_app",
        host="localhost",
        port=7860,
        workers=get_number_of_workers(),
        log_level="error",
        reload=True,
        loop="asyncio",
    )
