r"""Tests for the MongoDB Atlas knowledge base backend.

Two kinds of test live here:

* Unit tests that need no database: config, URI validation, SSRF gates.
* Integration tests against a real Atlas Local container. They skip unless
  ``LANGFLOW_TEST_MONGODB_ATLAS_URI`` is set. To run them locally::

      docker run -d -p 27017:27017 \
        -e MONGODB_INITDB_ROOT_USERNAME=lf -e MONGODB_INITDB_ROOT_PASSWORD=<pick one> \
        mongodb/mongodb-atlas-local
      export LANGFLOW_TEST_MONGODB_ATLAS_URI='mongodb://lf:<pass>@localhost:27017/?directConnection=true'

Numbers like (1.4) point to the MongoDB Atlas unhappy-path list in the plan.
"""

from __future__ import annotations

import os
from uuid import uuid4

import pytest
from lfx.base.knowledge_bases.backends import mongodb
from lfx.base.knowledge_bases.backends.mongodb import MongoAtlasBackend
from lfx.utils import ssrf_protection
from lfx.utils.ssrf_protection import SSRFProtectionError

ATLAS_URI = os.getenv("LANGFLOW_TEST_MONGODB_ATLAS_URI", "")
needs_atlas = pytest.mark.skipif(not ATLAS_URI, reason="set LANGFLOW_TEST_MONGODB_ATLAS_URI to an Atlas Local URI")


def make_backend(
    uri: str | None,
    *,
    source: str = "environment",
    db_name: str | None = None,
    kb_name: str = "kb",
    user_id=None,
    **config,
) -> MongoAtlasBackend:
    """A backend that finds ``uri`` and ``db_name`` without a variable service.

    ``source="environment"`` puts the URI in the server env (the operator's setting); ``"variable"``
    makes it the user's own Langflow variable. The env is a per-test copy (see ``_strict_ssrf``).
    """
    backend = MongoAtlasBackend(kb_name, backend_config=config, user_id=user_id or uuid4())
    uri_variable = config.get("uri_variable") or mongodb.DEFAULT_URI_VARIABLE
    if uri and source == "environment":
        os.environ[uri_variable] = uri
    if db_name:
        os.environ[mongodb.DEFAULT_DB_NAME_VARIABLE] = db_name

    async def fake_lookup(name: str):
        if name == uri_variable and uri and source == "variable":
            return uri, "variable"
        return None, "missing"

    backend.resolve_secret_with_source = fake_lookup  # type: ignore[method-assign]
    return backend


@pytest.fixture(autouse=True)
def _strict_ssrf(monkeypatch: pytest.MonkeyPatch) -> None:
    """Same SSRF settings on every machine, whatever the developer's env says."""
    monkeypatch.setattr(os, "environ", os.environ.copy())  # tests may write it; nothing leaks out
    monkeypatch.setenv("LANGFLOW_SSRF_PROTECTION_ENABLED", "true")
    for name in ("LANGFLOW_SSRF_ALLOWED_HOSTS", "LANGFLOW_KB_ALLOWED_HOSTS", "LANGFLOW_CONNECTOR_SSRF_ALLOW_LOOPBACK"):
        monkeypatch.delenv(name, raising=False)
    # The backend reads these two straight from the env when no variable has them.
    for name in (mongodb.DEFAULT_URI_VARIABLE, mongodb.DEFAULT_DB_NAME_VARIABLE):
        monkeypatch.delenv(name, raising=False)


# ---- PR 1: connection and config ------------------------------------------


class TestConfig:
    async def test_missing_uri_names_the_variable(self):  # 1.2
        result = await make_backend(None).test_connection()
        assert not result.ok
        assert "MONGODB_ATLAS_URI" in result.message
        assert "MONGODB_URI'" not in result.message

    async def test_custom_variable_name_is_used(self):
        result = await make_backend(None, uri_variable="MY_ATLAS").test_connection()
        assert "'MY_ATLAS'" in result.message

    @pytest.mark.parametrize("uri", ["http://cluster0.example.net", "cluster0.example.net", "postgres://u:p@h/db"])
    async def test_wrong_scheme_is_invalid(self, uri: str):  # 1.3
        result = await make_backend(uri).test_connection()
        assert not result.ok
        assert "invalid" in result.message
        assert "mongodb+srv://" in result.message

    async def test_malformed_uri_is_invalid_and_not_echoed(self):  # 1.3, 6.3
        uri = "mongodb://user:s3cret-pass@host:notaport/"  # pragma: allowlist secret
        result = await make_backend(uri).test_connection()
        assert not result.ok
        assert "invalid" in result.message
        assert "s3cret-pass" not in result.message

    async def test_db_name_defaults_to_langflow(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(mongodb, "validate_mongodb_uri", lambda *_: None)
        backend = make_backend("mongodb://db.example.com")
        await backend.ensure_ready()
        assert backend.store_location == (("db.example.com",), "langflow")

    async def test_db_name_from_variable(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(mongodb, "validate_mongodb_uri", lambda *_: None)
        backend = make_backend("mongodb://u:p@db.example.com/?x=1", db_name="kbs")  # pragma: allowlist secret
        await backend.ensure_ready()
        # Two KBs on one cluster and database compare equal, and no credential leaks into the location.
        assert backend.store_location == (("db.example.com",), "kbs")

    async def test_location_tells_ports_and_hosts_apart(self, monkeypatch: pytest.MonkeyPatch):
        # Two servers on one machine must not look like one store, or relocate-kb would skip the move.
        monkeypatch.setattr(mongodb, "validate_mongodb_uri", lambda *_: None)
        a = make_backend("mongodb://h:27017")
        await a.ensure_ready()
        b = make_backend("mongodb://h:27018")
        await b.ensure_ready()
        assert a.store_location != b.store_location
        c = make_backend("mongodb://u:p@B:2,a:1/db?replicaSet=x")  # pragma: allowlist secret
        await c.ensure_ready()
        assert c.store_location == (("a:1", "b:2"), "langflow")

    async def test_client_has_a_reply_timeout(self, monkeypatch: pytest.MonkeyPatch):
        # Without it, a connection that stalls after the server is found hangs a search forever.
        monkeypatch.setattr(mongodb, "validate_mongodb_uri", lambda *_: None)
        backend = make_backend("mongodb://db.example.com")
        await backend.ensure_ready()
        try:
            assert backend._get_client().options.pool_options.socket_timeout == mongodb.SOCKET_TIMEOUT_MS / 1000
        finally:
            await backend.teardown()

    async def test_the_connection_string_can_change_the_timeouts(self, monkeypatch: pytest.MonkeyPatch):
        # pymongo lets a keyword beat the URI, so Langflow must not pass the ones the URI sets.
        monkeypatch.setattr(mongodb, "validate_mongodb_uri", lambda *_: None)
        backend = make_backend("mongodb://db.example.com/?sockettimeoutms=300000&serverSelectionTimeoutMS=9000")
        await backend.ensure_ready()
        try:
            options = backend._get_client().options
            assert options.pool_options.socket_timeout == 300
            assert options.server_selection_timeout == 9
        finally:
            await backend.teardown()

    def test_only_missing_timeouts_get_a_default(self):
        defaults = mongodb.MongoAtlasConnection.default_timeouts
        assert defaults("mongodb://h") == {
            "serverSelectionTimeoutMS": mongodb.SERVER_SELECTION_TIMEOUT_MS,
            "socketTimeoutMS": mongodb.SOCKET_TIMEOUT_MS,
        }
        assert defaults("mongodb://h/db?w=1;socketTimeoutMS=1") == {
            "serverSelectionTimeoutMS": mongodb.SERVER_SELECTION_TIMEOUT_MS
        }


class TestSecretLookup:
    """R9: a user names variables in backend_config; that must never let them read a server secret."""

    def _backend(self, **config) -> MongoAtlasBackend:
        backend = MongoAtlasBackend("kb", backend_config=config, user_id=uuid4())

        async def env_only(name: str):  # what the shared resolver returns for an unreserved env var
            value = os.environ.get(name)
            return (value, "environment") if value else (None, "missing")

        backend.resolve_secret_with_source = env_only  # type: ignore[method-assign]
        return backend

    async def test_user_named_env_var_is_never_read(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("ACME_API_KEY", "sk-sentinel-12345")
        monkeypatch.setenv(mongodb.DEFAULT_URI_VARIABLE, "mongodb://db.example.com")
        monkeypatch.setattr(mongodb, "validate_mongodb_uri", lambda *_: None)
        backend = self._backend(db_name_variable="ACME_API_KEY")
        await backend.ensure_ready()
        assert backend._settings.db_name == "langflow"
        assert await mongodb.MongoAtlasSettingsReader(self._backend(uri_variable="ACME_API_KEY")).lookup(
            "uri_variable", "X"
        ) == (None, "missing")

    async def test_default_uri_is_read_from_env_even_though_reserved(self, monkeypatch: pytest.MonkeyPatch):
        from lfx.utils.env_var_security import is_protected_env_var, safe_getenv

        monkeypatch.setenv(mongodb.DEFAULT_URI_VARIABLE, " mongodb://db.example.com ")
        # A flow field naming it gets nothing back ...
        assert is_protected_env_var(mongodb.DEFAULT_URI_VARIABLE)
        assert safe_getenv(mongodb.DEFAULT_URI_VARIABLE) is None
        # ... while the backend still reads it, as the operator's own setting.
        backend = MongoAtlasBackend("kb", backend_config={}, user_id=uuid4())

        async def nothing(_name: str):
            return None, "missing"

        backend.resolve_secret_with_source = nothing  # type: ignore[method-assign]
        assert await mongodb.MongoAtlasSettingsReader(backend).lookup("uri_variable", mongodb.DEFAULT_URI_VARIABLE) == (
            "mongodb://db.example.com",
            "environment",
        )

    async def test_success_message_does_not_echo_the_database_name(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(mongodb, "validate_mongodb_uri", lambda *_: None)
        backend = make_backend("mongodb://db.example.com", db_name="secret-looking-name")

        class FakeDb:
            async def list_collection_names(self):
                return []

        monkeypatch.setattr(backend, "_get_client", lambda: {"secret-looking-name": FakeDb()})
        result = await backend.test_connection()
        assert result.ok
        assert "secret-looking-name" not in result.message


class TestDestinationPolicy:
    async def test_tenant_host_needs_allow_list(self):
        result = await make_backend("mongodb://db.example.com", source="variable").test_connection()
        assert not result.ok
        assert result.details["type"] == "SSRFProtectionError"
        assert "LANGFLOW_KB_ALLOWED_HOSTS" in result.message

    async def test_allow_listed_tenant_host_passes_gate_one(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("LANGFLOW_KB_ALLOWED_HOSTS", "db.example.com")
        monkeypatch.setattr(ssrf_protection, "resolve_hostname", lambda _h: ["93.184.216.34"])
        mongodb.validate_mongodb_uri("mongodb://db.example.com", "V", "variable")

    @pytest.mark.parametrize("host", ["169.254.169.254", "10.0.0.5"])
    async def test_internal_addresses_are_refused_even_from_env(self, host: str):
        with pytest.raises(SSRFProtectionError):
            mongodb.validate_mongodb_uri(f"mongodb://{host}:27017", "V", "environment")

    async def test_hostname_resolving_to_metadata_is_refused(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(ssrf_protection, "resolve_hostname", lambda _h: ["169.254.169.254"])
        with pytest.raises(SSRFProtectionError):
            mongodb.validate_mongodb_uri("mongodb://evil.example.com", "V", "environment")

    async def test_every_listed_host_needs_the_allow_list(self, monkeypatch: pytest.MonkeyPatch):
        # Only the first host used to be checked, so a second one slipped through.
        monkeypatch.setenv("LANGFLOW_KB_ALLOWED_HOSTS", "allowed.example.com")
        monkeypatch.setattr(ssrf_protection, "resolve_hostname", lambda _h: ["93.184.216.34"])
        uri = "mongodb://allowed.example.com:27017,evil.test:27017/"
        with pytest.raises(SSRFProtectionError, match="LANGFLOW_KB_ALLOWED_HOSTS"):
            mongodb.validate_mongodb_uri(uri, "V", "variable")

    @pytest.mark.parametrize("mechanism", ["MONGODB-AWS", "MONGODB-OIDC&authMechanismProperties=ENVIRONMENT:k8s"])
    async def test_tenant_cannot_sign_in_as_the_server(self, monkeypatch: pytest.MonkeyPatch, mechanism: str):
        monkeypatch.setenv("LANGFLOW_KB_ALLOWED_HOSTS", "db.example.com")
        monkeypatch.setattr(ssrf_protection, "resolve_hostname", lambda _h: ["93.184.216.34"])
        uri = f"mongodb://db.example.com/?authMechanism={mechanism}"
        with pytest.raises(SSRFProtectionError, match="only a server env var"):
            mongodb.validate_mongodb_uri(uri, "V", "variable")
        mongodb.validate_mongodb_uri(uri, "V", "environment")  # the operator may choose it

    async def test_tenant_cannot_use_tls_file_options(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("LANGFLOW_KB_ALLOWED_HOSTS", "db.example.com")
        with pytest.raises(SSRFProtectionError, match="TLS file"):
            mongodb.validate_mongodb_uri("mongodb://db.example.com/?tlsCAFile=/etc/passwd", "V", "variable")


@needs_atlas
class TestAtlasLocalConnection:
    async def test_connection_succeeds(self):
        backend = make_backend(ATLAS_URI, db_name="lf_test")
        try:
            result = await backend.test_connection()
        finally:
            await backend.teardown()
        assert result.ok, result.message

    async def test_wrong_password_says_auth_failed_without_secret(self, monkeypatch: pytest.MonkeyPatch):  # 1.4, 6.3
        from pymongo.uri_parser import parse_uri

        parsed = parse_uri(ATLAS_URI)
        if not parsed["username"]:
            pytest.skip("Atlas Local container runs without auth")
        bad_uri = ATLAS_URI.replace(f":{parsed['password']}@", ":wrong-pass-123@")
        logged: list[str] = []
        monkeypatch.setattr(mongodb.logger, "warning", lambda fmt, *a: logged.append(fmt % a))
        backend = make_backend(bad_uri)
        try:
            result = await backend.test_connection()
        finally:
            await backend.teardown()
        assert not result.ok
        assert "authentication failed" in result.message
        for text in (result.message, *logged):
            assert "wrong-pass-123" not in text

    async def test_unreachable_host_fails_fast(self, monkeypatch: pytest.MonkeyPatch):  # 1.5, 1.6, 1.7
        import time

        monkeypatch.setattr(mongodb, "SERVER_SELECTION_TIMEOUT_MS", 500)
        backend = make_backend("mongodb://127.0.0.1:1/?directConnection=true")
        start = time.monotonic()
        try:
            result = await backend.test_connection()
        finally:
            await backend.teardown()
        assert not result.ok
        assert "Network Access" in result.message
        assert time.monotonic() - start < 5


# ---- PR 2: registry and preflight probe -----------------------------------


class TestRegistry:
    def test_create_backend_returns_mongodb(self):
        from lfx.base.knowledge_bases.backends import BackendType, create_backend, registered_backends

        backend = create_backend("mongodb", "kb", user_id=uuid4())
        assert isinstance(backend, MongoAtlasBackend)
        assert BackendType.MONGODB in registered_backends()

    def test_users_still_cannot_create_one(self):
        # Registering is not the on switch: the API's allow list still rejects it (PR 8 flips it).
        from langflow.schema.knowledge_base import CreateKnowledgeBaseRequest
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="opensearch"):
            CreateKnowledgeBaseRequest(name="kb", embedding_provider="p", embedding_model="m", backend_type="mongodb")


class TestPreflightProbe:
    async def test_no_row_when_uri_unset(self, monkeypatch: pytest.MonkeyPatch):
        from langflow.cli import preflight

        monkeypatch.delenv("MONGODB_ATLAS_URI", raising=False)
        assert await preflight.probe_mongodb() is None

    async def test_missing_pymongo_has_install_hint(self, monkeypatch: pytest.MonkeyPatch):  # 1.1
        import builtins

        from langflow.cli import preflight

        monkeypatch.setenv("MONGODB_ATLAS_URI", "mongodb://127.0.0.1:1/?directConnection=true")
        real_import = builtins.__import__

        def no_pymongo(name, *args, **kwargs):
            if name == "pymongo":
                raise ImportError(name)
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", no_pymongo)
        result = await preflight.probe_mongodb()
        assert result.status == "fail"
        assert "'mongodb' extra" in result.remediation

    async def test_unreachable_cluster_explains_network_access(self, monkeypatch: pytest.MonkeyPatch):  # 1.5
        from langflow.cli import preflight

        monkeypatch.setattr(preflight, "_PROBE_CONNECT_TIMEOUT", 0.5)
        monkeypatch.setenv("MONGODB_ATLAS_URI", "mongodb://127.0.0.1:1/?directConnection=true")
        result = await preflight.probe_mongodb()
        assert result.status == "fail"
        assert "Network Access" in result.remediation

    async def test_private_host_is_blocked(self, monkeypatch: pytest.MonkeyPatch):
        from langflow.cli import preflight

        monkeypatch.setenv("MONGODB_ATLAS_URI", "mongodb://10.1.2.3:27017")
        connected: list[str] = []
        monkeypatch.setattr("pymongo.AsyncMongoClient", lambda uri, **_: connected.append(uri))
        result = await preflight.probe_mongodb()
        assert result.status == "fail"
        assert connected == []  # refused by the destination gate, before any connection

    async def test_failure_is_logged_without_the_password(self, monkeypatch: pytest.MonkeyPatch):
        # The check's message says "see the server log", so the log must hold the reason.
        from langflow.cli import preflight

        logged: list[str] = []

        async def capture(fmt, *args):
            logged.append(fmt % args)

        monkeypatch.setattr(preflight.logger, "awarning", capture)
        monkeypatch.setattr(preflight, "_PROBE_CONNECT_TIMEOUT", 0.5)
        uri = "mongodb://lf:pw-sentinel-99@127.0.0.1:1/?directConnection=true"  # pragma: allowlist secret
        monkeypatch.setenv("MONGODB_ATLAS_URI", uri)
        await preflight.probe_mongodb()
        assert logged
        assert "ServerSelectionTimeoutError" in logged[0]
        assert "pw-sentinel-99" not in logged[0]

    async def test_mongodb_alone_does_not_satisfy_the_gate(self, monkeypatch: pytest.MonkeyPatch):
        # MongoDB is never the default for new KBs, so a prod boot still needs pgVector or OpenSearch.
        from langflow.cli import preflight

        monkeypatch.delenv("PGVECTOR_CONNECTION_STRING", raising=False)
        monkeypatch.delenv("OPENSEARCH_URL", raising=False)
        monkeypatch.setenv("MONGODB_ATLAS_URI", "mongodb://db.example.com")
        result = await preflight.probe_vector_backend(None)
        assert result.status == "fail"
        assert "no vector backend configured" in result.detail

    async def test_broken_mongodb_beside_healthy_default_warns(self, monkeypatch: pytest.MonkeyPatch):
        from langflow.cli import preflight
        from langflow.cli.preflight import CheckResult

        monkeypatch.delenv("PGVECTOR_CONNECTION_STRING", raising=False)
        monkeypatch.setenv("OPENSEARCH_URL", "https://opensearch.internal:9200")

        async def healthy():
            return CheckResult("ok", "OpenSearch reachable")

        async def broken():
            return CheckResult("fail", "could not reach MongoDB Atlas", "Check Network Access.")

        monkeypatch.setattr(preflight, "probe_opensearch", healthy)
        monkeypatch.setattr(preflight, "probe_mongodb", broken)
        result = await preflight.probe_vector_backend(None)
        assert result.status == "warn"
        assert "MongoDB Atlas unhealthy" in result.detail

    @needs_atlas
    async def test_reachable_cluster_is_ok(self, monkeypatch: pytest.MonkeyPatch):
        from langflow.cli import preflight

        monkeypatch.setenv("MONGODB_ATLAS_URI", ATLAS_URI)
        result = await preflight.probe_mongodb()
        assert result.status == "ok", result.remediation


def test_old_class_name_still_imports():
    # Langflow 1.10 to 1.14 exported the stub as MongoAtlasBackend; old imports must keep working.
    from lfx.base.knowledge_bases.backends import MongoAtlasBackend as New
    from lfx.base.knowledge_bases.backends import MongoAtlasBackend as Old

    assert Old is New
