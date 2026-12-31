"""Production deployment preflight checks.

When Langflow boots with ``--deployment-profile prod`` (or
``LANGFLOW_DEPLOYMENT_PROFILE=prod``), this module runs a set of fail-loud
infrastructure checks in the CLI parent process *before* any worker is spawned:

- **Required** checks (database, file storage, encryption secret key, vector
  backend) abort the boot when they fail — the process exits non-zero and no
  worker starts, so a misconfigured production deployment never comes up "half
  working". The vector-backend check is satisfied by *any* reachable backend
  (pgVector, OpenSearch or MongoDB Atlas): each backend configured via the environment is
  actively probed, and the check fails only when nothing is configured or every
  configured backend is unreachable.
- **Degraded** checks (telemetry, cache, shared queue) surface reduced
  capabilities. Telemetry only ever warns. Cache and shared queue warn when they
  fall back to their in-process default, but *abort* when an external backend is
  explicitly selected (e.g. LANGFLOW_CACHE_TYPE=redis) yet is unreachable — a
  deployment that asked for a shared backend and did not get one is misconfigured,
  not merely degraded. The operator can unset the backend to boot degraded.

Design notes:

- Every probe is fork-safe. Sync database engines are disposed after use, and
  the cache / queue / storage services are built through their factories as
  *throwaway* instances (never registered in the global service manager) and
  torn down before returning. This matters because on Linux the Gunicorn master
  forks workers *after* ``run()`` completes — a lingering open socket in the
  parent would be inherited by every worker.
- Checks run once, all of them, before any abort: the operator sees every
  problem in a single pass instead of fix-one / restart / hit-the-next.
- ``dev`` (the default profile) never invokes any of this.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import platform
from dataclasses import dataclass
from itertools import takewhile
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import click
from lfx.base.knowledge_bases.backends.mongodb import (
    MongoAtlasErrors,
    read_mongodb_uri_from_env,
    validate_mongodb_uri,
)
from lfx.base.knowledge_bases.backends.opensearch import read_opensearch_url_from_env, validate_opensearch_url
from lfx.log.logger import logger
from lfx.utils.ssrf_protection import SSRFProtectionError

from langflow.cli.progress import ProgressIndicator

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from lfx.services.settings.service import SettingsService

# Env sentinel: set once the preflight has run in this process tree so forked
# workers (which inherit the environment) skip re-running it. This is what keeps
# a multi-worker ``langflow run`` from probing infrastructure N times.
PREFLIGHT_COMPLETED_ENV = "LANGFLOW_PREFLIGHT_COMPLETED"

Status = Literal["ok", "warn", "fail"]
Severity = Literal["required", "degraded"]

# In-process cache/queue backends: selecting one of these (or leaving the
# default) is a degraded-but-allowed configuration. Anything else names an
# external backend (e.g. redis) whose reachability is then required.
_IN_MEMORY_CACHE_TYPES = frozenset({"async", "memory"})
_IN_PROCESS_QUEUE_TYPES = frozenset({"asyncio"})

# Env var that provisions OpenSearch for the whole deployment (the backend's
# default URL variable name; see ``read_opensearch_url_from_env``).
_OPENSEARCH_ENV_VAR = "OPENSEARCH_URL"

# Probe timeouts (seconds). ``_PROBE_CONNECT_TIMEOUT`` is handed to the database
# driver (libpq ``connect_timeout``) so a black-holed host fails fast at the
# socket layer instead of hanging on the OS default. ``_PROBE_TIMEOUT`` is the
# outer asyncio ceiling wrapped around each probe (the whole connect + query, or
# the cache ping) so no single probe can stall the boot indefinitely even if a
# driver ignores its own timeout.
_PROBE_CONNECT_TIMEOUT = 10
_PROBE_TIMEOUT = 15


class PreflightAbortError(Exception):
    """Raised when a required production preflight check fails.

    Callers convert this into a clean process exit: the CLI prints the rendered
    summary and exits non-zero; the FastAPI lifespan hard-exits the worker.
    """


# Map a check status to the ProgressIndicator terminal status used for rendering.
_PROGRESS_STATUS: dict[Status, str] = {"ok": "completed", "warn": "warning", "fail": "failed"}

# Platform-safe summary glyphs (mirror ProgressIndicator's icon set).
if platform.system() == "Windows":
    _OK_ICON, _FAIL_ICON = "+", "x"
else:
    _OK_ICON, _FAIL_ICON = "✓", "✗"


@dataclass(frozen=True)
class CheckResult:
    """Outcome of a single preflight probe."""

    status: Status
    detail: str
    remediation: str = ""


@dataclass(frozen=True)
class PreflightCheck:
    """A named preflight check bound to its async probe function."""

    key: str
    label: str
    severity: Severity
    probe: Callable[[SettingsService], Awaitable[CheckResult]]


@dataclass(frozen=True)
class CheckOutcome:
    """A check paired with the result of running it."""

    check: PreflightCheck
    result: CheckResult


def _short_exc(exc: BaseException) -> str:
    """Return a concise, single-line description of an exception for display."""
    text = str(exc).strip()
    first_line = text.splitlines()[0] if text else exc.__class__.__name__
    return first_line[:200]


def _sanitize_dsn(dsn: str) -> str:
    """Render a database DSN with the password redacted, best-effort."""
    try:
        import sqlalchemy as sa

        return sa.make_url(dsn).render_as_string(hide_password=True)
    except Exception:  # noqa: BLE001 — display helper must never raise
        return dsn


# ---------------------------------------------------------------------------
# Required checks
# ---------------------------------------------------------------------------


async def probe_database(settings_service: SettingsService) -> CheckResult:
    """Require a reachable PostgreSQL application database.

    In prod the database must be PostgreSQL: SQLite is single-node, not shared
    across replicas, and unsupported for production Langflow, so a SQLite (or
    otherwise non-Postgres) ``LANGFLOW_DATABASE_URL`` fails the check *before*
    any connection is attempted. When the URL is Postgres, a throwaway
    connection is opened and closed to prove reachability.
    """
    import sqlalchemy as sa

    from langflow.services.database.service import _normalize_sync_postgres_url

    database_url = settings_service.settings.database_url
    if not database_url:
        return CheckResult(
            "fail",
            "no database configured",
            "Set LANGFLOW_DATABASE_URL to your production PostgreSQL connection string.",
        )

    sync_url = _normalize_sync_postgres_url(database_url)
    try:
        backend = sa.make_url(sync_url).get_backend_name()
    except Exception:  # noqa: BLE001 — an unparseable URL is a failed check, not a crash
        backend = ""
    if backend != "postgresql":
        described = backend or "an unrecognized database"
        return CheckResult(
            "fail",
            f"production requires a PostgreSQL database, but LANGFLOW_DATABASE_URL is {described}",
            "Set LANGFLOW_DATABASE_URL to a PostgreSQL connection string (postgresql://...). SQLite is "
            "single-node and not shared across replicas, so it is not supported in prod.",
        )

    def _connect() -> str:
        engine = sa.create_engine(sync_url, connect_args={"connect_timeout": _PROBE_CONNECT_TIMEOUT})
        try:
            with engine.connect() as conn:
                conn.execute(sa.text("SELECT 1"))
        finally:
            engine.dispose()
        return _sanitize_dsn(database_url)

    remediation = (
        "Verify the database is running and LANGFLOW_DATABASE_URL is correct (host, port, credentials, network)."
    )
    try:
        target = await asyncio.wait_for(asyncio.to_thread(_connect), timeout=_PROBE_TIMEOUT)
    except asyncio.TimeoutError:
        return CheckResult("fail", f"could not connect (timed out after {_PROBE_TIMEOUT}s)", remediation)
    except Exception as exc:  # noqa: BLE001 — any driver/network error is a failed check
        return CheckResult("fail", f"could not connect ({_short_exc(exc)})", remediation)
    return CheckResult("ok", f"reachable ({target})")


async def probe_storage(settings_service: SettingsService) -> CheckResult:
    """Require an external object store in prod and probe its readiness.

    Backend-agnostic: builds the configured storage backend through its factory
    (as a throwaway, off the global service manager) and delegates to
    ``StorageService.check_readiness()``.
    """
    raw_storage_type = settings_service.settings.storage_type or "local"
    if raw_storage_type.strip().lower() == "local":
        return CheckResult(
            "fail",
            "local filesystem storage is not allowed in prod",
            "Set LANGFLOW_STORAGE_TYPE=s3 (or another external object store) so files "
            "persist and are shared across replicas.",
        )

    from langflow.services.session.service import SessionService
    from langflow.services.storage.factory import StorageServiceFactory
    from langflow.services.storage.local import LocalStorageService

    # session_service is unused by check_readiness; a throwaway keeps this probe
    # off the global service manager so nothing is inherited across fork.
    storage_service = StorageServiceFactory().create(
        session_service=SessionService(cache_service=None),
        settings_service=settings_service,
    )
    try:
        # The factory does not raise on an unrecognized storage_type: it logs a
        # warning and silently returns LocalStorageService (gcs, a typo, "s3 "
        # with a stray space, etc. all land here). In prod that fallback must
        # fail loud rather than pass the check as a writable local directory.
        if isinstance(storage_service, LocalStorageService):
            return CheckResult(
                "fail",
                f"unsupported storage backend '{raw_storage_type}' — the storage factory fell back to "
                "local filesystem storage, which is not allowed in prod",
                "Set LANGFLOW_STORAGE_TYPE to a supported external object store (e.g. s3). Check for "
                "typos or stray whitespace in the value.",
            )
        readiness = await storage_service.check_readiness()
    finally:
        with contextlib.suppress(Exception):
            await storage_service.teardown()

    if readiness.ok:
        return CheckResult("ok", f"{readiness.backend} {readiness.detail}")

    remediations = {
        "no-credentials": "Provide credentials via environment variables or an instance role.",
        "bucket-missing": "Create the bucket or fix LANGFLOW_OBJECT_STORAGE_BUCKET_NAME.",
        "access-denied": "Grant the credentials read/write access to the bucket.",
        "unreachable": "Verify network egress to the object storage endpoint.",
        "unwritable": "Ensure the configured storage path is writable.",
    }
    return CheckResult(
        "fail",
        readiness.detail,
        remediations.get(readiness.reason, "Verify the storage backend configuration and credentials."),
    )


_SYMMETRIC_FALLBACK_HINT = (
    "Fix LANGFLOW_SECRET_KEY_FALLBACKS: list only usable keys, separated by commas, and remove "
    "any entry that is the same as LANGFLOW_SECRET_KEY."
)
_PUBLIC_FALLBACK_HINT = (
    "Fix LANGFLOW_PUBLIC_KEY_FALLBACKS: list only PEM-encoded RSA public keys, concatenated, and remove "
    "any that is the same as the active public key."
)
_SECRET_KEY_MODE_HINT = (
    "Fix LANGFLOW_SECRET_KEY_MODE: legacy mode cannot be combined with a token-signing key. Remove "  # noqa: S105
    "LANGFLOW_TOKEN_SIGNING_KEY, or set LANGFLOW_SECRET_KEY_MODE=derived."
)
_TOKEN_SIGNING_FALLBACK_HINT = (
    "Fix LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS: remove any entry that is the same as the active token-signing "  # noqa: S105
    "key, which is LANGFLOW_TOKEN_SIGNING_KEY when it is set and LANGFLOW_SECRET_KEY when it is not."
)
# Keyed by the variable a keyring error names; when it names none, the hint covers both fallback variables.
_FALLBACK_HINTS = {
    "LANGFLOW_SECRET_KEY_FALLBACKS": _SYMMETRIC_FALLBACK_HINT,
    "LANGFLOW_PUBLIC_KEY_FALLBACKS": _PUBLIC_FALLBACK_HINT,
    "LANGFLOW_SECRET_KEY_MODE": _SECRET_KEY_MODE_HINT,
    "LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS": _TOKEN_SIGNING_FALLBACK_HINT,
}
_EITHER_FALLBACK_HINT = (
    "Fix LANGFLOW_SECRET_KEY_FALLBACKS and LANGFLOW_PUBLIC_KEY_FALLBACKS. In the first, list only usable keys, "
    "separated by commas, and remove any entry that is the same as LANGFLOW_SECRET_KEY. In the second, list only "
    "PEM-encoded RSA public keys, concatenated, and remove any that is the same as the active public key."
)


async def probe_secret_key(settings_service: SettingsService) -> CheckResult:
    """Require a usable operator-supplied encryption secret key (not auto-generated).

    Reads provenance from the environment because the materialized settings
    value is indistinguishable between env-supplied, file-loaded, and
    per-boot auto-generated keys.
    """
    secret_key = os.environ.get("LANGFLOW_SECRET_KEY", "")
    if secret_key.strip():
        from cryptography.fernet import Fernet

        from langflow.services.auth.utils import ensure_fernet_key

        try:
            Fernet(ensure_fernet_key(secret_key))
        except ValueError as exc:
            return CheckResult(
                "fail",
                f"operator-supplied but unusable ({_short_exc(exc)})",
                "Set LANGFLOW_SECRET_KEY to a URL-safe base64-encoded 32-byte key, such as the output of "
                "Fernet.generate_key(), and use the same value in every replica.",
            )
        from langflow.services.auth import keyring

        try:
            keyring.validate(settings_service)
        except keyring.KeyringError as exc:
            return CheckResult("fail", str(exc), _FALLBACK_HINTS.get(exc.setting or "", _EITHER_FALLBACK_HINT))
        return CheckResult("ok", "operator-supplied (LANGFLOW_SECRET_KEY)")

    config_dir = settings_service.settings.config_dir
    secret_file = Path(config_dir) / "secret_key" if config_dir else None
    if secret_file is not None and secret_file.exists():
        return CheckResult(
            "fail",
            "secret key is node-local (config_dir/secret_key), not shared across replicas",
            "Set LANGFLOW_SECRET_KEY to a fixed value in every replica so JWTs and encrypted "
            "variables stay valid across pods and restarts.",
        )
    return CheckResult(
        "fail",
        "secret key is auto-generated per boot",
        "Set LANGFLOW_SECRET_KEY to a URL-safe base64-encoded 32-byte key, such as the output of "
        "Fernet.generate_key(), and use the same value in every replica.",
    )


class _VectorExtensionMissingError(Exception):
    """Raised internally when Postgres is reachable but the pgvector extension is absent."""


async def probe_pgvector(_settings_service: SettingsService) -> CheckResult:
    """Verify pgVector: connection string present, reachable, and extension installed.

    pgVector is a mandated, Langflow-owned production dependency, so this is an
    active probe rather than a presence check.
    """
    from lfx.base.knowledge_bases.backends.postgres import (
        _normalize_driver,
        read_connection_string_from_env,
    )

    dsn = read_connection_string_from_env()
    if not dsn:
        return CheckResult(
            "fail",
            "PGVECTOR_CONNECTION_STRING is not set",
            "Set PGVECTOR_CONNECTION_STRING to the pgvector Postgres connection string (required in prod).",
        )

    def _probe() -> None:
        import sqlalchemy as sa

        engine = sa.create_engine(_normalize_driver(dsn), connect_args={"connect_timeout": _PROBE_CONNECT_TIMEOUT})
        try:
            with engine.connect() as conn:
                conn.execute(sa.text("SELECT 1"))
                row = conn.execute(sa.text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")).first()
                if row is None:
                    raise _VectorExtensionMissingError
        finally:
            engine.dispose()

    try:
        await asyncio.wait_for(asyncio.to_thread(_probe), timeout=_PROBE_TIMEOUT)
    except _VectorExtensionMissingError:
        return CheckResult(
            "fail",
            "reachable, but the 'vector' extension is not installed",
            "Enable pgvector on the target database: CREATE EXTENSION vector;",
        )
    except asyncio.TimeoutError:
        return CheckResult(
            "fail",
            f"could not reach pgvector Postgres (timed out after {_PROBE_TIMEOUT}s)",
            "Verify PGVECTOR_CONNECTION_STRING (host, port, credentials, network).",
        )
    except Exception as exc:  # noqa: BLE001 — any driver/network error is a failed check
        return CheckResult(
            "fail",
            f"could not reach pgvector Postgres ({_short_exc(exc)})",
            "Verify PGVECTOR_CONNECTION_STRING (host, port, credentials, network).",
        )
    return CheckResult("ok", "reachable, 'vector' extension present")


class _OptionalDependencyMissingError(Exception):
    """Raised when an env-configured backend's client library is not installed.

    Carries the pip-installable name so the probe can render a precise
    remediation ("configured but the client isn't installed").
    """


async def probe_opensearch() -> CheckResult | None:
    """Active probe of an OpenSearch cluster configured via env, or ``None``.

    Returns ``None`` when ``OPENSEARCH_URL`` is unset — the orchestrator reads
    that as "not configured". When it is set, a throwaway ``opensearch-py``
    client runs ``client.info()`` (the same liveness call the backend's
    ``test_connection`` uses) and is closed before returning, so no socket is
    inherited across the gunicorn fork.

    Only the default env-var names are read (``OPENSEARCH_URL`` +
    ``OPENSEARCH_USERNAME`` / ``OPENSEARCH_PASSWORD``): the variable service and
    per-KB ``backend_config`` overrides do not exist this early in boot. TLS
    verification is fixed to the URL scheme (``https`` verifies certificates), so
    a cluster behind a private CA that is only reachable through a per-KB
    ``verify_certs`` override cannot pass this probe.
    """
    url = read_opensearch_url_from_env()
    if not url:
        return None

    username = os.environ.get("OPENSEARCH_USERNAME", "").strip() or None
    password = os.environ.get("OPENSEARCH_PASSWORD", "").strip() or None
    # Mirror the backend's default: the URL scheme implies SSL, and cert
    # verification tracks SSL. There is no backend_config to override it here.
    scheme = url.split("://", 1)[0].lower() if "://" in url else ""
    use_ssl = scheme != "http"

    def _probe() -> None:
        try:
            from opensearchpy import OpenSearch
            from opensearchpy.exceptions import AuthorizationException
        except ImportError as exc:
            msg = "opensearch-py"
            raise _OptionalDependencyMissingError(msg) from exc

        http_auth = (username, password) if username and password else None
        client = OpenSearch(
            hosts=[url],
            http_auth=http_auth,
            use_ssl=use_ssl,
            verify_certs=use_ssl,
            timeout=_PROBE_CONNECT_TIMEOUT,
        )
        try:
            # A 403 on cluster:monitor/main (AuthorizationException) still proves
            # DNS, TLS, the connection, and credential auth all succeeded — a
            # least-privilege, index-scoped account is reachable. A bad password
            # raises AuthenticationException instead, which propagates as a fail.
            with contextlib.suppress(AuthorizationException):
                client.info()
        finally:
            with contextlib.suppress(Exception):
                client.close()

    async def _validate_and_probe() -> None:
        # Same destination gates the runtime backend runs before every KB/MB
        # operation (SSRF policy + KB allow-list). Without this the boot would
        # report a cluster healthy that every create request then refuses.
        await validate_opensearch_url(url, _OPENSEARCH_ENV_VAR, "environment")
        await asyncio.to_thread(_probe)

    try:
        await asyncio.wait_for(_validate_and_probe(), timeout=_PROBE_TIMEOUT)
    except SSRFProtectionError as exc:
        return CheckResult(
            "fail",
            f"OpenSearch destination is blocked by the SSRF policy ({_short_exc(exc)})",
            "Add the OpenSearch host to LANGFLOW_SSRF_ALLOWED_HOSTS (the runtime applies the same policy to "
            "every knowledge base and memory base operation), or point OPENSEARCH_URL at an allowed host.",
        )
    except _OptionalDependencyMissingError as exc:
        return CheckResult(
            "fail",
            f"OPENSEARCH_URL is set but the OpenSearch client is not installed ({exc})",
            "Install the 'opensearch' extras (opensearch-py), or unset OPENSEARCH_URL if this "
            "deployment does not use OpenSearch.",
        )
    except asyncio.TimeoutError:
        return CheckResult(
            "fail",
            f"could not reach OpenSearch (timed out after {_PROBE_TIMEOUT}s)",
            "Verify OPENSEARCH_URL (host, port, network) and the OPENSEARCH_USERNAME/PASSWORD credentials.",
        )
    except Exception as exc:  # noqa: BLE001 — any driver/network/TLS error is a failed check
        return CheckResult(
            "fail",
            f"could not reach OpenSearch ({_short_exc(exc)})",
            "Verify OPENSEARCH_URL, credentials, and the TLS configuration (scheme and certificates; the "
            "preflight verifies certificates for https and cannot use a per-KB verify_certs override).",
        )
    return CheckResult("ok", "OpenSearch reachable")


async def probe_mongodb() -> CheckResult | None:
    """Ping the MongoDB Atlas cluster in ``MONGODB_ATLAS_URI``, or return ``None`` when it is unset.

    Like ``probe_opensearch``, only the env var is read (no variable service this early in
    boot), the runtime's destination gates run first, and the client is closed before return.
    """
    uri = read_mongodb_uri_from_env()
    if not uri:
        return None

    async def _validate_and_ping() -> None:
        await asyncio.to_thread(validate_mongodb_uri, uri, "MONGODB_ATLAS_URI", "environment")
        try:
            from pymongo import AsyncMongoClient
        except ImportError as exc:
            msg = "pymongo"
            raise _OptionalDependencyMissingError(msg) from exc
        client = AsyncMongoClient(uri, serverSelectionTimeoutMS=_PROBE_CONNECT_TIMEOUT * 1000)
        try:
            await client.admin.command("ping")
        finally:
            await client.close()

    try:
        await asyncio.wait_for(_validate_and_ping(), timeout=_PROBE_TIMEOUT)
    except _OptionalDependencyMissingError:
        return CheckResult(
            "fail",
            "MONGODB_ATLAS_URI is set but pymongo is not installed",
            "Install the 'mongodb' extra (pymongo), or unset MONGODB_ATLAS_URI.",
        )
    except Exception as exc:  # noqa: BLE001 — every config, network or auth error is a failed check
        # The message below sends the operator to the server log, so the raw error goes there.
        # pymongo errors name hosts and codes, never the password.
        await logger.awarning("MongoDB Atlas preflight failed: %s: %s", type(exc).__name__, exc)
        # MongoAtlasErrors.explain never echoes the URI, so the password can't reach the boot log.
        return CheckResult("fail", "could not reach MongoDB Atlas", MongoAtlasErrors.explain(exc))
    return CheckResult("ok", "MongoDB Atlas reachable")


async def probe_vector_backend(settings_service: SettingsService) -> CheckResult:
    """Require at least one *reachable* vector-store backend in prod.

    pgVector is Langflow's default production vector store, but a deployment that
    provisions OpenSearch or MongoDB Atlas instead should boot without a pgVector connection
    string (new KBs then default to that store — see ``resolve_default_kb_backend``).
    Every backend configured via the server environment is actively probed
    (throwaway client, torn down before returning), and the verdict is:

    - **No backend configured** → ``fail``: a prod boot with no vector backend is
      a misconfiguration (and would leave new KBs on host-local SQLite).
    - **All configured backends unreachable** → ``fail``.
    - **The default backend unreachable** → ``fail`` even when a sibling is
      healthy: the default is picked from env presence alone (pgVector when
      ``PGVECTOR_CONNECTION_STRING`` is set, else OpenSearch, else MongoDB Atlas), so every KB/MB
      created without an explicit backend would target the broken one.
    - **Default reachable** → ``ok``, or ``warn`` when a non-default configured
      backend failed its probe (the operator still sees the broken sibling).

    Detection is env-only: the probe runs before the database — and therefore the
    variable service — exists, so DB-stored credentials and per-KB
    ``backend_config`` variable-name overrides are invisible here. A backend
    provisioned only through the UI variable store must still keep its default
    env var set (or keep another backend configured) to be verified at boot.
    """
    from lfx.base.knowledge_bases.backends.base import BackendType
    from lfx.base.knowledge_bases.backends.postgres import read_connection_string_from_env, resolve_default_kb_backend

    # (display name, CheckResult) for each backend that is configured via env.
    results: list[tuple[str, CheckResult]] = []
    if read_connection_string_from_env():
        results.append(("pgVector", await probe_pgvector(settings_service)))
    opensearch_result = await probe_opensearch()
    if opensearch_result is not None:
        results.append(("OpenSearch", opensearch_result))
    mongodb_result = await probe_mongodb()
    if mongodb_result is not None:
        results.append(("MongoDB Atlas", mongodb_result))

    if not results:
        return CheckResult(
            "fail",
            "no vector backend configured",
            "Configure at least one vector backend before booting in prod: set "
            "PGVECTOR_CONNECTION_STRING (pgVector, the default), OPENSEARCH_URL (OpenSearch) or "
            "MONGODB_ATLAS_URI (MongoDB Atlas).",
        )

    healthy = [name for name, result in results if result.status == "ok"]
    unhealthy = [(name, result) for name, result in results if result.status != "ok"]
    remediation = " ".join(dict.fromkeys(result.remediation for _, result in unhealthy if result.remediation))

    if not healthy:
        detail = "; ".join(f"{name} ({result.detail})" for name, result in unhealthy)
        return CheckResult("fail", f"all configured vector backends are unreachable: {detail}", remediation)

    # New KBs/MBs with no explicit backend resolve to the *default* backend from
    # env presence alone. If that one is down, every default create fails even
    # though a sibling is healthy, so the boot must not report success.
    default_name = {
        BackendType.POSTGRES.value: "pgVector",
        BackendType.OPENSEARCH.value: "OpenSearch",
        BackendType.MONGODB.value: "MongoDB Atlas",
    }[resolve_default_kb_backend()]
    default_result = dict(results)[default_name]
    if default_result.status != "ok":
        # ``results`` is in the order the default is picked, so every store before the first
        # reachable one has to go before that one becomes the default.
        env_vars = {
            "pgVector": "PGVECTOR_CONNECTION_STRING",
            "OpenSearch": _OPENSEARCH_ENV_VAR,
            "MongoDB Atlas": "MONGODB_ATLAS_URI",
        }
        ahead = [env_vars[name] for name, _ in takewhile(lambda item: item[0] != healthy[0], results)]
        return CheckResult(
            "fail",
            f"default vector backend {default_name} is unreachable ({default_result.detail}); "
            f"{', '.join(healthy)} is reachable but new knowledge bases and memory bases default to {default_name}",
            f"{default_result.remediation} Or unset {' and '.join(ahead)} so {healthy[0]} becomes the default.",
        )

    if unhealthy:
        broken = "; ".join(f"{name} unhealthy ({result.detail})" for name, result in unhealthy)
        return CheckResult("warn", f"{', '.join(healthy)} reachable; {broken}", remediation)

    return CheckResult("ok", f"{', '.join(healthy)} reachable")


# ---------------------------------------------------------------------------
# Degraded checks (warn only)
# ---------------------------------------------------------------------------


_MCP_SERVING_POSTURE: tuple[tuple[str, bool, str], ...] = (
    ("skip_mcp_auto_init", True, "LANGFLOW_SKIP_MCP_AUTO_INIT"),
    ("add_projects_to_mcp_servers", False, "LANGFLOW_ADD_PROJECTS_TO_MCP_SERVERS"),
    ("mcp_composer_enabled", False, "LANGFLOW_MCP_COMPOSER_ENABLED"),
    ("mcp_servers_locked", True, "LANGFLOW_MCP_SERVERS_LOCKED"),
    ("mcp_sse_enabled", False, "LANGFLOW_MCP_SSE_ENABLED"),
    ("mcp_server_interpreter_hardening", True, "LANGFLOW_MCP_SERVER_INTERPRETER_HARDENING"),
    ("mcp_server_docker_hardening", True, "LANGFLOW_MCP_SERVER_DOCKER_HARDENING"),
    ("ssrf_protection_enabled", True, "LANGFLOW_SSRF_PROTECTION_ENABLED"),
    ("connector_ssrf_validation_enabled", True, "LANGFLOW_CONNECTOR_SSRF_VALIDATION_ENABLED"),
    ("connector_ssrf_allow_loopback", False, "LANGFLOW_CONNECTOR_SSRF_ALLOW_LOOPBACK"),
    ("disable_track_apikey_usage", True, "LANGFLOW_DISABLE_TRACK_APIKEY_USAGE"),
)


async def probe_mcp_posture(settings_service: SettingsService) -> CheckResult:
    """Report MCP knobs left at a single-tenant default on a production boot.

    Each of these defaults to the permissive value, so a multi-tenant serving plane must
    override eleven settings by hand and nothing tells the operator when one is missed.
    Degraded rather than required on purpose: promoting it to a boot failure would break
    every existing ``prod`` deployment that has not adopted the list. The deploy job is
    the right place to make the same list a hard precondition.
    """
    settings = settings_service.settings
    if not settings.mcp_server_enabled:
        return CheckResult("ok", "MCP server disabled (LANGFLOW_MCP_SERVER_ENABLED=false)")

    unsafe = [env for attr, expected, env in _MCP_SERVING_POSTURE if getattr(settings, attr, expected) != expected]
    if settings.mcp_server_allowed_packages is None:
        unsafe.append("LANGFLOW_MCP_SERVER_ALLOWED_PACKAGES")
    # Unset means the built-in runtime-family env policy is the only env control. That policy is
    # deny-by-default and blocks the known loader/interpreter/package-source families, but a
    # multi-tenant plane should pin the exact env names its servers may set.
    if getattr(settings, "mcp_server_env_allowlist", None) is None:
        unsafe.append("LANGFLOW_MCP_SERVER_ENV_ALLOWLIST")

    if not unsafe:
        return CheckResult("ok", "hardened for multi-tenant serving")

    return CheckResult(
        "warn",
        f"{len(unsafe)} setting(s) at a single-tenant default: {', '.join(unsafe)}",
        remediation="Set each listed variable to its multi-tenant-safe value, or set "
        "LANGFLOW_MCP_SERVER_ENABLED=false if this plane does not serve MCP.",
    )


async def probe_telemetry(settings_service: SettingsService) -> CheckResult:
    """Config-only telemetry check (no outbound network call at boot)."""
    if settings_service.settings.do_not_track:
        return CheckResult(
            "warn",
            "disabled (LANGFLOW_DO_NOT_TRACK) — usage analytics will not be reported",
        )
    return CheckResult("ok", "enabled")


async def probe_cache(settings_service: SettingsService) -> CheckResult:
    """Cache reachability.

    - In-memory default (async/memory) → warn (single-instance fallback).
    - External backend selected (redis) and reachable → ok.
    - External backend selected but unreachable → fail (aborts the boot). The
      operator must fix the backend or unset LANGFLOW_CACHE_TYPE to fall back.

    The Redis cache is built as a throwaway and torn down before returning so
    no fork-unsafe connection is retained in the parent.
    """
    cache_type = (settings_service.settings.cache_type or "async").lower()
    if cache_type in _IN_MEMORY_CACHE_TYPES:
        return CheckResult(
            "warn",
            f"no external cache selected — falls back to an in-memory cache ('{cache_type}'); "
            "not shared across pods, so multi-replica deployments run with isolated, "
            "single-instance cache semantics",
            "Set LANGFLOW_CACHE_TYPE=redis (with LANGFLOW_REDIS_* / LANGFLOW_REDIS_URL) for a "
            "cache shared across replicas.",
        )

    from langflow.services.cache.factory import CacheServiceFactory
    from langflow.services.cache.service import RedisCache

    cache_service = CacheServiceFactory().create(settings_service)
    # Ping the Redis client directly rather than via is_connected(): the latter
    # logs a full traceback on failure, which is noise here since we render our
    # own concise result below.
    connected = False
    try:
        client = getattr(cache_service, "_client", None)
        if isinstance(cache_service, RedisCache) and client is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client.ping(), timeout=_PROBE_TIMEOUT)
                connected = True
    finally:
        teardown = getattr(cache_service, "teardown", None)
        if teardown is not None:
            with contextlib.suppress(Exception):
                await teardown()

    if connected:
        return CheckResult("ok", f"{cache_type} reachable")
    return CheckResult(
        "fail",
        f"cache backend '{cache_type}' selected (LANGFLOW_CACHE_TYPE) but unreachable",
        "Start the cache backend / fix LANGFLOW_REDIS_* settings, or unset LANGFLOW_CACHE_TYPE "
        "to boot with a degraded in-memory cache.",
    )


async def probe_shared_queue(settings_service: SettingsService) -> CheckResult:
    """Shared job-queue reachability.

    - In-process default (asyncio) → warn (per-pod fallback).
    - External backend selected (redis) and reachable → ok.
    - External backend selected but unreachable → fail (aborts the boot). The
      operator must fix the backend or unset LANGFLOW_JOB_QUEUE_TYPE to fall back.
    """
    queue_type = (settings_service.settings.job_queue_type or "asyncio").lower()
    if queue_type in _IN_PROCESS_QUEUE_TYPES:
        return CheckResult(
            "warn",
            f"no external queue selected — falls back to the in-process '{queue_type}' queue; "
            "jobs are per-pod, so horizontal scaling will not distribute work across replicas",
            "Set LANGFLOW_JOB_QUEUE_TYPE=redis (with LANGFLOW_REDIS_QUEUE_* settings) so jobs are "
            "shared across replicas.",
        )

    from langflow.services.job_queue.factory import JobQueueServiceFactory
    from langflow.services.job_queue.service import RedisJobQueueService

    # is_connected() on an unstarted service uses a temporary client it closes
    # itself, so this throwaway retains no connection.
    queue_service = JobQueueServiceFactory().create(settings_service)
    if isinstance(queue_service, RedisJobQueueService):
        if await queue_service.is_connected():
            return CheckResult("ok", f"redis reachable ({queue_service.connection_target})")
        return CheckResult(
            "fail",
            f"queue backend 'redis' selected (LANGFLOW_JOB_QUEUE_TYPE) but unreachable at "
            f"{queue_service.connection_target}",
            "Start Redis / fix LANGFLOW_REDIS_QUEUE_* settings, or unset LANGFLOW_JOB_QUEUE_TYPE "
            "to boot with the degraded in-process queue.",
        )
    return CheckResult("ok", f"reachable ({queue_type})")


# ---------------------------------------------------------------------------
# Registry + runner
# ---------------------------------------------------------------------------

REQUIRED_CHECKS: list[PreflightCheck] = [
    PreflightCheck("database", "Database service", "required", probe_database),
    PreflightCheck("storage", "File storage", "required", probe_storage),
    PreflightCheck("secret_key", "Encryption secret key", "required", probe_secret_key),
    PreflightCheck("vector_backend", "Vector backend", "required", probe_vector_backend),
]

DEGRADED_CHECKS: list[PreflightCheck] = [
    PreflightCheck("mcp_posture", "MCP serving posture", "degraded", probe_mcp_posture),
    PreflightCheck("telemetry", "Telemetry", "degraded", probe_telemetry),
    PreflightCheck("cache", "Cache service", "degraded", probe_cache),
    PreflightCheck("shared_queue", "Shared queue (Redis)", "degraded", probe_shared_queue),
]

ALL_CHECKS: list[PreflightCheck] = REQUIRED_CHECKS + DEGRADED_CHECKS


async def _probe_safely(check: PreflightCheck, settings_service: SettingsService) -> CheckResult:
    """Run a probe, converting an *unexpected* crash into a result by severity.

    The abort decision is driven by the returned status: any ``fail`` aborts the
    boot, whichever section the check lives in (this is what lets a degraded
    check like cache/queue hard-fail when its external backend is unreachable).

    Severity only governs the fallback for an unexpected exception: a required
    check that crashes fails the boot, while a degraded check that crashes is
    downgraded to a warning — an internal probe bug should not abort on a
    subsystem that is merely advisory.
    """
    try:
        return await check.probe(settings_service)
    except Exception as exc:  # noqa: BLE001 — a probe crash must not crash the runner
        await logger.adebug(f"Preflight check '{check.key}' raised: {exc!r}")
        status: Status = "fail" if check.severity == "required" else "warn"
        return CheckResult(status, f"check error ({_short_exc(exc)})", "See logs for details.")


async def collect_outcomes(
    settings_service: SettingsService,
    *,
    checks: list[PreflightCheck] | None = None,
) -> list[CheckOutcome]:
    """Run the given checks (default: all) and return their outcomes. No rendering."""
    selected = checks if checks is not None else ALL_CHECKS
    return [CheckOutcome(check, await _probe_safely(check, settings_service)) for check in selected]


def summarize(outcomes: list[CheckOutcome]) -> bool:
    """Return True when no check failed (boot may continue).

    Any ``fail`` aborts — required checks, and degraded checks whose explicitly
    selected external backend is unreachable.
    """
    return not any(o.result.status == "fail" for o in outcomes)


def _echo_warning_remediations(outcomes: list[CheckOutcome]) -> None:
    """Print what to do about each warning, so a degraded boot is actionable."""
    for outcome in outcomes:
        if outcome.result.status == "warn" and outcome.result.remediation:
            click.echo(click.style(f"  • {outcome.check.label}: {outcome.result.remediation}", fg="yellow"))


def _render_summary(outcomes: list[CheckOutcome]) -> bool:
    """Print the final verdict and remediation list. Returns True if boot may continue."""
    fails = [o for o in outcomes if o.result.status == "fail"]
    passed = sum(1 for o in outcomes if o.result.status == "ok")
    warnings = sum(1 for o in outcomes if o.result.status == "warn")

    click.echo()
    if not fails:
        icon = click.style(_OK_ICON, fg="green", bold=True)
        click.echo(f"{icon} Preflight passed — {passed} OK, {warnings} warning(s). Continuing boot.")
        _echo_warning_remediations(outcomes)
        return True

    icon = click.style(_FAIL_ICON, fg="red", bold=True)
    count = len(fails)
    plural = "s" if count > 1 else ""
    click.echo(
        click.style(
            f"{icon} Preflight failed — {count} check{plural} did not pass. Aborting boot.",
            fg="red",
            bold=True,
        )
    )
    for outcome in fails:
        remediation = outcome.result.remediation or "See logs for details."
        click.echo(click.style(f"  • {outcome.check.label}: {remediation}", fg="red"))
    _echo_warning_remediations(outcomes)
    return False


async def _execute_and_render(settings_service: SettingsService, *, verbose: bool) -> list[CheckOutcome]:
    """Run every check with the procedural display and return their outcomes."""
    profile = settings_service.settings.deployment_profile
    click.echo()
    click.echo(click.style(f"Deployment profile: {profile} — running production preflight", fg="cyan", bold=True))

    outcomes: list[CheckOutcome] = []
    for section_title, checks in (("Required services", REQUIRED_CHECKS), ("Degraded services", DEGRADED_CHECKS)):
        click.echo()
        click.echo(click.style(section_title, bold=True))
        indicator = ProgressIndicator(verbose=verbose)
        for check in checks:
            indicator.add_step(check.label, indent="  ")
        for idx, check in enumerate(checks):
            indicator.start_step(idx)
            result = await _probe_safely(check, settings_service)
            indicator.complete_step(idx, status=_PROGRESS_STATUS[result.status], detail=result.detail)
            outcomes.append(CheckOutcome(check, result))

    return outcomes


async def ensure_production_preflight(settings_service: SettingsService, *, verbose: bool = False) -> None:
    """Run the production preflight once, from any entrypoint.

    This is the single enforcement point reached by every startup route: the CLI
    ``run`` command calls it before forking, and the FastAPI lifespan calls it so
    routes that bypass the CLI (``make backend``, direct ``uvicorn --factory``,
    raw Gunicorn) are still covered.

    It is a no-op unless ``deployment_profile == 'prod'`` and is idempotent across
    a process tree: the first caller sets ``LANGFLOW_PREFLIGHT_COMPLETED=1`` in the
    environment, which forked workers inherit, so the checks run exactly once on a
    multi-worker ``langflow run`` deployment.

    Raises:
        PreflightAbortError: if any check fails — a required check, or a degraded
            check whose explicitly selected external backend is unreachable.
            Callers translate this into a clean process exit (the CLI prints and
            exits 1; the lifespan hard-exits).
    """
    if settings_service.settings.deployment_profile != "prod":
        return
    if os.environ.get(PREFLIGHT_COMPLETED_ENV) == "1":
        return

    outcomes = await _execute_and_render(settings_service, verbose=verbose)
    # Mark done before deciding: on the pass path forked workers must skip; on the
    # fail path the process exits anyway, so the flag is harmless.
    os.environ[PREFLIGHT_COMPLETED_ENV] = "1"

    if not _render_summary(outcomes):
        failed = [o.check.key for o in outcomes if o.result.status == "fail"]
        msg = f"Production preflight failed: {', '.join(failed)}"
        raise PreflightAbortError(msg)


def run_production_preflight(settings_service: SettingsService, *, verbose: bool = False) -> bool:
    """Synchronous entrypoint for the CLI.

    Runs the production preflight and returns True when boot may continue, or
    False when a required check failed (the caller should abort). Safe to call
    for any profile: it no-ops unless the profile is ``prod``.
    """
    try:
        asyncio.run(ensure_production_preflight(settings_service, verbose=verbose))
    except PreflightAbortError:
        return False
    return True
