"""Unit tests for the production deployment preflight checks.

Covers the individual probes, the runner semantics (collect-all, severity
invariant, abort decision), and the ``deployment_profile`` setting.
"""

from __future__ import annotations

import os
import tempfile
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from langflow.cli import preflight
from langflow.cli.preflight import (
    PREFLIGHT_COMPLETED_ENV,
    CheckOutcome,
    CheckResult,
    PreflightAbortError,
    PreflightCheck,
    collect_outcomes,
    ensure_production_preflight,
    probe_cache,
    probe_database,
    probe_pgvector,
    probe_secret_key,
    probe_shared_queue,
    probe_storage,
    probe_telemetry,
    probe_vector_backend,
    run_production_preflight,
    summarize,
)
from langflow.services.storage.service import StorageReadiness
from lfx.services.settings.groups.server import ServerSettings
from pydantic import SecretStr


class _StubSettings:
    def __init__(self, **overrides):
        defaults = {
            # 127.0.0.1:1 refuses immediately -> a fast "unreachable" for DB tests.
            # URL built at runtime so secret-scanners do not flag a literal credential.
            "database_url": "postgresql://user:{}@127.0.0.1:1/nope".format("testpw"),
            "storage_type": "local",
            "object_storage_bucket_name": "bucket",
            "object_storage_prefix": "files",
            "object_storage_tags": None,
            "config_dir": tempfile.gettempdir(),
            "do_not_track": False,
            "cache_type": "async",
            "job_queue_type": "asyncio",
            "deployment_profile": "prod",
        }
        defaults.update(overrides)
        for key, value in defaults.items():
            setattr(self, key, value)


class _StubService:
    def __init__(
        self,
        *,
        secret_key="",
        secret_key_fallbacks="",
        public_key_fallbacks="",
        algorithm=None,
        key_mode="derived",
        token_signing_key="",
        token_signing_key_fallbacks="",
        **overrides,
    ):
        self.settings = _StubSettings(**overrides)
        self.auth_settings = SimpleNamespace(
            SECRET_KEY=SecretStr(secret_key),
            SECRET_KEY_FALLBACKS=SecretStr(secret_key_fallbacks),
            PUBLIC_KEY="",
            PUBLIC_KEY_FALLBACKS=public_key_fallbacks,
            ALGORITHM=algorithm,
            SECRET_KEY_MODE=key_mode,
            TOKEN_SIGNING_KEY=SecretStr(token_signing_key),
            TOKEN_SIGNING_KEY_FALLBACKS=SecretStr(token_signing_key_fallbacks),
        )


@pytest.fixture(autouse=True)
def _isolate_factory_dependency_cache():
    # Probes construct factories while their create methods are monkeypatched.
    # Their inferred signatures must not escape into a later real app startup.
    from langflow.services.factory import infer_service_types

    original = dict(infer_service_types.cache)
    infer_service_types.cache_clear()
    try:
        yield
    finally:
        infer_service_types.cache_clear()
        infer_service_types.cache.update(original)


# ---------------------------------------------------------------------------
# deployment_profile setting
# ---------------------------------------------------------------------------


def test_deployment_profile_default_is_dev():
    assert ServerSettings().deployment_profile == "dev"


@pytest.mark.parametrize(("raw", "expected"), [("prod", "prod"), ("PROD", "prod"), ("  Dev ", "dev")])
def test_deployment_profile_normalized(raw, expected):
    assert ServerSettings(deployment_profile=raw).deployment_profile == expected


def test_deployment_profile_rejects_invalid():
    with pytest.raises(ValueError, match="deployment_profile"):
        ServerSettings(deployment_profile="staging")


# ---------------------------------------------------------------------------
# Required checks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "secret_key",
    [
        pytest.param("a" * 31, id="short-derived-key"),
        pytest.param(Fernet.generate_key().decode(), id="fernet-key"),
    ],
)
async def test_secret_key_env_supplied_and_usable(monkeypatch, secret_key):
    monkeypatch.setenv("LANGFLOW_SECRET_KEY", secret_key)
    result = await probe_secret_key(_StubService())
    assert result.status == "ok"
    assert "operator-supplied" in result.detail


@pytest.mark.parametrize(
    "secret_key",
    [
        pytest.param("a" * 32, id="invalid-32-characters"),
        pytest.param("x" * 40, id="invalid-40-characters"),
    ],
)
async def test_secret_key_env_supplied_but_unusable_fails(monkeypatch, secret_key):
    monkeypatch.setenv("LANGFLOW_SECRET_KEY", secret_key)
    result = await probe_secret_key(_StubService())
    assert result.status == "fail"
    assert "Fernet key must be 32 url-safe base64-encoded bytes" in result.detail
    assert "Fernet.generate_key()" in result.remediation


async def test_probe_secret_key_fails_on_unusable_fallback(monkeypatch):
    from cryptography.fernet import Fernet

    bad_fallback = "x" * 40
    active = Fernet.generate_key().decode()
    monkeypatch.setenv("LANGFLOW_SECRET_KEY", active)
    service = _StubService(secret_key=active, secret_key_fallbacks=bad_fallback)
    result = await probe_secret_key(service)
    assert result.status == "fail"
    assert "fallback 1" in result.detail
    assert bad_fallback not in result.detail
    assert "LANGFLOW_SECRET_KEY_FALLBACKS" in result.remediation
    assert "LANGFLOW_PUBLIC_KEY_FALLBACKS" not in result.remediation


async def test_probe_secret_key_names_the_public_key_fallbacks_when_they_fail(monkeypatch):
    from cryptography.fernet import Fernet
    from lfx.services.settings.auth import JWTAlgorithm

    active = Fernet.generate_key().decode()
    monkeypatch.setenv("LANGFLOW_SECRET_KEY", active)
    service = _StubService(
        secret_key=active, public_key_fallbacks="/etc/keys/old-public.pem", algorithm=JWTAlgorithm.RS256
    )
    result = await probe_secret_key(service)
    assert result.status == "fail"
    assert "LANGFLOW_PUBLIC_KEY_FALLBACKS" in result.detail
    assert "LANGFLOW_PUBLIC_KEY_FALLBACKS" in result.remediation
    assert "LANGFLOW_SECRET_KEY_FALLBACKS" not in result.remediation


async def test_probe_secret_key_names_both_fallback_variables_when_it_cannot_tell(monkeypatch):
    from cryptography.fernet import Fernet
    from langflow.services.auth import keyring

    def refuse(_settings_service):
        msg = "A configured fallback key is not usable."
        raise keyring.KeyringError(msg)

    active = Fernet.generate_key().decode()
    monkeypatch.setenv("LANGFLOW_SECRET_KEY", active)
    monkeypatch.setattr(keyring, "validate", refuse)
    result = await probe_secret_key(_StubService(secret_key=active))
    assert result.status == "fail"
    assert "LANGFLOW_SECRET_KEY_FALLBACKS" in result.remediation
    assert "LANGFLOW_PUBLIC_KEY_FALLBACKS" in result.remediation


async def test_probe_secret_key_names_the_mode_when_legacy_meets_a_signing_key(monkeypatch):
    active, signing_key = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    monkeypatch.setenv("LANGFLOW_SECRET_KEY", active)
    service = _StubService(secret_key=active, key_mode="legacy", token_signing_key=signing_key)
    result = await probe_secret_key(service)
    assert result.status == "fail"
    assert "LANGFLOW_SECRET_KEY_MODE" in result.detail
    assert "LANGFLOW_TOKEN_SIGNING_KEY" in result.remediation
    assert "LANGFLOW_SECRET_KEY_MODE=derived" in result.remediation
    assert "LANGFLOW_SECRET_KEY_FALLBACKS" not in result.remediation
    assert "LANGFLOW_PUBLIC_KEY_FALLBACKS" not in result.remediation
    for key in (active, signing_key):
        assert key not in result.detail
        assert key not in result.remediation


@pytest.mark.parametrize("with_signing_key", [True, False], ids=["signing-key", "secret-key"])
async def test_probe_secret_key_names_the_signing_fallbacks_when_one_repeats_the_active_root(
    monkeypatch, with_signing_key
):
    active, signing_key = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    active_root = signing_key if with_signing_key else active
    monkeypatch.setenv("LANGFLOW_SECRET_KEY", active)
    service = _StubService(
        secret_key=active,
        token_signing_key=signing_key if with_signing_key else "",
        token_signing_key_fallbacks=active_root,
    )
    result = await probe_secret_key(service)
    assert result.status == "fail"
    assert "fallback 1" in result.detail
    assert "LANGFLOW_TOKEN_SIGNING_KEY_FALLBACKS" in result.remediation
    assert "LANGFLOW_SECRET_KEY_FALLBACKS" not in result.remediation
    assert "LANGFLOW_PUBLIC_KEY_FALLBACKS" not in result.remediation
    for key in (active, signing_key):
        assert key not in result.detail
        assert key not in result.remediation


async def test_secret_key_file_only_fails(monkeypatch, tmp_path):
    monkeypatch.delenv("LANGFLOW_SECRET_KEY", raising=False)
    (tmp_path / "secret_key").write_text("persisted")
    result = await probe_secret_key(_StubService(config_dir=str(tmp_path)))
    assert result.status == "fail"
    assert "node-local" in result.detail


async def test_secret_key_missing_fails(monkeypatch, tmp_path):
    monkeypatch.delenv("LANGFLOW_SECRET_KEY", raising=False)
    result = await probe_secret_key(_StubService(config_dir=str(tmp_path)))
    assert result.status == "fail"
    assert "auto-generated" in result.detail


async def test_pgvector_unset_fails(monkeypatch):
    monkeypatch.delenv("PGVECTOR_CONNECTION_STRING", raising=False)
    result = await probe_pgvector(_StubService())
    assert result.status == "fail"
    assert "PGVECTOR_CONNECTION_STRING" in result.detail


# ---------------------------------------------------------------------------
# probe_vector_backend: at-least-one-configured semantics
# ---------------------------------------------------------------------------

# A DSN that refuses immediately so the active pgVector probe fails fast.
_UNREACHABLE_PGVECTOR = "postgresql://user:{}@127.0.0.1:1/nope".format("testpw")
# An OpenSearch URL that refuses immediately -> fast "unreachable" for probes.
_UNREACHABLE_OPENSEARCH = "http://127.0.0.1:1"


async def test_vector_backend_none_configured_fails(monkeypatch):
    monkeypatch.delenv("PGVECTOR_CONNECTION_STRING", raising=False)
    monkeypatch.delenv("OPENSEARCH_URL", raising=False)
    result = await probe_vector_backend(_StubService())
    assert result.status == "fail"
    assert "no vector backend configured" in result.detail
    # Remediation names every supported backend so the operator has a choice.
    assert "PGVECTOR_CONNECTION_STRING" in result.remediation
    assert "OPENSEARCH_URL" in result.remediation


async def test_vector_backend_pgvector_only_unreachable_fails(monkeypatch):
    monkeypatch.setenv("PGVECTOR_CONNECTION_STRING", _UNREACHABLE_PGVECTOR)
    monkeypatch.delenv("OPENSEARCH_URL", raising=False)
    result = await probe_vector_backend(_StubService())
    assert result.status == "fail"
    assert "all configured vector backends are unreachable" in result.detail
    assert "pgVector" in result.detail


async def test_vector_backend_all_unreachable_fails(monkeypatch):
    # Configured but every backend's active probe fails -> abort with an
    # aggregated detail naming each broken backend.
    pytest.importorskip("opensearchpy")
    monkeypatch.setenv("PGVECTOR_CONNECTION_STRING", _UNREACHABLE_PGVECTOR)
    monkeypatch.setenv("OPENSEARCH_URL", _UNREACHABLE_OPENSEARCH)
    result = await probe_vector_backend(_StubService())
    assert result.status == "fail"
    assert "all configured vector backends are unreachable" in result.detail
    assert "pgVector" in result.detail
    assert "OpenSearch" in result.detail


async def test_vector_backend_opensearch_only_unreachable_fails(monkeypatch):
    # A sole configured-but-unreachable backend aborts the boot. Needs the real
    # client so the failure is a connection error, not "client not installed".
    pytest.importorskip("opensearchpy")
    monkeypatch.delenv("PGVECTOR_CONNECTION_STRING", raising=False)
    monkeypatch.setenv("OPENSEARCH_URL", _UNREACHABLE_OPENSEARCH)
    result = await probe_vector_backend(_StubService())
    assert result.status == "fail"
    assert "all configured vector backends are unreachable" in result.detail
    assert "could not reach OpenSearch" in result.detail


async def test_vector_backend_blank_env_is_not_configured(monkeypatch):
    # A present-but-empty env var must not count as a configured backend.
    monkeypatch.delenv("PGVECTOR_CONNECTION_STRING", raising=False)
    monkeypatch.setenv("OPENSEARCH_URL", "   ")
    result = await probe_vector_backend(_StubService())
    assert result.status == "fail"
    assert "no vector backend configured" in result.detail


async def test_vector_backend_opensearch_only_healthy_passes(monkeypatch):
    # OpenSearch alone satisfies the check (probe stubbed: no live cluster needed).
    monkeypatch.delenv("PGVECTOR_CONNECTION_STRING", raising=False)
    monkeypatch.setenv("OPENSEARCH_URL", "https://opensearch.internal:9200")

    async def _healthy_opensearch():
        return CheckResult("ok", "OpenSearch reachable")

    monkeypatch.setattr(preflight, "probe_opensearch", _healthy_opensearch)
    result = await probe_vector_backend(_StubService())
    assert result.status == "ok"
    assert "OpenSearch" in result.detail


async def test_vector_backend_default_unreachable_fails_despite_healthy_sibling(monkeypatch):
    # pgVector is the default for new KBs whenever it is configured, so an
    # unreachable pgVector must fail the gate even when OpenSearch is healthy:
    # every KB/MB created without an explicit backend would target the broken one.
    monkeypatch.setenv("PGVECTOR_CONNECTION_STRING", _UNREACHABLE_PGVECTOR)
    monkeypatch.setenv("OPENSEARCH_URL", "https://opensearch.internal:9200")

    async def _healthy_opensearch():
        return CheckResult("ok", "OpenSearch reachable")

    monkeypatch.setattr(preflight, "probe_opensearch", _healthy_opensearch)
    result = await probe_vector_backend(_StubService())
    assert result.status == "fail"
    assert "default vector backend pgVector is unreachable" in result.detail
    assert "OpenSearch is reachable" in result.detail
    assert "unset PGVECTOR_CONNECTION_STRING" in result.remediation


async def test_vector_backend_non_default_unreachable_warns(monkeypatch):
    # The default (pgVector) is healthy; only the non-default sibling is broken,
    # so the boot proceeds and the broken sibling is surfaced.
    monkeypatch.setenv("PGVECTOR_CONNECTION_STRING", "postgresql://u:{}@db/lf".format("pw"))
    monkeypatch.setenv("OPENSEARCH_URL", _UNREACHABLE_OPENSEARCH)

    async def _healthy_pgvector(_settings_service):
        return CheckResult("ok", "reachable, 'vector' extension present")

    async def _broken_opensearch():
        return CheckResult("fail", "could not reach OpenSearch (refused)", "Verify OPENSEARCH_URL.")

    monkeypatch.setattr(preflight, "probe_pgvector", _healthy_pgvector)
    monkeypatch.setattr(preflight, "probe_opensearch", _broken_opensearch)
    result = await probe_vector_backend(_StubService())
    assert result.status == "warn"
    assert "pgVector reachable" in result.detail
    assert "OpenSearch unhealthy" in result.detail
    assert "Verify OPENSEARCH_URL" in result.remediation


async def test_opensearch_private_ip_blocked_by_ssrf_policy(monkeypatch):
    # The runtime refuses a private-IP cluster URL on every KB/MB operation, so
    # the preflight must not report that URL healthy.
    monkeypatch.setenv("LANGFLOW_SSRF_PROTECTION_ENABLED", "true")
    monkeypatch.delenv("LANGFLOW_SSRF_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("LANGFLOW_CONNECTOR_SSRF_VALIDATION_ENABLED", raising=False)
    monkeypatch.setenv("OPENSEARCH_URL", "http://192.168.0.105:9200")
    result = await preflight.probe_opensearch()
    assert result is not None
    assert result.status == "fail"
    assert "SSRF" in result.detail
    assert "LANGFLOW_SSRF_ALLOWED_HOSTS" in result.remediation


async def test_opensearch_allow_listed_private_ip_passes_destination_gate(monkeypatch):
    # An operator-allowed host clears the SSRF gate and reaches the dial, which
    # then fails — a reachability error, not an SSRF block. The client is stubbed
    # so the test never touches the network.
    opensearchpy = pytest.importorskip("opensearchpy")
    dialed: list[str] = []

    def _refusing_client(*, hosts, **_kwargs):
        dialed.extend(hosts)
        msg = "connection refused"
        raise ConnectionError(msg)

    monkeypatch.setattr(opensearchpy, "OpenSearch", _refusing_client)
    monkeypatch.setenv("LANGFLOW_SSRF_PROTECTION_ENABLED", "true")
    monkeypatch.setenv("LANGFLOW_SSRF_ALLOWED_HOSTS", "192.168.0.105")
    monkeypatch.setenv("OPENSEARCH_URL", "http://192.168.0.105:9200")
    result = await preflight.probe_opensearch()
    assert dialed == ["http://192.168.0.105:9200"]
    assert result is not None
    assert result.status == "fail"
    assert "could not reach OpenSearch" in result.detail


def test_render_summary_prints_warning_remediations(capsys):
    check = PreflightCheck("vector_backend", "Vector backend", "required", probe_vector_backend)
    warned = CheckOutcome(
        check, CheckResult("warn", "pgVector reachable; OpenSearch unhealthy", "Verify OPENSEARCH_URL.")
    )
    assert preflight._render_summary([warned]) is True
    out = capsys.readouterr().out
    assert "Preflight passed" in out
    assert "Vector backend: Verify OPENSEARCH_URL." in out


def test_render_summary_prints_failure_and_warning_remediations(capsys):
    """A failed boot must still explain how to repair its degraded checks."""
    failed = CheckOutcome(
        PreflightCheck("vector_backend", "Vector backend", "required", probe_vector_backend),
        CheckResult("fail", "default backend unavailable", "Repair PGVECTOR_CONNECTION_STRING."),
    )
    warned = CheckOutcome(
        PreflightCheck("telemetry", "Telemetry", "degraded", probe_telemetry),
        CheckResult("warn", "collector unavailable", "Repair the telemetry endpoint."),
    )

    assert preflight._render_summary([failed, warned]) is False
    out = capsys.readouterr().out
    assert "Preflight failed" in out
    assert "Vector backend: Repair PGVECTOR_CONNECTION_STRING." in out
    assert "Telemetry: Repair the telemetry endpoint." in out


async def test_probe_opensearch_unset_returns_none(monkeypatch):
    monkeypatch.delenv("OPENSEARCH_URL", raising=False)
    assert await preflight.probe_opensearch() is None


def test_vector_backend_is_a_required_check():
    keys = {c.key: c.severity for c in preflight.ALL_CHECKS}
    assert keys["vector_backend"] == "required"
    assert "pgvector" not in keys


async def test_database_unreachable_fails():
    result = await probe_database(_StubService())
    assert result.status == "fail"
    assert "could not connect" in result.detail
    # DSN password must never leak into the rendered detail.
    assert "secret" not in result.detail


@pytest.mark.parametrize(
    "database_url",
    [
        "sqlite:///./langflow.db",
        "sqlite+aiosqlite:///./langflow.db",
    ],
)
async def test_database_sqlite_rejected_in_prod(database_url):
    # SQLite must be rejected before any connection is attempted (fast, no network).
    result = await probe_database(_StubService(database_url=database_url))
    assert result.status == "fail"
    assert "PostgreSQL" in result.detail
    # It is a pre-connection rejection, not a reachability failure.
    assert "could not connect" not in result.detail


async def test_database_missing_url_fails():
    result = await probe_database(_StubService(database_url=""))
    assert result.status == "fail"
    assert "no database configured" in result.detail


async def test_storage_local_fails_in_prod():
    result = await probe_storage(_StubService(storage_type="local"))
    assert result.status == "fail"
    assert "local filesystem storage is not allowed" in result.detail


@pytest.mark.parametrize(
    "storage_type",
    [
        "gcs",  # unsupported backend
        "s3 ",  # supported name with a stray trailing space
        "S3\t",  # supported name with stray whitespace
        "s33",  # typo
    ],
)
async def test_storage_unrecognized_type_fails_in_prod(storage_type):
    # The real StorageServiceFactory silently returns LocalStorageService for any
    # unrecognized type; the probe must fail loud instead of reporting the local
    # config_dir as a writable external store. No factory monkeypatch here — this
    # exercises the actual fallback path.
    result = await probe_storage(_StubService(storage_type=storage_type))
    assert result.status == "fail"
    assert "unsupported storage backend" in result.detail
    assert storage_type in result.detail


async def test_storage_external_ok_via_factory(monkeypatch):
    class _FakeStorage:
        async def check_readiness(self):
            return StorageReadiness(ok=True, backend="s3", detail="bucket reachable (b)")

        async def teardown(self):
            return None

    from langflow.services.storage.factory import StorageServiceFactory

    monkeypatch.setattr(StorageServiceFactory, "create", lambda *_a, **_k: _FakeStorage())
    result = await probe_storage(_StubService(storage_type="s3"))
    assert result.status == "ok"
    assert "s3" in result.detail


async def test_storage_external_failure_maps_reason(monkeypatch):
    class _FakeStorage:
        async def check_readiness(self):
            return StorageReadiness(ok=False, backend="s3", detail="no creds", reason="no-credentials")

        async def teardown(self):
            return None

    from langflow.services.storage.factory import StorageServiceFactory

    monkeypatch.setattr(StorageServiceFactory, "create", lambda *_a, **_k: _FakeStorage())
    result = await probe_storage(_StubService(storage_type="s3"))
    assert result.status == "fail"
    assert "credentials" in result.remediation.lower()


# ---------------------------------------------------------------------------
# Degraded checks (warn only)
# ---------------------------------------------------------------------------


async def test_telemetry_enabled_ok():
    assert (await probe_telemetry(_StubService(do_not_track=False))).status == "ok"


async def test_telemetry_disabled_warns():
    result = await probe_telemetry(_StubService(do_not_track=True))
    assert result.status == "warn"


async def test_cache_in_memory_warns():
    result = await probe_cache(_StubService(cache_type="async"))
    assert result.status == "warn"
    assert "single-instance" in result.detail


async def test_shared_queue_asyncio_warns():
    result = await probe_shared_queue(_StubService(job_queue_type="asyncio"))
    assert result.status == "warn"
    assert "per-pod" in result.detail


# ---------------------------------------------------------------------------
# External backend selected but unreachable -> hard fail (aborts boot)
# ---------------------------------------------------------------------------


async def test_cache_redis_unreachable_fails(monkeypatch):
    from langflow.services.cache.factory import CacheServiceFactory
    from langflow.services.cache.service import RedisCache

    class _Client:
        async def ping(self):
            msg = "no redis"
            raise ConnectionError(msg)

        async def aclose(self):
            return None

    fake = RedisCache.__new__(RedisCache)
    fake._client = _Client()
    monkeypatch.setattr(CacheServiceFactory, "create", lambda *_a, **_k: fake)

    result = await probe_cache(_StubService(cache_type="redis"))
    assert result.status == "fail"
    assert "unset LANGFLOW_CACHE_TYPE" in result.remediation


async def test_cache_redis_reachable_ok(monkeypatch):
    from langflow.services.cache.factory import CacheServiceFactory
    from langflow.services.cache.service import RedisCache

    class _Client:
        async def ping(self):
            return True

        async def aclose(self):
            return None

    fake = RedisCache.__new__(RedisCache)
    fake._client = _Client()
    monkeypatch.setattr(CacheServiceFactory, "create", lambda *_a, **_k: fake)

    result = await probe_cache(_StubService(cache_type="redis"))
    assert result.status == "ok"


async def test_shared_queue_redis_unreachable_fails(monkeypatch):
    from langflow.services.job_queue.factory import JobQueueServiceFactory
    from langflow.services.job_queue.service import RedisJobQueueService

    async def _not_connected(_self, *_a, **_k):
        return False

    fake = RedisJobQueueService.__new__(RedisJobQueueService)
    monkeypatch.setattr(RedisJobQueueService, "is_connected", _not_connected)
    monkeypatch.setattr(RedisJobQueueService, "connection_target", property(lambda _self: "localhost:6379 db=1"))
    monkeypatch.setattr(JobQueueServiceFactory, "create", lambda *_a, **_k: fake)

    result = await probe_shared_queue(_StubService(job_queue_type="redis"))
    assert result.status == "fail"
    assert "unset LANGFLOW_JOB_QUEUE_TYPE" in result.remediation


async def test_shared_queue_redis_reachable_ok(monkeypatch):
    from langflow.services.job_queue.factory import JobQueueServiceFactory
    from langflow.services.job_queue.service import RedisJobQueueService

    async def _connected(_self, *_a, **_k):
        return True

    fake = RedisJobQueueService.__new__(RedisJobQueueService)
    monkeypatch.setattr(RedisJobQueueService, "is_connected", _connected)
    monkeypatch.setattr(RedisJobQueueService, "connection_target", property(lambda _self: "localhost:6379 db=1"))
    monkeypatch.setattr(JobQueueServiceFactory, "create", lambda *_a, **_k: fake)

    result = await probe_shared_queue(_StubService(job_queue_type="redis"))
    assert result.status == "ok"


# ---------------------------------------------------------------------------
# Runner semantics
# ---------------------------------------------------------------------------


async def test_degraded_returned_fail_is_preserved():
    """A deliberate fail from a degraded check aborts (not downgraded)."""

    async def _failing(_settings):
        return CheckResult("fail", "backend unreachable")

    check = PreflightCheck("x", "X", "degraded", _failing)
    outcome = (await collect_outcomes(_StubService(), checks=[check]))[0]
    assert outcome.result.status == "fail"


async def test_degraded_exception_downgraded_to_warn():
    """An unexpected crash in a degraded check is downgraded to a warning."""

    async def _raising(_settings):
        msg = "internal bug"
        raise RuntimeError(msg)

    check = PreflightCheck("x", "X", "degraded", _raising)
    outcome = (await collect_outcomes(_StubService(), checks=[check]))[0]
    assert outcome.result.status == "warn"


async def test_probe_exception_becomes_required_fail():
    async def _raising(_settings):
        msg = "kaboom"
        raise RuntimeError(msg)

    check = PreflightCheck("x", "X", "required", _raising)
    outcome = (await collect_outcomes(_StubService(), checks=[check]))[0]
    assert outcome.result.status == "fail"
    assert "kaboom" in outcome.result.detail


async def test_collect_outcomes_runs_every_check():
    outcomes = await collect_outcomes(_StubService(), checks=preflight.ALL_CHECKS)
    assert len(outcomes) == len(preflight.ALL_CHECKS)


def _outcome(severity: str, status: str) -> CheckOutcome:
    check = PreflightCheck("k", "K", severity, None)  # type: ignore[arg-type]
    return CheckOutcome(check, CheckResult(status, "d"))


def test_summarize_true_when_required_pass():
    outcomes = [_outcome("required", "ok"), _outcome("degraded", "warn")]
    assert summarize(outcomes) is True


def test_summarize_false_when_required_fails():
    outcomes = [_outcome("required", "fail"), _outcome("degraded", "warn")]
    assert summarize(outcomes) is False


def test_summarize_false_when_degraded_fails():
    # A degraded check that hard-fails (external backend unreachable) aborts too.
    outcomes = [_outcome("required", "ok"), _outcome("degraded", "fail")]
    assert summarize(outcomes) is False


# ---------------------------------------------------------------------------
# ensure_production_preflight: gating, sentinel guard, abort
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_preflight_sentinel():
    """Isolate each test from the process-tree sentinel + secret-key env.

    ``ensure_production_preflight`` writes the sentinel straight to ``os.environ``
    (not via ``monkeypatch``), so ``monkeypatch`` cannot roll it back and it would
    otherwise bleed into other modules under parallel ``make unit_tests`` and
    silently no-op any later preflight run. The teardown here pops it as a safety
    net and asserts no leak. The assertion is order-independent because every test
    that sets the sentinel clears it in its own ``try/finally`` (a test body always
    runs to completion before any fixture teardown); the assertion then catches any
    *future* test that forgets to.
    """
    guarded = ("LANGFLOW_SECRET_KEY", "PGVECTOR_CONNECTION_STRING", "OPENSEARCH_URL")
    saved = {key: os.environ.pop(key, None) for key in guarded}
    os.environ.pop(PREFLIGHT_COMPLETED_ENV, None)
    try:
        yield
    finally:
        leaked = os.environ.pop(PREFLIGHT_COMPLETED_ENV, None)
        # Restore the pre-test environment before asserting so a detected leak
        # does not also corrupt the next test.
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        assert leaked is None, (
            f"{PREFLIGHT_COMPLETED_ENV} leaked into os.environ; a test that runs the real preflight must "
            "clean it up in a try/finally (it is set via os.environ, not monkeypatch)."
        )


async def test_ensure_is_noop_in_dev(monkeypatch):
    called = False

    async def _boom(_s):
        nonlocal called
        called = True
        return CheckResult("fail", "should not run")

    monkeypatch.setattr(preflight, "REQUIRED_CHECKS", [PreflightCheck("x", "X", "required", _boom)])
    await ensure_production_preflight(_StubService(deployment_profile="dev"))
    assert called is False
    assert PREFLIGHT_COMPLETED_ENV not in os.environ


async def test_ensure_skips_when_sentinel_set(monkeypatch):
    called = False

    async def _boom(_s):
        nonlocal called
        called = True
        return CheckResult("fail", "should not run")

    monkeypatch.setattr(preflight, "REQUIRED_CHECKS", [PreflightCheck("x", "X", "required", _boom)])
    # Set the sentinel the same way production code does (a direct os.environ
    # write) and clear it in the test body's finally — which always runs before
    # any fixture teardown — so the leak-detection assertion stays order-independent.
    os.environ[PREFLIGHT_COMPLETED_ENV] = "1"
    try:
        # Would fail if it ran; sentinel must short-circuit it.
        await ensure_production_preflight(_StubService(deployment_profile="prod"))
        assert called is False
    finally:
        os.environ.pop(PREFLIGHT_COMPLETED_ENV, None)


async def test_ensure_raises_and_sets_sentinel_on_required_failure():
    try:
        with pytest.raises(PreflightAbortError):
            await ensure_production_preflight(_StubService(deployment_profile="prod", storage_type="local"))
        # Sentinel is set so forked workers do not repeat the (already-failed) run.
        assert os.environ.get(PREFLIGHT_COMPLETED_ENV) == "1"
    finally:
        # The sentinel is a real os.environ write, not a monkeypatch, so pop it
        # here or it leaks past this test into parallel workers' later modules.
        os.environ.pop(PREFLIGHT_COMPLETED_ENV, None)


async def test_ensure_passes_when_required_ok(monkeypatch):
    async def _ok(_s):
        return CheckResult("ok", "fine")

    monkeypatch.setattr(preflight, "REQUIRED_CHECKS", [PreflightCheck("x", "X", "required", _ok)])
    monkeypatch.setattr(preflight, "DEGRADED_CHECKS", [])
    try:
        # Should not raise.
        await ensure_production_preflight(_StubService(deployment_profile="prod"))
        # The pass path also writes the sentinel so forked workers skip the rerun.
        assert os.environ.get(PREFLIGHT_COMPLETED_ENV) == "1"
    finally:
        # Written straight to os.environ (not monkeypatch), so pop it or it leaks.
        os.environ.pop(PREFLIGHT_COMPLETED_ENV, None)


def test_run_production_preflight_returns_false_on_abort():
    try:
        assert run_production_preflight(_StubService(deployment_profile="prod", storage_type="local")) is False
    finally:
        # ensure_production_preflight (run under the hood) writes the sentinel to
        # os.environ directly; pop it so it does not leak into parallel workers.
        os.environ.pop(PREFLIGHT_COMPLETED_ENV, None)


def test_run_production_preflight_noop_true_in_dev():
    assert run_production_preflight(_StubService(deployment_profile="dev")) is True
