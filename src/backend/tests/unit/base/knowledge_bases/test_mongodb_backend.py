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
from urllib.parse import quote_plus
from uuid import uuid4

import pytest
from lfx.base.knowledge_bases.backends import mongodb
from lfx.base.knowledge_bases.backends.mongodb import MongoAtlasBackend
from lfx.utils import ssrf_protection
from lfx.utils.ssrf_protection import SSRFProtectionError

ATLAS_URI = os.getenv("LANGFLOW_TEST_MONGODB_ATLAS_URI", "")
needs_atlas = pytest.mark.skipif(not ATLAS_URI, reason="set LANGFLOW_TEST_MONGODB_ATLAS_URI to an Atlas Local URI")


class _FakeSettingsReader(mongodb.MongoAtlasSettingsReader):
    """Answers setting lookups from a test function instead of Langflow variables or the env."""

    def __init__(self, backend: MongoAtlasBackend, fake) -> None:
        super().__init__(backend)
        self._fake = fake

    async def lookup(self, field: str, default_name: str) -> tuple[str | None, str]:
        return await self._fake(field, default_name)


def make_backend(
    uri: str | None,
    *,
    source: str = "environment",
    db_name: str | None = None,
    kb_name: str = "kb",
    user_id=None,
    **config,
) -> MongoAtlasBackend:
    """A backend that finds ``uri`` and ``db_name`` without a variable service or the env.

    ``source`` says who set the URI: ``"environment"`` is the operator, ``"variable"`` the user.
    Each backend gets its own answers, so two backends in one test can sit on two clusters.
    ``MongoAtlasSettingsReader.lookup`` itself is tested in ``TestSecretLookup``.
    """
    backend = MongoAtlasBackend(kb_name, backend_config=config, user_id=user_id or uuid4())

    async def fake_lookup(field: str, _default: str):
        if field == "uri_variable" and uri:
            return uri, source
        if field == "db_name_variable" and db_name:
            return db_name, "environment"
        return None, "missing"

    backend._settings_reader = lambda: _FakeSettingsReader(backend, fake_lookup)  # type: ignore[method-assign]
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


def _with_login(uri: str, login: str) -> str:
    """Swap the login in a connection string, whatever characters the old password has."""
    scheme, _, rest = uri.partition("://")
    return f"{scheme}://{login}@{rest.partition('@')[2]}"  # an "@" in a login is always written as %40


def test_the_login_is_swapped_whatever_the_password():
    uri = "mongodb://lf:p%40ss%2F1@db.example.com:27017/?directConnection=true"
    assert _with_login(uri, "ro:pw") == "mongodb://ro:pw@db.example.com:27017/?directConnection=true"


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
        assert backend.store_location[:2] == (("db.example.com",), "langflow")

    async def test_db_name_from_variable(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(mongodb, "validate_mongodb_uri", lambda *_: None)
        backend = make_backend("mongodb://u:p@db.example.com/?x=1", db_name="kbs")  # pragma: allowlist secret
        await backend.ensure_ready()
        # Two KBs on one cluster and database compare equal, and no credential leaks into the location.
        assert backend.store_location[:2] == (("db.example.com",), "kbs")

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
        assert c.store_location[:2] == (("a:1", "b:2"), "langflow")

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


class TestHumanReview:
    """Points from the first human review. None of these needs a server."""

    @pytest.mark.parametrize("allowed", ["", "allowed.example.com"])
    @pytest.mark.parametrize(
        "uri",
        [
            "mongodb+srv://#.evil.test/",
            "mongodb+srv://allowed.example.com#.evil.test/",
            "mongodb+srv://allowed.example.com\\.evil.test/",
            "mongodb://allowed.example.com%2eevil.test/",
            "mongodb:///",
        ],
    )
    def test_a_host_the_allow_list_could_misread_is_refused(self, monkeypatch: pytest.MonkeyPatch, uri, allowed):
        import pymongo.uri_parser

        monkeypatch.setenv("LANGFLOW_KB_ALLOWED_HOSTS", allowed)
        looked_up: list[str] = []
        monkeypatch.setattr(pymongo.uri_parser, "parse_uri", lambda u, **_: looked_up.append(u) or {"nodelist": []})
        with pytest.raises(ValueError, match="MY_ATLAS"):
            mongodb.validate_mongodb_uri(uri, "MY_ATLAS", "variable")
        assert looked_up == []  # refused before any DNS lookup

    @pytest.mark.parametrize("source", ["environment", "variable"])
    async def test_a_refused_host_is_only_named_in_the_server_log(self, monkeypatch: pytest.MonkeyPatch, source):
        from lfx.utils.ssrf_protection import SSRFProtectionError

        def blocked(host):
            msg = f"Hostname {host} resolves to blocked IP address(es): 10.0.0.9"
            raise SSRFProtectionError(msg)

        logged: list[str] = []
        monkeypatch.setattr(mongodb, "validate_connector_hostname_for_ssrf", blocked)
        monkeypatch.setattr(mongodb.logger, "warning", lambda fmt, *a: logged.append(fmt % a))
        monkeypatch.setenv("LANGFLOW_KB_ALLOWED_HOSTS", "")
        with pytest.raises(SSRFProtectionError, match="'MY_ATLAS'") as info:
            mongodb.validate_mongodb_uri("mongodb://secret-cluster.corp.example/", "MY_ATLAS", source)
        shown = mongodb.MongoAtlasErrors.explain(info.value)
        assert "secret-cluster" not in shown
        assert "10.0.0.9" not in shown
        assert "OpenSearch" not in shown
        assert "secret-cluster" in logged[0]

    async def test_an_upload_refuses_an_index_that_failed_to_build(self, monkeypatch: pytest.MonkeyPatch):
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError

        async def failed(_self):
            fields = [{"type": "vector", "numDimensions": 8, "similarity": "cosine"}]
            return [{"name": mongodb.INDEX_NAME, "status": "FAILED", "latestDefinition": {"fields": fields}}]

        monkeypatch.setattr(mongodb, "validate_mongodb_uri", lambda *_: None)
        monkeypatch.setattr(mongodb.MongoAtlasIndexManager, "search_indexes", failed)
        backend = make_backend("mongodb://db.example.com")
        with pytest.raises(BackendConfigurationError, match="could not build"):
            await backend.ensure_index(8)
        assert backend._index_dimension is None  # the next upload checks again
        await backend.teardown()

    @pytest.mark.parametrize(
        "call",
        [
            lambda b: b.ensure_index(8),
            lambda b: b.similarity_search("t", 1),
            lambda b: b.count(),
            lambda b: b.delete_by({"job_id": "j"}),
            lambda b: b.delete_collection(),
            lambda b: anext(b.iter_documents()),
            lambda b: b.get_documents_by_ids(["1"]),
        ],
        ids=["upload", "search", "count", "delete", "drop", "stream", "read"],
    )
    async def test_an_unreachable_server_is_only_named_in_the_server_log(self, monkeypatch: pytest.MonkeyPatch, call):
        from langchain_core.embeddings import DeterministicFakeEmbedding
        from pymongo.errors import ServerSelectionTimeoutError

        logged: list[str] = []
        monkeypatch.setattr(mongodb.logger, "error", lambda fmt, *a: logged.append(fmt % a))
        monkeypatch.setattr(mongodb, "SERVER_SELECTION_TIMEOUT_MS", 50)
        monkeypatch.setattr(mongodb, "validate_mongodb_uri", lambda *_: None)
        monkeypatch.setattr(mongodb.MongoAtlasUriPolicy, "check", lambda *_: None)
        backend = make_backend("mongodb://127.0.0.1:1/")
        backend.embedding_function = DeterministicFakeEmbedding(size=8)
        with pytest.raises(ServerSelectionTimeoutError, match="Could not reach") as info:  # same type: it is retried
            await call(backend)
        assert "127.0.0.1" not in str(info.value)
        assert any("127.0.0.1" in line for line in logged)
        await backend.teardown()

    @pytest.mark.parametrize(
        ("name", "args"), [("AutoReconnect", ()), ("NetworkTimeout", ()), ("OperationFailure", (6,))]
    )
    async def test_an_upload_cut_off_midway_does_not_name_the_server(self, monkeypatch: pytest.MonkeyPatch, name, args):
        import pymongo.errors
        from lfx.base.knowledge_bases.backends.base import IngestedDocument

        error = getattr(pymongo.errors, name)

        async def index_is_there(*_):
            return None

        class _Dropped:
            async def bulk_write(self, *_, **__):
                msg = "secret-shard.corp.example:27017: connection closed"
                raise error(msg, *args)

        monkeypatch.setattr(mongodb.MongoAtlasUriPolicy, "check", lambda *_: None)
        monkeypatch.setattr(mongodb.MongoAtlasBackend, "ensure_index", index_is_there)
        monkeypatch.setattr(mongodb.MongoAtlasBackend, "_collection", lambda _self: _Dropped())
        backend = make_backend("mongodb://db.example.com")
        # The storage guard sends every upload through this inherited method.
        with pytest.raises(error) as info:
            await backend.add_embedded_documents([IngestedDocument(id="1", content="t", embedding=[1.0] * 8)])
        assert "secret-shard" not in str(info.value)
        assert str(info.value).startswith("MongoDB Atlas")
        await backend.teardown()

    async def test_a_role_missing_on_the_first_command_says_so(self, monkeypatch: pytest.MonkeyPatch):
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError
        from pymongo.errors import OperationFailure

        class _Denied:
            async def list_search_indexes(self, *_):
                msg = "user is not allowed to do action [listSearchIndexes] on [lf.kb]"
                raise OperationFailure(msg, 8000)

        monkeypatch.setattr(mongodb.MongoAtlasUriPolicy, "check", lambda *_: None)
        monkeypatch.setattr(mongodb.MongoAtlasBackend, "_collection", lambda _self: _Denied())
        backend = make_backend("mongodb://db.example.com")
        with pytest.raises(BackendConfigurationError, match="readWrite"):  # permanent, so it isn't retried
            await backend.ensure_index(8)
        await backend.teardown()

    @pytest.mark.parametrize("saved", [None, "", "cosine", "euclidean", "dotProduct"])
    def test_a_saved_similarity_still_loads(self, saved):
        config = {} if saved is None else {"similarity": saved}
        assert make_backend("mongodb://db.example.com", **config).similarity.value == (saved or "cosine")

    @pytest.mark.parametrize("wrong", ["dot", "Cosine", "dotproduct", 5, ["cosine"]])
    async def test_the_connection_test_refuses_an_unknown_similarity(self, monkeypatch: pytest.MonkeyPatch, wrong):
        async def never(_self):
            pytest.fail("the settings are checked before the server is asked")

        monkeypatch.setattr(mongodb.MongoAtlasBackend, "ensure_ready", never)
        backend = make_backend("mongodb://db.example.com", similarity=wrong)
        result = await backend.test_connection()
        assert not result.ok
        assert "cosine, euclidean, dotProduct" in result.message

    def test_a_missing_role_is_not_a_wrong_password(self):
        from pymongo.errors import OperationFailure

        denied = OperationFailure("user is not allowed to do action [createIndex] on [lf.kb]", code=8000)
        wrong = OperationFailure("bad auth : authentication failed", code=8000)
        assert "readWrite" in mongodb.MongoAtlasErrors.explain(denied)
        assert "readWrite" in str(mongodb.MongoAtlasErrors.index_refused(denied))
        assert "authentication failed" in mongodb.MongoAtlasErrors.explain(wrong)

    @pytest.mark.parametrize(
        ("text", "says"),
        [
            ("you are over your space quota, using 513 MB of 512 MB", "storage is full"),
            ("Too many requests: throttled", "refused the request"),
        ],
    )
    def test_a_full_or_busy_cluster_is_not_a_wrong_password(self, text, says):
        from pymongo.errors import OperationFailure

        shown = str(mongodb.MongoAtlasErrors.without_address(OperationFailure(text, 8000)))
        assert says in shown
        assert "password" not in shown

    async def test_an_upload_waits_for_an_index_that_is_being_deleted(self, monkeypatch: pytest.MonkeyPatch):
        async def deleting(_self):
            return [{"name": mongodb.INDEX_NAME, "status": "DELETING"}]

        async def finished(_self):
            return False

        monkeypatch.setattr(mongodb.MongoAtlasUriPolicy, "check", lambda *_: None)
        monkeypatch.setattr(mongodb.MongoAtlasIndexManager, "search_indexes", deleting)
        monkeypatch.setattr(mongodb.MongoAtlasIndexManager, "is_unfinished", finished)
        backend = make_backend("mongodb://db.example.com")
        with pytest.raises(RuntimeError, match="still deleting"):  # not a permanent error, so it is retried
            await backend.ensure_index(8)
        await backend.teardown()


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
        bad_uri = _with_login(ATLAS_URI, f"{quote_plus(parsed['username'])}:wrong-pass-123")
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

    @pytest.mark.parametrize("status", ["ok", "fail"])
    async def test_mongodb_alone_decides_the_gate(self, monkeypatch: pytest.MonkeyPatch, status: str):
        # Atlas is then the default for new KBs, so a prod boot needs it reachable and nothing else.
        from langflow.cli import preflight
        from langflow.cli.preflight import CheckResult

        monkeypatch.delenv("PGVECTOR_CONNECTION_STRING", raising=False)
        monkeypatch.delenv("OPENSEARCH_URL", raising=False)
        monkeypatch.setenv("MONGODB_ATLAS_URI", "mongodb://db.example.com")

        async def probe():
            return CheckResult(status, "MongoDB Atlas probe", "Check Network Access.")

        monkeypatch.setattr(preflight, "probe_mongodb", probe)
        result = await preflight.probe_vector_backend(None)
        assert result.status == status

    async def test_broken_default_beside_healthy_mongodb_fails(self, monkeypatch: pytest.MonkeyPatch):
        # OpenSearch stays the default, so a healthy Atlas can't hide that new KBs would fail.
        from langflow.cli import preflight
        from langflow.cli.preflight import CheckResult

        monkeypatch.delenv("PGVECTOR_CONNECTION_STRING", raising=False)
        monkeypatch.setenv("OPENSEARCH_URL", "https://opensearch.internal:9200")
        monkeypatch.setenv("MONGODB_ATLAS_URI", "mongodb://db.example.com")

        async def healthy():
            return CheckResult("ok", "MongoDB Atlas reachable")

        async def broken():
            return CheckResult("fail", "could not reach OpenSearch", "Verify OPENSEARCH_URL.")

        monkeypatch.setattr(preflight, "probe_opensearch", broken)
        monkeypatch.setattr(preflight, "probe_mongodb", healthy)
        result = await preflight.probe_vector_backend(None)
        assert result.status == "fail"
        assert "default vector backend OpenSearch is unreachable" in result.detail
        assert "unset OPENSEARCH_URL so MongoDB Atlas becomes the default" in result.remediation

    @pytest.mark.parametrize(
        ("opensearch", "advice"),
        [
            ("ok", "unset PGVECTOR_CONNECTION_STRING so OpenSearch becomes the default"),
            ("fail", "unset PGVECTOR_CONNECTION_STRING and OPENSEARCH_URL so MongoDB Atlas becomes the default"),
        ],
    )
    async def test_advice_names_the_store_that_would_really_be_next(
        self, monkeypatch: pytest.MonkeyPatch, opensearch: str, advice: str
    ):
        from langflow.cli import preflight
        from langflow.cli.preflight import CheckResult

        monkeypatch.setenv("PGVECTOR_CONNECTION_STRING", "postgresql://db.example.com/v")
        monkeypatch.setenv("OPENSEARCH_URL", "https://opensearch.internal:9200")
        monkeypatch.setenv("MONGODB_ATLAS_URI", "mongodb://db.example.com")

        def probe(status: str):
            async def run(*_args):
                return CheckResult(status, "probe")

            return run

        monkeypatch.setattr(preflight, "probe_pgvector", probe("fail"))
        monkeypatch.setattr(preflight, "probe_opensearch", probe(opensearch))
        monkeypatch.setattr(preflight, "probe_mongodb", probe("ok"))
        result = await preflight.probe_vector_backend(None)
        assert result.status == "fail"
        assert advice in result.remediation

    @pytest.mark.parametrize(
        ("others", "expected"),
        [
            ({}, "mongodb"),
            ({"OPENSEARCH_URL": "https://os.example.com"}, "opensearch"),
            ({"PGVECTOR_CONNECTION_STRING": "postgresql://db.example.com/v"}, "postgres"),
        ],
    )
    def test_default_only_when_no_other_shared_store(self, monkeypatch: pytest.MonkeyPatch, others, expected):
        from lfx.base.knowledge_bases.backends.postgres import resolve_default_kb_backend

        for name in ("OPENSEARCH_URL", "PGVECTOR_CONNECTION_STRING"):
            monkeypatch.delenv(name, raising=False)
        for name, value in others.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setenv("MONGODB_ATLAS_URI", "mongodb://db.example.com")
        assert resolve_default_kb_backend() == expected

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


# ---- PR 3: collection and vector index per KB -------------------------------


@pytest.fixture
async def atlas_backend():
    """Build backends on Atlas Local, each test in its own database, dropped afterwards."""
    if not ATLAS_URI:
        pytest.skip("set LANGFLOW_TEST_MONGODB_ATLAS_URI to an Atlas Local URI")
    db_name = f"lf_test_{uuid4().hex[:12]}"
    made: list[MongoAtlasBackend] = []

    def _make(uri: str = ATLAS_URI, **kwargs) -> MongoAtlasBackend:
        backend = make_backend(uri, db_name=db_name, **kwargs)
        made.append(backend)
        return backend

    yield _make
    cleanup = make_backend(ATLAS_URI, db_name=db_name)
    await cleanup.ensure_ready()
    await cleanup._get_client().drop_database(db_name)
    for backend in [*made, cleanup]:
        await backend.teardown()


class TestNaming:
    async def test_same_kb_name_different_owners_get_different_collections(self):  # 2.3
        a = make_backend("mongodb://h", kb_name="docs")
        b = make_backend("mongodb://h", kb_name="docs")
        assert a.collection_name != b.collection_name
        assert a.collection_name.startswith("lf_")

    async def test_staging_copy_never_uses_the_live_collection(self):
        owner = uuid4()
        live, staged = make_backend("mongodb://h", user_id=owner), make_backend("mongodb://h", user_id=owner)
        staged.staging_token = "deploy-1"  # what staging() sets; staging() itself arrives in PR 9  # noqa: S105
        assert staged.collection_name != live.collection_name

    async def test_tenant_cannot_borrow_an_owner_scoped_name(self):
        other = make_backend("mongodb://h", kb_name="theirs")
        mine = make_backend("mongodb://h", collection_name=other.collection_name)
        with pytest.raises(ValueError, match="reserved"):
            _ = mine.collection_name

    async def test_missing_owner_fails_closed(self):
        backend = MongoAtlasBackend("kb", backend_config={})
        with pytest.raises(ValueError, match="user_id"):
            _ = backend.collection_name

    @pytest.mark.parametrize(
        ("similarity", "metric"), [("cosine", "cosine"), ("euclidean", "l2"), ("dotProduct", "inner_product")]
    )
    def test_similarity_maps_to_langflow_metric(self, similarity: str, metric: str):
        assert make_backend("mongodb://h", similarity=similarity).distance_metric == metric

    def test_unknown_similarity_is_rejected(self):
        with pytest.raises(ValueError, match="similarity"):
            _ = make_backend("mongodb://h", similarity="manhattan").distance_metric


class TestConcurrentFirstUpload:
    """Two first uploads at once both see no index and both create it (no Atlas needed)."""

    async def _race(self, monkeypatch: pytest.MonkeyPatch, *, winner: dict | None, server_saw_it: bool = False):
        from pymongo.errors import CollectionInvalid, OperationFailure

        monkeypatch.setattr(mongodb, "validate_mongodb_uri", lambda *_: None)
        backend = make_backend("mongodb://db.example.com")
        await backend.ensure_ready()
        seen = iter([None, winner])  # no index at first; then whatever the other upload left

        async def index_field(*_, **__):
            return next(seen)

        class Coll:
            async def find_one(self, *_):
                return None

            async def create_indexes(self, _models):
                return []

            async def index_information(self):
                return {"_id_": {}, "metadata.job_id_1": {}}

            async def create_search_index(self, _model):
                msg = "Index already exists"
                raise OperationFailure(msg, code=68)

        class Db:
            async def create_collection(self, _name):
                if server_saw_it:  # both uploads passed pymongo's check; the server refuses the second
                    msg = "Collection already exists. NS: lf.kb"
                    raise OperationFailure(msg, code=48)
                msg = "exists"
                raise CollectionInvalid(msg)

        monkeypatch.setattr(mongodb.MongoAtlasIndexManager, "vector_field", index_field)
        monkeypatch.setattr(backend, "_collection", Coll)
        monkeypatch.setattr(backend, "_get_client", lambda: {backend._settings.db_name: Db()})
        await backend.ensure_index(8)
        return backend

    async def test_loser_uses_the_winners_index(self, monkeypatch: pytest.MonkeyPatch):
        backend = await self._race(monkeypatch, winner={"type": "vector", "numDimensions": 8})
        assert backend._index_dimension == 8

    async def test_loser_told_by_the_server_uses_the_winners_index(self, monkeypatch: pytest.MonkeyPatch):
        backend = await self._race(monkeypatch, winner={"type": "vector", "numDimensions": 8}, server_saw_it=True)
        assert backend._index_dimension == 8

    async def test_winner_with_another_dimension_is_still_refused(self, monkeypatch: pytest.MonkeyPatch):
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError

        with pytest.raises(BackendConfigurationError, match="dimension"):
            await self._race(monkeypatch, winner={"type": "vector", "numDimensions": 4})

    async def test_real_refusal_still_fails(self, monkeypatch: pytest.MonkeyPatch):
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError

        with pytest.raises(BackendConfigurationError, match="refused"):
            await self._race(monkeypatch, winner=None)

    @pytest.mark.parametrize("chunk", [None, {"_id": "c0"}])
    async def test_leftover_index_that_stays_fails_for_a_retry(self, monkeypatch: pytest.MonkeyPatch, chunk):
        monkeypatch.setattr(mongodb, "LEFTOVER_INDEX_TIMEOUT_S", 0)
        calls: list[str] = []

        class Coll:
            async def drop_search_index(self, _name):
                calls.append("drop index")

            async def find_one(self, *_args):
                return chunk

            async def drop(self):
                calls.append("drop collection")

        async def still_listed(_self):
            return [{"name": mongodb.INDEX_NAME, "queryable": True}]

        monkeypatch.setattr(mongodb.MongoAtlasIndexManager, "search_indexes", still_listed)
        manager = mongodb.MongoAtlasIndexManager(None, Coll(), "lf_x", "kb")
        with pytest.raises(RuntimeError, match="still removing the old index"):
            await manager._clear_leftover_index()
        # A retry starts from a clean slate, but chunks that another upload has written are never dropped.
        assert calls == (["drop index"] if chunk else ["drop index", "drop collection"])

    async def test_retry_after_a_lost_connection_does_not_trust_the_leftover(self, monkeypatch: pytest.MonkeyPatch):
        """The first upload loses its connection while it removes a deleted KB's index."""
        from pymongo.errors import AutoReconnect, CollectionInvalid

        def index(dimension: int) -> dict:
            fields = [{"type": "vector", "numDimensions": dimension, "similarity": "cosine"}]
            return {"name": mongodb.INDEX_NAME, "queryable": True, "latestDefinition": {"fields": fields}}

        class Atlas:
            """One collection, on which Atlas still lists the 4-wide index of the deleted KB."""

            def __init__(self):
                self.exists = False
                self.connected = False
                self.regular: dict = {"_id_": {}}
                self.search = [index(4)]

            async def create_collection(self, _name):
                if self.exists:
                    msg = "exists"
                    raise CollectionInvalid(msg)
                self.exists = True

            async def index_information(self):
                return self.regular

            async def find_one(self, *_args):
                return None

            async def drop_search_index(self, _name):
                if not self.connected:
                    msg = "connection lost"
                    raise AutoReconnect(msg)
                self.search = []

            async def create_indexes(self, _models):
                self.regular = {"_id_": {}, "metadata.job_id_1": {}}

            async def create_search_index(self, _model):
                self.search = [index(8)]

        atlas = Atlas()

        async def listed(_self):
            return atlas.search

        monkeypatch.setattr(mongodb, "validate_mongodb_uri", lambda *_: None)
        monkeypatch.setattr(mongodb.MongoAtlasIndexManager, "search_indexes", listed)
        backend = make_backend("mongodb://db.example.com")
        await backend.ensure_ready()
        monkeypatch.setattr(backend, "_collection", lambda: atlas)
        monkeypatch.setattr(backend, "_get_client", lambda: {backend._settings.db_name: atlas})
        with pytest.raises(AutoReconnect):
            await backend.ensure_index(8)

        atlas.connected = True
        await backend.ensure_index(8)
        assert atlas.search == [index(8)]
        assert atlas.regular.keys() > {"_id_"}


class TestVectorIndex:
    async def test_first_call_builds_collection_and_index(self, atlas_backend):
        backend = atlas_backend(similarity="euclidean")
        await backend.ensure_index(8)
        await _wait_queryable(backend)
        indexes = [i async for i in await backend._collection().list_search_indexes()]
        assert len(indexes) == 1
        index = indexes[0]
        assert index["name"] == mongodb.INDEX_NAME
        fields = index["latestDefinition"]["fields"]
        assert {"type": "vector", "path": "embedding", "numDimensions": 8, "similarity": "euclidean"} in fields
        assert {f["path"] for f in fields if f["type"] == "filter"} == {
            "metadata.job_id",
            "metadata.session_id",
            "metadata.end_user_id",
            "metadata.flow_id",
        }
        assert await backend.get_distance_metric() == "l2"

    async def test_second_call_changes_nothing(self, atlas_backend):
        backend = atlas_backend()
        await backend.ensure_index(8)
        await backend.ensure_index(8)
        indexes = [i async for i in await backend._collection().list_search_indexes()]
        assert len(indexes) == 1

    async def test_existing_index_is_reused_across_instances(self, atlas_backend):
        owner = uuid4()
        first = atlas_backend(user_id=owner)
        await first.ensure_index(8)
        before = [i["id"] async for i in await first._collection().list_search_indexes()]
        second = atlas_backend(user_id=owner)
        await second.ensure_index(8)
        after = [i["id"] async for i in await second._collection().list_search_indexes()]
        assert before == after

    async def test_dimension_mismatch_is_blocked(self, atlas_backend):  # 4.2
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError

        owner = uuid4()
        await atlas_backend(user_id=owner).ensure_index(8)
        with pytest.raises(BackendConfigurationError, match="8-dimension"):
            await atlas_backend(user_id=owner).ensure_index(16)

    async def test_refused_index_gives_generic_error_and_logs_raw(self, atlas_backend, monkeypatch):  # 3.1, 3.2
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError
        from pymongo.asynchronous.collection import AsyncCollection
        from pymongo.errors import OperationFailure

        raw = "The maximum number of FTS indexes has been reached for this instance size."

        async def refuse(*_args, **_kwargs):
            raise OperationFailure(raw, code=8)

        monkeypatch.setattr(AsyncCollection, "create_search_index", refuse)
        logged: list[str] = []
        monkeypatch.setattr(mongodb.logger, "error", lambda fmt, *a: logged.append(fmt % a))
        with pytest.raises(BackendConfigurationError) as info:
            await atlas_backend().ensure_index(8)
        assert raw not in str(info.value)
        assert "refused" in str(info.value)
        assert "delete an unused knowledge base" in str(info.value)  # tells the user what to do
        assert "outside Langflow" in str(info.value)  # other apps' indexes count toward the limit too
        assert any(raw in line for line in logged)

    async def test_plain_mongodb_without_search_says_so(self, atlas_backend, monkeypatch: pytest.MonkeyPatch):
        """A plain MongoDB server (no Atlas Search) answers 31082; say that, not "index limit"."""
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError
        from pymongo.asynchronous.collection import AsyncCollection
        from pymongo.errors import OperationFailure

        not_enabled = "Using Atlas Search Database Commands ... requires additional configuration"

        async def no_search(*_args, **_kwargs):
            raise OperationFailure(not_enabled, 31082)  # what a mongo:8 server answers to $listSearchIndexes

        monkeypatch.setattr(AsyncCollection, "list_search_indexes", no_search)
        with pytest.raises(BackendConfigurationError, match="doesn't support Atlas Vector Search") as info:
            await atlas_backend().ensure_index(8)  # the first upload
        assert "index limit" not in str(info.value)

    async def test_user_without_write_rights_gets_clear_error(self, atlas_backend):  # 2.1, 2.2
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError
        from pymongo.uri_parser import parse_uri

        parsed = parse_uri(ATLAS_URI)
        if not parsed["username"]:
            pytest.skip("Atlas Local container runs without auth")
        admin = atlas_backend()
        await admin.ensure_ready()
        user = f"ro_{uuid4().hex[:8]}"
        await admin._get_client()[admin._settings.db_name].command(
            "createUser",
            user,
            pwd="ro-pass-1",  # noqa: S106  # pragma: allowlist secret
            roles=[{"role": "read", "db": admin._settings.db_name}],
        )
        try:
            ro_uri = _with_login(ATLAS_URI, f"{user}:ro-pass-1")
            sep = "&" if "?" in ro_uri else "?"
            reader = atlas_backend(f"{ro_uri}{sep}authSource={admin._settings.db_name}")
            with pytest.raises(BackendConfigurationError, match="readWrite"):
                await reader.ensure_index(8)
        finally:
            await admin._get_client()[admin._settings.db_name].command("dropUser", user)


# ---- PR 4: write path and Atlas error handling -----------------------------


def _docs(*texts: str, job: str = "job-1"):
    from langchain_core.documents import Document

    return [Document(id=f"chunk-{i}", page_content=t, metadata={"job_id": job, "n": i}) for i, t in enumerate(texts)]


@pytest.fixture
def embeddings():
    from langchain_core.embeddings import DeterministicFakeEmbedding

    return DeterministicFakeEmbedding(size=8)


class TestWrites:
    async def test_add_documents_builds_index_and_stores_chunks(self, atlas_backend, embeddings):
        backend = atlas_backend()
        backend.embedding_function = embeddings
        assert await backend.add_documents(_docs("alpha", "beta", "gamma")) == 3
        stored = await backend._collection().find_one({"_id": "chunk-1"})
        assert stored["text"] == "beta"
        assert len(stored["embedding"]) == 8
        assert stored["metadata"] == {"job_id": "job-1", "n": 1}
        assert backend._index_dimension == 8

    async def test_same_chunks_twice_are_not_duplicated(self, atlas_backend, embeddings):  # 4.5, 1.8
        backend = atlas_backend()
        backend.embedding_function = embeddings
        await backend.add_documents(_docs("alpha", "beta"))
        # A re-ingest, or the ingestion helper's retry after a dropped connection, writes the same ids again.
        assert await backend.add_documents(_docs("alpha", "beta")) == 0
        assert await backend._collection().count_documents({}) == 2

    async def test_get_documents_by_ids_skips_missing(self, atlas_backend, embeddings):
        backend = atlas_backend()
        backend.embedding_function = embeddings
        await backend.add_documents(_docs("alpha", "beta"))
        found = await backend.get_documents_by_ids(["chunk-0", "nope", "chunk-0"])
        assert [d.id for d in found] == ["chunk-0"]
        assert found[0].page_content == "alpha"

    async def test_non_english_and_emoji_round_trip(self, atlas_backend, embeddings):  # 4.7
        backend = atlas_backend()
        backend.embedding_function = embeddings
        texts = ("日本語のテキスト", "Ünïcödé façade", "emoji 🚀🔥 test", "مرحبا بالعالم")
        await backend.add_documents(_docs(*texts))
        found = await backend.get_documents_by_ids([f"chunk-{i}" for i in range(4)])
        assert sorted(d.page_content for d in found) == sorted(texts)

    async def test_more_than_one_batch(self, atlas_backend, embeddings, monkeypatch):
        monkeypatch.setattr(mongodb, "WRITE_BATCH_SIZE", 3)
        backend = atlas_backend()
        backend.embedding_function = embeddings
        assert await backend.add_documents(_docs(*(f"t{i}" for i in range(10)))) == 10
        assert await backend._collection().count_documents({}) == 10

    async def test_chunk_over_16mb_gets_clear_error(self, atlas_backend, embeddings):  # 3.3
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError

        backend = atlas_backend()
        backend.embedding_function = embeddings
        with pytest.raises(BackendConfigurationError, match="16 MB"):
            await backend.add_documents(_docs("x" * (17 * 1024 * 1024)))

    async def test_needs_an_embedding_function(self, atlas_backend):
        with pytest.raises(ValueError, match="embedding function"):
            await atlas_backend().add_documents(_docs("alpha"))

    @pytest.mark.parametrize("bad", [[0.0] * 8, [float("nan")] + [0.1] * 7, [float("inf")] + [0.1] * 7])
    async def test_unusable_vector_fails_before_anything_is_written(self, atlas_backend, bad):
        """An all-zero, NaN or infinite vector from a broken embedder stops the upload: no index, no chunks."""
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError, IngestedDocument

        backend = atlas_backend()
        good = IngestedDocument(id="good", content="fine", metadata={}, embedding=[0.1] * 8)
        broken = IngestedDocument(id="broken", content="bad", metadata={}, embedding=bad)
        with pytest.raises(BackendConfigurationError, match="all-zero or NaN"):
            await backend.add_embedded_documents([good, broken])
        assert await backend._indexes().vector_field() is None  # nothing was set up or written
        assert await backend._collection().count_documents({}) == 0


class TestWriteErrors:
    """Which Atlas failures stop ingestion at once, and which the ingestion helper retries."""

    def _bulk_error(self, code: int, errmsg: str):
        from pymongo.errors import BulkWriteError

        return BulkWriteError({"writeErrors": [{"index": 0, "code": code, "errmsg": errmsg}]})

    @pytest.mark.parametrize(
        ("code", "errmsg", "expected"),
        [
            (8000, "you are over your space quota, using 513 MB of 512 MB", "storage is full"),  # 3.5 on M0
            (14031, "Out of disk space", "storage is full"),  # 3.5 on a dedicated tier
            (13, "not authorized on lf to execute command { update: ... }", "needs readWrite"),  # 2.1
            (8000, "user is not allowed to do action [insert] on [lf.kb]", "needs readWrite"),
        ],
    )
    def test_permanent_errors_become_configuration_errors(self, code, errmsg, expected):
        exc = self._bulk_error(code, errmsg)
        mapped = mongodb.MongoAtlasErrors.write_error(exc, mongodb.MongoAtlasErrors.write_codes(exc))
        assert expected in str(mapped)
        assert errmsg not in str(mapped)

    def test_a_chunk_about_space_quotas_is_not_a_full_cluster(self):
        from pymongo.errors import BulkWriteError

        op = {"u": {"text": "How to raise your space quota"}}
        busy = BulkWriteError({"writeErrors": [{"index": 0, "code": 8000, "errmsg": "rate limited", "op": op}]})
        assert "space quota" in str(busy)
        assert mongodb.MongoAtlasErrors.write_error(busy, {8000}) is None

    def test_throttling_is_left_for_the_retry_loop(self):  # 3.4
        from pymongo.errors import OperationFailure

        throttled = OperationFailure("rate limit exceeded for this tier", code=8000)
        assert mongodb.MongoAtlasErrors.write_error(throttled, {8000}) is None

    @pytest.mark.parametrize(("code", "permanent"), [(13, True), (8000, False)])
    async def test_chunk_text_never_leaves_in_errors_or_logs(
        self, atlas_backend, embeddings, monkeypatch, code, permanent
    ):
        """A BulkWriteError's text quotes the failed operation (chunk text). Only codes may travel on."""
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError
        from pymongo.asynchronous.collection import AsyncCollection
        from pymongo.errors import BulkWriteError, OperationFailure

        private_text = "SSN 078-05-1120 jane@example.com"

        async def failing_bulk_write(_self, ops, **_kwargs):
            op = {"q": {"_id": "c"}, "u": ops[0]._doc}  # what pymongo puts in its details
            raise BulkWriteError({"writeErrors": [{"index": 0, "code": code, "errmsg": "no", "op": op}]})

        monkeypatch.setattr(AsyncCollection, "bulk_write", failing_bulk_write)
        logged: list[str] = []
        monkeypatch.setattr(mongodb.logger, "error", lambda fmt, *a: logged.append(fmt % a))
        backend = atlas_backend()
        backend.embedding_function = embeddings
        with pytest.raises((BackendConfigurationError, OperationFailure)) as info:
            await backend.add_documents(_docs(private_text))
        assert isinstance(info.value, BackendConfigurationError) is permanent
        assert info.value.__cause__ is None
        assert info.value.__suppress_context__
        for text in (str(info.value), repr(info.value), *logged):
            assert "078-05-1120" not in text
        if not permanent:
            assert str(code) in str(info.value)  # the retry loop still sees a plain, retryable failure

    async def test_dropped_connection_is_retried_without_duplicates(
        self, atlas_backend, embeddings, monkeypatch
    ):  # 1.8
        """Run the real ingestion helper: the first write drops mid-batch, the retry finishes it."""
        from langflow.api.utils import kb_helpers
        from pymongo.asynchronous.collection import AsyncCollection
        from pymongo.errors import AutoReconnect

        real_bulk_write = AsyncCollection.bulk_write
        calls = {"n": 0}

        async def flaky_bulk_write(self, ops, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                await real_bulk_write(self, ops[:2], **kwargs)  # half the batch lands, then the line drops
                msg = "connection closed"
                raise AutoReconnect(msg)
            return await real_bulk_write(self, ops, **kwargs)

        monkeypatch.setattr(AsyncCollection, "bulk_write", flaky_bulk_write)
        monkeypatch.setattr(kb_helpers, "EXPONENTIAL_BACKOFF_MULTIPLIER", 0)

        class _NeverCancelled:
            async def get_job_by_job_id(self, _job_id):
                return None

        async def not_cancelled(*_args):
            return False

        monkeypatch.setattr(kb_helpers.KBIngestionHelper, "is_job_cancelled", staticmethod(not_cancelled))
        backend = atlas_backend()
        backend.embedding_function = embeddings
        result = await kb_helpers.KBIngestionHelper.write_documents_to_backend(
            documents=_docs("a", "b", "c", "d"), backend=backend, task_job_id=uuid4(), job_service=_NeverCancelled()
        )
        assert calls["n"] == 2
        assert result.processed == 4
        assert await backend._collection().count_documents({}) == 4


# ---- PR 5: search with $vectorSearch ---------------------------------------


async def _wait_queryable(backend: MongoAtlasBackend) -> None:
    """An upload doesn't wait for the index, and Atlas refuses a query until it is built."""
    import asyncio

    for _ in range(120):
        if any(index.get("queryable") for index in await backend._indexes().search_indexes()):
            return
        await asyncio.sleep(0.5)
    pytest.fail("the search index never became queryable")


async def _wait_searchable(backend: MongoAtlasBackend, expected: int) -> None:
    """Wait for the index, and for Atlas to sync new chunks into it about a second after the write."""
    import asyncio

    await _wait_queryable(backend)
    for _ in range(60):
        rows = await (
            await backend._collection().aggregate(
                [
                    {
                        "$vectorSearch": {
                            "index": mongodb.INDEX_NAME,
                            "path": "embedding",
                            "queryVector": [0.1] * backend._index_dimension,
                            "numCandidates": 1000,
                            "limit": 1000,
                        }
                    }
                ]
            )
        ).to_list()
        if len(rows) >= expected:
            return
        await asyncio.sleep(0.5)
    pytest.fail("Atlas never made the chunks searchable")


@pytest.fixture
async def searchable(atlas_backend, embeddings):
    """A KB holding six chunks across two sessions, two end users and two files, ready to search."""
    from langchain_core.documents import Document

    backend = atlas_backend()
    backend.embedding_function = embeddings
    rows = [
        ("apples are red", {"session_id": "s1", "end_user_id": "u1", "flow_id": "f1", "file_name": "fruit.txt"}),
        ("bananas are yellow", {"session_id": "s1", "end_user_id": "u1", "flow_id": "f1", "file_name": "fruit.txt"}),
        ("the sky is blue", {"session_id": "s2", "end_user_id": "u2", "flow_id": "f1", "file_name": "sky.txt"}),
        ("grass is green", {"session_id": "s2", "end_user_id": "u2", "flow_id": "f2", "file_name": "nature.txt"}),
        ("snow is white", {"session_id": "s2", "end_user_id": "u1", "flow_id": "f2", "file_name": "$weird.key"}),
        ("coal is black", {"session_id": "s3", "end_user_id": "u3", "flow_id": "f2", "file_name": "nature.txt"}),
    ]
    await backend.add_documents([Document(id=f"c{i}", page_content=t, metadata=m) for i, (t, m) in enumerate(rows)])
    await _wait_searchable(backend, len(rows))
    return backend


class TestSearch:
    async def test_closest_chunk_comes_first_with_score(self, searchable):
        results = await searchable.similarity_search("grass is green", k=3, with_scores=True)
        assert len(results) == 3
        doc, score = results[0]
        assert doc.page_content == "grass is green"
        assert doc.metadata["file_name"] == "nature.txt"
        assert score == pytest.approx(1.0)
        assert searchable.normalize_score(score) == pytest.approx(1.0)
        assert all(0 <= s <= 1 for _, s in results)
        assert "embedding" not in doc.metadata

    async def test_without_scores_returns_zero(self, searchable):
        results = await searchable.similarity_search("apples are red", k=1)
        assert results[0][1] == 0.0

    async def test_top_k_larger_than_kb_returns_everything(self, searchable):  # 4.6
        assert len(await searchable.similarity_search("anything", k=50)) == 6

    async def test_top_k_over_atlas_maximum_is_capped(self, searchable):
        """Atlas refuses a $vectorSearch limit over 10,000; the backend caps k instead of failing."""
        assert len(await searchable.similarity_search("anything", k=20_000)) == 6

    @pytest.mark.parametrize(
        ("where", "expected"),
        [
            ({"session_id": "s1"}, {"c0", "c1"}),
            ({"end_user_id": "u1"}, {"c0", "c1", "c4"}),
            ({"flow_id": "f2", "session_id": "s2"}, {"c3", "c4"}),
            ({"file_name": "nature.txt"}, {"c3", "c5"}),  # not an index filter field: filtered after the search
            ({"session_id": "s2", "file_name": "sky.txt"}, {"c2"}),  # both kinds at once
            ({"file_name": "$weird.key"}, {"c4"}),  # "$" and "." in a value are matched literally
            ({"session_id": "nobody"}, set()),
        ],
    )
    async def test_filters_return_only_matching_chunks(self, searchable, where, expected):  # 8.2, 8.3
        results = await searchable.similarity_search("colors", k=10, filter=where)
        assert {doc.id for doc, _ in results} == expected

    async def test_post_filter_still_fills_k(self, searchable):
        results = await searchable.similarity_search("colors", k=2, filter={"file_name": "nature.txt"})
        assert len(results) == 2

    @pytest.mark.parametrize(
        "where",
        [
            {"session_id": {"$ne": None}},  # operator smuggled in as a value
            {"session_id": ["s1", "s2"]},
            {"$where": "sleep(1000)"},
            {"metadata.session_id": "s1"},  # dotted path
            {"": "x"},
        ],
    )
    def test_operator_injection_is_refused(self, where):  # 4.4
        with pytest.raises(ValueError, match="filter"):
            mongodb.MongoAtlasFilter.split(where)

    async def test_empty_kb_returns_nothing(self, atlas_backend, embeddings):  # 4.3
        backend = atlas_backend()
        backend.embedding_function = embeddings
        assert await backend.similarity_search("anything", k=5) == []

    @pytest.mark.parametrize(
        ("status", "says"),
        [("BUILDING", "still indexing"), ("FAILED", "could not build")],  # a failed build never turns queryable
    )
    async def test_index_not_ready_says_so(self, atlas_backend, embeddings, monkeypatch, status, says):  # 4.1, 8.5
        from pymongo.asynchronous.collection import AsyncCollection

        building_index = {"name": mongodb.INDEX_NAME, "queryable": False, "status": status}

        class _Building:
            def __aiter__(self):
                async def gen():
                    yield building_index

                return gen()

            async def to_list(self):
                return [building_index]

        async def building(_self, *_args, **_kwargs):
            return _Building()

        monkeypatch.setattr(AsyncCollection, "list_search_indexes", building)
        backend = atlas_backend()
        backend.embedding_function = embeddings
        with pytest.raises(RuntimeError, match=says):
            await backend.similarity_search("anything", k=5)

    async def test_query_with_other_dimension_is_blocked(self, searchable):  # 4.2
        from langchain_core.embeddings import DeterministicFakeEmbedding
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError

        searchable.embedding_function = DeterministicFakeEmbedding(size=16)
        with pytest.raises(BackendConfigurationError, match="8-dimension"):
            await searchable.similarity_search("x", k=1)


# ---- PR 6: lifecycle: delete, count, size, teardown ------------------------


@pytest.mark.parametrize(("matches_at", "searches"), [(5, [20]), (21, [20, 10_000]), (None, [20, 10_000])])
async def test_a_match_outside_the_first_candidates_is_found(matches_at, searches):
    """A filter on a key the index doesn't hold runs after the search, so it can drop every candidate."""
    limits: list[int] = []

    class Rows:
        def __init__(self, rows):
            self.rows = rows

        async def to_list(self):
            return self.rows

    class Collection:
        async def aggregate(self, pipeline):
            limits.append(pipeline[0]["$vectorSearch"]["limit"])
            found = matches_at is not None and matches_at <= limits[-1]
            return Rows([{"_id": "c", "text": "match", "score": 0.5}] if found else [])

    results = await mongodb.MongoAtlasVectorSearcher(Collection()).search(
        [1.0], 1, {"file_name": "nature.txt"}, with_scores=True
    )
    assert [doc.id for doc, _ in results] == ([] if matches_at is None else ["c"])
    assert limits == searches


@pytest.mark.parametrize(("stored", "refused"), [(None, False), (8, False), (16, True)])
async def test_a_lost_index_is_rebuilt_only_for_the_stored_vectors(monkeypatch: pytest.MonkeyPatch, stored, refused):
    """The index was deleted in Atlas, the chunks are still there, and the embedding model may have changed."""
    from lfx.base.knowledge_bases.backends.base import BackendConfigurationError

    created: list[int] = []

    class Collection:
        async def find_one(self, *_):
            return stored and {"_id": "c", "embedding": [0.0] * stored}

    class Indexes:
        async def vector_field(self, **_):
            return None

        async def create(self, dimension, _similarity):
            created.append(dimension)
            return {"numDimensions": dimension}

    monkeypatch.setattr(mongodb, "validate_mongodb_uri", lambda *_: None)
    backend = make_backend("mongodb://db.example.com")
    monkeypatch.setattr(backend, "_collection", Collection)
    monkeypatch.setattr(backend, "_indexes", Indexes)
    if refused:
        with pytest.raises(BackendConfigurationError, match="built with 16-dimension embeddings"):
            await backend.ensure_index(8)
    else:
        await backend.ensure_index(8)
    assert created == ([] if refused else [8])


async def test_a_copy_from_a_moved_kb_is_refused(monkeypatch: pytest.MonkeyPatch):
    """Its chunks are elsewhere, so copying nothing must not look like a finished copy."""
    from lfx.base.knowledge_bases.backends.base import MissingDataError

    class NoCollections:
        async def list_collection_names(self, **_):
            return []

    monkeypatch.setattr(mongodb, "validate_mongodb_uri", lambda *_: None)
    source, target = (make_backend("mongodb://db.example.com") for _ in range(2))
    target.kb_name = "another"
    source.recorded_chunks = 3
    monkeypatch.setattr(source, "_database", NoCollections)
    with pytest.raises(MissingDataError):
        await target.copy_from(source)


async def _search_indexes(backend: MongoAtlasBackend) -> list[dict]:
    return [i async for i in await backend._collection().list_search_indexes()]


@pytest.mark.parametrize("has_index", [True, False])
async def test_deleting_a_kb_drops_its_index_before_the_collection(monkeypatch: pytest.MonkeyPatch, *, has_index: bool):
    # An index dropped together with its collection counts towards the cluster's index limit for
    # about 20 more seconds. A KB that never had an upload has no index to drop.
    from pymongo.errors import OperationFailure

    dropped = []

    class _Collection:
        async def drop_search_index(self, name: str) -> None:
            dropped.append(name)
            if not has_index:
                msg = "index not found"
                raise OperationFailure(msg)

        async def drop(self) -> None:
            dropped.append("collection")

    async def ready() -> None: ...

    backend = make_backend("mongodb://db.example.com")
    monkeypatch.setattr(backend, "ensure_ready", ready)
    monkeypatch.setattr(backend, "_collection", _Collection)
    await backend.delete_collection()
    assert dropped == [mongodb.INDEX_NAME, "collection"]


class TestLifecycle:
    async def test_count_and_read_only_count(self, atlas_backend, embeddings):
        backend = atlas_backend()
        backend.embedding_function = embeddings
        assert await backend.read_only_count() is None  # nothing uploaded, nothing created
        assert await backend.count() == 0
        assert await backend.read_only_count() is None  # count() didn't create the collection either
        await backend.add_documents(_docs("a", "b", "c"))
        assert await backend.count() == 3
        assert await backend.read_only_count() == 3

    async def test_storage_size(self, atlas_backend, embeddings):
        backend = atlas_backend()
        backend.embedding_function = embeddings
        assert await backend.storage_size_bytes() == 0  # no collection yet: unknown, not an error
        await backend.add_documents(_docs(*(f"chunk number {i}" for i in range(50))))
        assert await backend.storage_size_bytes() > 0

    async def test_delete_by_job_removes_only_that_job(self, atlas_backend, embeddings):
        backend = atlas_backend()
        backend.embedding_function = embeddings
        await backend.add_documents(_docs("a", "b", job="job-1"))
        from langchain_core.documents import Document

        await backend.add_documents([Document(id="other", page_content="c", metadata={"job_id": "job-2"})])
        await backend.delete_by({"job_id": "job-1"})
        assert [d["_id"] async for d in backend._collection().find({})] == ["other"]

    async def test_delete_by_end_user_and_session(self, searchable):  # 8.4
        await searchable.delete_by({"end_user_id": "u1"})
        assert await searchable.count() == 3
        assert await searchable._collection().count_documents({"metadata.end_user_id": "u1"}) == 0
        await searchable.delete_by({"session_id": "s2"})
        assert {d["_id"] async for d in searchable._collection().find({})} == {"c5"}

    async def test_empty_filter_deletes_nothing(self, searchable):
        await searchable.delete_by({})
        assert await searchable.count() == 6

    async def test_delete_by_refuses_injection(self, searchable):  # 4.4
        with pytest.raises(ValueError, match="filter"):
            await searchable.delete_by({"session_id": {"$exists": True}})
        assert await searchable.count() == 6

    async def test_delete_by_refuses_none(self, searchable):
        # {"$eq": None} would also match every chunk without the field.
        with pytest.raises(ValueError, match="needs a value"):
            await searchable.delete_by({"end_user_id": None})
        assert await searchable.count() == 6

    async def test_delete_collection_leaves_nothing_behind(self, atlas_backend, embeddings):  # 5.1
        backend = atlas_backend()
        backend.embedding_function = embeddings
        await backend.add_documents(_docs("a", "b"))
        await backend.delete_collection()
        db = backend._get_client()[backend._settings.db_name]
        assert backend.collection_name not in await db.list_collection_names()
        assert await _search_indexes(backend) == []
        assert await backend.read_only_count() is None
        await backend.delete_collection()  # deleting twice is fine

    async def test_new_upload_after_delete_builds_a_fresh_index(self, atlas_backend):
        from langchain_core.embeddings import DeterministicFakeEmbedding

        backend = atlas_backend()
        backend.embedding_function = DeterministicFakeEmbedding(size=8)
        await backend.add_documents(_docs("a"))
        await backend.delete_collection()
        backend.embedding_function = DeterministicFakeEmbedding(size=16)  # a new model is fine on an empty KB
        await backend.add_documents(_docs("a"))
        fields = (await _search_indexes(backend))[0]["latestDefinition"]["fields"]
        assert next(f for f in fields if f["type"] == "vector")["numDimensions"] == 16

    @pytest.mark.parametrize("size", [8, 16])
    async def test_recreating_a_deleted_kb_at_once_is_searchable(self, atlas_backend, size: int):
        # Atlas lists the deleted KB's index on the new collection for about a second. Trusting it
        # left the new chunks without an index (same size) or refused the upload (another size).
        import asyncio

        from langchain_core.embeddings import DeterministicFakeEmbedding

        owner = uuid4()
        old = atlas_backend(user_id=owner)
        old.embedding_function = DeterministicFakeEmbedding(size=8)
        await old.add_documents(_docs("a"))
        await old.delete_collection()
        new = atlas_backend(user_id=owner)
        new.embedding_function = DeterministicFakeEmbedding(size=size)
        await new.add_documents(_docs("b"))
        await asyncio.sleep(3)  # long enough for a leftover index to disappear
        await _wait_searchable(new, 1)  # a live cluster needs a few seconds more
        assert [doc.page_content for doc, _ in await new.similarity_search("b", 1)] == ["b"]

    async def test_index_deleted_by_hand_is_reported_then_rebuilt(self, atlas_backend, embeddings):  # 5.3
        import asyncio

        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError

        owner = uuid4()
        backend = atlas_backend(user_id=owner)
        backend.embedding_function = embeddings
        await backend.add_documents(_docs("a", "b"))
        await backend._collection().drop_search_index(mongodb.INDEX_NAME)
        for _ in range(60):  # Atlas drops search indexes in the background
            if not await _search_indexes(backend):
                break
            await asyncio.sleep(0.5)
        with pytest.raises(BackendConfigurationError, match="index is missing"):
            await backend.similarity_search("a", k=1)
        # The next upload (a fresh backend, as each request gets) rebuilds it.
        again = atlas_backend(user_id=owner)
        again.embedding_function = embeddings
        await again.add_documents(_docs("a", "b", "c"))
        await _wait_searchable(again, 3)
        assert len(await again.similarity_search("a", k=5)) == 3

    async def test_teardown_is_safe_twice_and_before_use(self, atlas_backend):
        backend = atlas_backend()
        await backend.teardown()
        await backend.ensure_ready()
        await backend.count()
        await backend.teardown()
        await backend.teardown()


# ---- PR 7: streaming reads -------------------------------------------------


@pytest.fixture
async def big_kb(atlas_backend):
    """10,000 chunks in three jobs, inserted straight into the collection (no embedding model needed)."""
    backend = atlas_backend()
    await backend.ensure_index(4)
    rows = [
        {
            "_id": f"c{i:05d}",
            "text": f"chunk {i}",
            "embedding": [0.1, 0.2, 0.3, float(i)],
            "metadata": {"job_id": f"j{i % 3}"},
        }
        for i in range(10_000)
    ]
    await backend._collection().insert_many(rows)
    return backend


@pytest.fixture
def closed_cursors(monkeypatch):
    """Record every pymongo cursor close, to prove a stream never leaves one open on the server."""
    from pymongo.asynchronous.cursor import AsyncCursor

    closed: list[AsyncCursor] = []
    real_close = AsyncCursor.close

    async def recording_close(self):
        closed.append(self)
        await real_close(self)

    monkeypatch.setattr(AsyncCursor, "close", recording_close)
    return closed


class TestStreaming:
    @pytest.mark.parametrize("name", ["iter_documents", "iter_job_documents"])
    async def test_readers_pass_the_storage_guard(self, big_kb, monkeypatch, name):
        """The app reads through langflow-base's storage guard, which refuses anything but async generators.

        The real Atlas run found this: plain ``def`` readers made every uploaded KB look empty.
        """
        import contextlib

        from langflow.services.knowledge_base_storage import runtime

        @contextlib.asynccontextmanager
        async def no_fence(*_args, **_kwargs):  # the guard's database lease, not under test here
            yield

        monkeypatch.setattr(runtime, "operation", no_fence)
        guarded = runtime._GuardedMethods(big_kb, record=None)
        reader = getattr(guarded, name)
        batches = reader(batch_size=4000) if name == "iter_documents" else reader("j0", batch_size=4000)
        assert sum([len(batch) async for batch in batches]) == (10_000 if name == "iter_documents" else 3334)

    async def test_streams_everything_in_batches(self, big_kb):
        sizes, ids = [], []
        async for batch in big_kb.iter_documents(batch_size=1000):
            sizes.append(len(batch))
            ids += [doc.id for doc in batch]
            assert all(doc.embedding is None for doc in batch)  # vectors only when asked for
        assert sizes == [1000] * 10
        assert len(set(ids)) == 10_000

    async def test_memory_stays_flat(self, big_kb):
        import tracemalloc

        tracemalloc.start()
        try:
            async for _batch in big_kb.iter_documents(batch_size=200, include_embeddings=True):
                pass
            _, streaming_peak = tracemalloc.get_traced_memory()
            tracemalloc.reset_peak()
            everything = await big_kb._collection().find({}).to_list()
            _, all_at_once_peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert len(everything) == 10_000
        assert streaming_peak < all_at_once_peak / 3

    async def test_include_embeddings(self, big_kb):
        async for batch in big_kb.iter_documents(batch_size=5, include_embeddings=True):
            assert batch[0].embedding == [0.1, 0.2, 0.3, 0.0]
            assert batch[0].metadata == {"job_id": "j0"}
            break

    async def test_stopping_early_closes_the_cursor(self, big_kb, closed_cursors):
        from contextlib import aclosing

        async with aclosing(big_kb.iter_documents(batch_size=100)) as batches:
            async for _batch in batches:
                assert closed_cursors == []
                break
        assert len(closed_cursors) == 1
        assert not closed_cursors[0].alive

    async def test_cancelling_closes_the_cursor(self, big_kb, closed_cursors):
        import asyncio

        started = asyncio.Event()

        async def consume():
            from contextlib import aclosing

            # Like every Langflow caller, wrap the stream in aclosing so a cancel closes it.
            async with aclosing(big_kb.iter_documents(batch_size=100)) as batches:
                async for _batch in batches:
                    started.set()
                    await asyncio.sleep(30)

        task = asyncio.create_task(consume())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(closed_cursors) == 1
        assert not closed_cursors[0].alive

    async def test_job_documents_are_only_that_job_in_stable_order(self, big_kb):
        async def read(job):
            return [doc.id async for batch in big_kb.iter_job_documents(job, batch_size=700) for doc in batch]

        first, second = await read("j1"), await read("j1")
        assert first == second == sorted(first)
        assert len(first) == await big_kb.count_job("j1") == 3333
        assert all(int(i[1:]) % 3 == 1 for i in first)

    async def test_job_documents_carry_vectors_and_resume_after_id(self, big_kb):
        batches = [b async for b in big_kb.iter_job_documents("j2", batch_size=1000)]
        assert all(doc.embedding is not None for doc in batches[0])
        last = batches[0][-1].id
        resumed = [d.id async for b in big_kb.iter_job_documents("j2", batch_size=1000, after_id=last) for d in b]
        assert resumed[0] > last
        assert len(resumed) + 1000 == await big_kb.count_job("j2")

    async def test_none_job_reads_every_chunk(self, big_kb):
        total = sum([len(b) async for b in big_kb.iter_job_documents(None, batch_size=5000)])
        assert total == 10_000

    async def test_kb_with_no_uploads_streams_nothing(self, atlas_backend):
        backend = atlas_backend()
        assert [b async for b in backend.iter_documents()] == []
        assert [b async for b in backend.iter_job_documents("j", batch_size=10)] == []
        assert await backend.count_job("j") == 0


# ---- PR 9: deploy staging and $merge ----------------------------------------


def _embedded(ids, *, text: str = "v1", width: int = 8):
    from lfx.base.knowledge_bases.backends import IngestedDocument

    return [
        IngestedDocument(
            id=f"c{i}", content=f"{text} {i}", metadata={"job_id": "job-1"}, embedding=[(i + 1) / 10] * width
        )
        for i in ids
    ]


async def _texts(backend: MongoAtlasBackend) -> dict[str, str]:
    """Every chunk in the store, id to text; a missing collection reads as empty."""
    found: dict[str, str] = {}
    async for batch in backend.iter_documents(batch_size=50, include_embeddings=False):
        found.update({doc.id: doc.content for doc in batch})
    return found


@pytest.fixture
def staged_pair(atlas_backend):
    """A live KB and one deploy's staging copy of it, both on Atlas Local."""

    def _make(token: str = "op-1") -> tuple[MongoAtlasBackend, MongoAtlasBackend]:  # noqa: S107 - a deploy id, not a secret
        live = atlas_backend()
        staged = live.staging(token)
        # The staging copy is a fresh instance; give it the same test-only variable lookup.
        staged._settings_reader = live._settings_reader  # type: ignore[method-assign]
        return live, staged

    return _make


async def _collections(backend: MongoAtlasBackend) -> set[str]:
    await backend.ensure_ready()
    return set(await backend._get_client()[backend._settings.db_name].list_collection_names())


class TestStaging:
    def test_staging_collection_is_never_the_live_one(self):
        live = make_backend("mongodb://localhost", collection_name="ops-managed")
        staged = live.staging("op-1")
        # An operator override names the live collection; staging must not follow it there.
        assert staged.collection_name != live.collection_name
        assert staged.collection_name != "ops-managed"
        assert isinstance(staged, MongoAtlasBackend)

    async def test_staged_chunks_stay_hidden_until_the_merge(self, staged_pair):
        live, staged = staged_pair()
        await live.add_embedded_documents(_embedded(range(3)))  # last deploy: c0..c2 at v1
        await staged.add_embedded_documents(_embedded(range(2, 6), text="v2"))  # c2 changed, c3..c5 new

        assert await _texts(live) == {f"c{i}": f"v1 {i}" for i in range(3)}  # flows see nothing staged

        assert await live.merge_staging("op-1") == 4
        assert await _texts(live) == {"c0": "v1 0", "c1": "v1 1"} | {f"c{i}": f"v2 {i}" for i in range(2, 6)}
        assert staged.collection_name not in await _collections(live)  # staging dropped
        assert await live.merge_staging("op-1") == 0  # a retry after success changes nothing

    async def test_staging_collection_gets_no_search_index(self, staged_pair):
        _live, staged = staged_pair()
        await staged.add_embedded_documents(_embedded(range(3)))
        assert await _search_indexes(staged) == []  # an index there would only spend the tier's quota

    async def test_sliced_merge_moves_at_most_limit_per_call(self, staged_pair):
        live, staged = staged_pair()
        await live.add_embedded_documents(_embedded(range(2)))
        await staged.add_embedded_documents(_embedded(range(1, 6), text="v2"))

        moved, left = [], []
        while (step := await live.merge_staging("op-1", limit=2)) > 0:
            moved.append(step)
            left.append(await staged.count())

        assert moved == [2, 2, 1]
        assert left == [3, 1, 0]
        assert await _texts(live) == {"c0": "v1 0"} | {f"c{i}": f"v2 {i}" for i in range(1, 6)}
        assert staged.collection_name not in await _collections(live)

    async def test_a_multiple_of_the_slice_leaves_no_staging_collection(self, staged_pair):
        live, staged = staged_pair()
        await staged.add_embedded_documents(_embedded(range(4)))
        assert await live.merge_staging("op-1", limit=2) == 2
        assert await live.merge_staging("op-1", limit=2) == 2
        assert staged.collection_name not in await _collections(live)

    async def test_first_deploy_merge_builds_a_searchable_live_kb(self, staged_pair, embeddings):
        live, staged = staged_pair()
        live.embedding_function = embeddings
        from dataclasses import replace

        docs = [replace(d, embedding=list(map(float, embeddings.embed_query(d.content)))) for d in _embedded(range(3))]
        await staged.add_embedded_documents(docs)

        assert await live.merge_staging("op-1") == 3
        assert [i["name"] for i in await _search_indexes(live)] == [mongodb.INDEX_NAME]
        await _wait_searchable(live, 3)
        hits = await live.similarity_search("v1 1", k=1)
        assert hits[0][0].page_content == "v1 1"

    async def test_cancel_drops_staging_and_leaves_live_alone(self, staged_pair):
        live, staged = staged_pair()
        await live.add_embedded_documents(_embedded(range(2)))
        await staged.add_embedded_documents(_embedded(range(5), text="v2"))
        await staged.delete_collection()  # what a cancelled deploy does
        assert await _texts(live) == {"c0": "v1 0", "c1": "v1 1"}
        assert await live.merge_staging("op-1") == 0

    async def test_staged_dimension_mismatch_leaves_live_unchanged(self, staged_pair):
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError

        live, staged = staged_pair()
        await live.add_embedded_documents(_embedded(range(2)))  # live index is 8 wide
        await staged.add_embedded_documents(_embedded(range(2, 4), width=4))  # someone swapped the model
        with pytest.raises(BackendConfigurationError):
            await live.merge_staging("op-1")
        assert await _texts(live) == {"c0": "v1 0", "c1": "v1 1"}
        assert await staged.count() == 2  # staging kept, so the deploy can be fixed or cancelled

    @pytest.mark.parametrize("limit", [None, 10])
    async def test_mixed_dimensions_in_staging_leave_live_unchanged(self, staged_pair, limit):
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError

        live, staged = staged_pair()
        await live.add_embedded_documents(_embedded(range(2)))  # live index is 8 wide
        await staged.add_embedded_documents(_embedded(range(2, 4), text="v2"))  # the first staged chunk fits
        await staged.add_embedded_documents(_embedded(range(4, 6), text="v2", width=4))
        with pytest.raises(BackendConfigurationError, match="mix 8-dimension and 4-dimension"):
            await live.merge_staging("op-1", limit=limit)
        assert await _texts(live) == {"c0": "v1 0", "c1": "v1 1"}
        assert await staged.count() == 4

    async def test_a_cut_between_merge_and_delete_is_safe_to_rerun(self, staged_pair, monkeypatch):
        from pymongo.asynchronous.collection import AsyncCollection

        live, staged = staged_pair()
        await staged.add_embedded_documents(_embedded(range(3)))
        real_delete = AsyncCollection.delete_many

        async def crash(*_args, **_kwargs):
            msg = "worker killed"
            raise RuntimeError(msg)

        monkeypatch.setattr(AsyncCollection, "delete_many", crash)
        with pytest.raises(RuntimeError, match="worker killed"):
            await live.merge_staging("op-1", limit=2)
        monkeypatch.setattr(AsyncCollection, "delete_many", real_delete)

        # c0, c1 now sit in both; the rerun re-upserts them, so nothing is lost or doubled.
        while await live.merge_staging("op-1", limit=2):
            pass
        assert await _texts(live) == {f"c{i}": f"v1 {i}" for i in range(3)}

    @pytest.mark.parametrize("limit", [0, -1])
    async def test_a_slice_below_one_is_refused(self, limit):
        live = make_backend("mongodb://localhost")
        with pytest.raises(ValueError, match="at least 1"):
            await live.merge_staging("op-1", limit=limit)


class _FakeCollection:
    """Answers just the queries a merge makes, so the width check runs without Atlas."""

    def __init__(self, widths: dict[str, int]):
        self.docs = [{"_id": i, "embedding": [0.1] * width} for i, width in sorted(widths.items())]
        self.merged: list[list[dict]] = []

    async def find_one(self, query, _projection=None, **_options):
        ids = query.get("_id", {}).get("$in")
        size = query.get("embedding", {}).get("$not", {}).get("$size")
        for doc in self.docs:
            if (ids is None or doc["_id"] in ids) and (size is None or len(doc["embedding"]) != size):
                return doc
        return None

    async def aggregate(self, pipeline):
        self.merged.append(pipeline)

        class Cursor:
            async def to_list(self):
                return []

        return Cursor()


@pytest.mark.parametrize(
    ("widths", "match", "refused"),
    [
        ({"c0": 8, "c1": 8}, None, False),
        ({"c0": 8, "c1": 4}, None, True),
        ({"c0": 8, "c1": 0}, None, True),
        ({"c0": 8, "c1": 4}, {"_id": {"$in": ["c0", "c1"]}}, True),
        ({"c0": 8, "c1": 4}, {"_id": {"$in": ["c0"]}}, False),  # c1 is refused when its own slice comes
    ],
)
async def test_a_merge_refuses_chunks_of_mixed_dimensions(widths, match, refused):
    from lfx.base.knowledge_bases.backends.base import BackendConfigurationError

    indexed: list[int] = []

    async def ensure_index(dimension: int) -> None:
        indexed.append(dimension)

    source = _FakeCollection(widths)
    merger = mongodb.MongoAtlasMerger("db", "live", ensure_index)
    if refused:
        with pytest.raises(BackendConfigurationError, match="mix 8-dimension"):
            await merger.merge_from(source, match)
        assert (source.merged, indexed) == ([], [])  # nothing went live, and no index was built for it
    else:
        assert await merger.merge_from(source, match) is True
        assert (len(source.merged), indexed) == (1, [8])


async def test_merge_gets_its_own_longer_time_limit():
    # A big $merge answers only when done; under the 2-minute reply limit it would be cut off.
    seen: list[float | None] = []

    class Cursor:
        async def to_list(self):
            from pymongo import _csot  # where pymongo.timeout() keeps the current limit

            seen.append(_csot.get_timeout())
            return []

    class Source:
        async def aggregate(self, _pipeline):
            return Cursor()

    await mongodb.MongoAtlasMerger.run(Source(), [{"$merge": {}}])
    assert seen == [mongodb.MERGE_TIMEOUT_S]
    assert mongodb.MERGE_TIMEOUT_S * 1000 > mongodb.SOCKET_TIMEOUT_MS


# ---- PR 10: copy between KBs, on the same or another cluster ----------------

# A second Atlas Local container stands in for "another cluster":
#   docker run -d -p 27018:27017 -e MONGODB_INITDB_ROOT_USERNAME=lf \
#     -e MONGODB_INITDB_ROOT_PASSWORD=<pick one> mongodb/mongodb-atlas-local
#   export LANGFLOW_TEST_MONGODB_ATLAS_URI_2='mongodb://lf:<pass>@localhost:27018/?directConnection=true'
ATLAS_URI_2 = os.getenv("LANGFLOW_TEST_MONGODB_ATLAS_URI_2", "")


@pytest.fixture
async def other_cluster():
    """Build backends on the second Atlas Local container, in a database dropped afterwards."""
    if not (ATLAS_URI and ATLAS_URI_2):
        pytest.skip("set LANGFLOW_TEST_MONGODB_ATLAS_URI and LANGFLOW_TEST_MONGODB_ATLAS_URI_2")
    db_name = f"lf_test_{uuid4().hex[:12]}"
    made: list[MongoAtlasBackend] = []

    def _make(**kwargs) -> MongoAtlasBackend:
        backend = make_backend(ATLAS_URI_2, db_name=db_name, **kwargs)
        made.append(backend)
        return backend

    yield _make
    cleanup = make_backend(ATLAS_URI_2, db_name=db_name)
    await cleanup.ensure_ready()
    await cleanup._get_client().drop_database(db_name)
    for backend in [*made, cleanup]:
        await backend.teardown()


async def _seed(backend: MongoAtlasBackend, n: int, *, width: int = 4, text: str = "chunk") -> None:
    """Put ``n`` chunks straight into a KB's collection, with no embedding model."""
    await backend.ensure_ready()
    rows = [
        {
            "_id": f"c{i:05d}",
            "text": f"{text} {i}",
            "embedding": [0.1, 0.2, 0.3, float(i)][:width] + [0.0] * (width - 4),
            "metadata": {"job_id": f"j{i % 3}"},
        }
        for i in range(n)
    ]
    for start in range(0, n, 5000):
        await backend._collection().insert_many(rows[start : start + 5000])


def _spy_writes(monkeypatch, backend: MongoAtlasBackend, *, fail_on: int | None = None) -> list[int]:
    """Record the size of every batch ``copy_from`` writes; optionally fail the ``fail_on``-th one."""
    sizes: list[int] = []
    real = backend.add_embedded_documents

    async def spy(docs):
        if fail_on is not None and len(sizes) + 1 == fail_on:
            msg = "network dropped mid-copy"
            raise ConnectionError(msg)
        sizes.append(len(docs))
        await real(docs)

    monkeypatch.setattr(backend, "add_embedded_documents", spy)
    return sizes


class TestCopy:
    async def test_copy_between_two_clusters_matches_counts_and_streams(
        self, atlas_backend, other_cluster, monkeypatch
    ):
        import tracemalloc

        source, target = other_cluster(kb_name="src"), atlas_backend(kb_name="dst")
        await _seed(source, 10_000)
        sizes = _spy_writes(monkeypatch, target)

        tracemalloc.start()
        try:
            copied = await target.copy_from(source, batch_size=1000)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert copied == await target.count() == await source.count() == 10_000
        assert sizes == [1000] * 10  # the app path: one batch in memory at a time
        # Measured on Atlas Local: about 11 MB when all 10,000 chunks sit in one batch, about 2 MB at 1,000.
        assert peak < 5 * 1024 * 1024, f"peak {peak / 1e6:.1f} MB"
        assert [i["name"] for i in await _search_indexes(target)] == [mongodb.INDEX_NAME]  # searchable target

    async def test_a_copy_that_fails_halfway_reruns_without_duplicates(self, atlas_backend, other_cluster, monkeypatch):
        source, target = other_cluster(kb_name="src"), atlas_backend(kb_name="dst")
        await _seed(source, 2500)
        _spy_writes(monkeypatch, target, fail_on=3)
        with pytest.raises(ConnectionError):
            await target.copy_from(source, batch_size=500)
        assert await target.count() == 1000  # two batches landed before the cut
        monkeypatch.undo()

        assert await target.copy_from(source, batch_size=500) == 2500
        assert await target.count() == 2500  # keyed by chunk id: the rerun overwrote, never doubled

    async def test_a_failed_copy_closes_the_source_cursor(
        self, atlas_backend, other_cluster, monkeypatch, closed_cursors
    ):
        source, target = other_cluster(kb_name="src"), atlas_backend(kb_name="dst")
        await _seed(source, 300)
        _spy_writes(monkeypatch, target, fail_on=1)
        with pytest.raises(ConnectionError):
            await target.copy_from(source, batch_size=100)
        assert closed_cursors, "the source's read cursor was left open on the server"
        assert not closed_cursors[-1].alive

    async def test_same_cluster_uses_merge_inside_atlas(self, atlas_backend, monkeypatch):
        source, target = atlas_backend(kb_name="src"), atlas_backend(kb_name="dst")
        await _seed(source, 1200)
        sizes = _spy_writes(monkeypatch, target)

        assert await target.copy_from(source) == 1200
        assert sizes == []  # nothing went through Langflow
        assert await target.count() == 1200
        assert [i["name"] for i in await _search_indexes(target)] == [mongodb.INDEX_NAME]

    async def test_same_cluster_other_database_uses_merge(self, atlas_backend, monkeypatch):
        source = atlas_backend(kb_name="kb")
        target = make_backend(ATLAS_URI, db_name=f"lf_test_{uuid4().hex[:12]}", kb_name="kb", user_id=source.user_id)
        try:
            await _seed(source, 50)
            sizes = _spy_writes(monkeypatch, target)
            assert await target.copy_from(source) == 50
            assert sizes == []
            assert await target.count() == 50
        finally:
            await target._get_client().drop_database(target._settings.db_name)
            await target.teardown()

    async def test_same_host_but_another_connection_string_takes_the_app_path(self, atlas_backend, monkeypatch):
        # Other credentials may not read the source database, so only an identical URI may $merge.
        source = atlas_backend(kb_name="src")
        target = atlas_backend(ATLAS_URI + "&appName=other", kb_name="dst")
        await _seed(source, 30)
        sizes = _spy_writes(monkeypatch, target)
        assert await target.copy_from(source, batch_size=10) == 30
        assert sizes == [10, 10, 10]

    async def test_copy_onto_itself_changes_nothing(self, atlas_backend):
        backend = atlas_backend()
        await _seed(backend, 20)
        twin = atlas_backend(user_id=backend.user_id)  # another object naming the same collection
        assert await twin.copy_from(backend) == 20
        assert await backend.count() == 20

    async def test_merge_with_another_vector_width_leaves_target_unchanged(self, atlas_backend):
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError

        source, target = atlas_backend(kb_name="src"), atlas_backend(kb_name="dst")
        await _seed(target, 5, width=8)
        await target.ensure_index(8)
        await _seed(source, 5, width=4, text="other")
        with pytest.raises(BackendConfigurationError):
            await target.copy_from(source)
        assert await target.count() == 5
        assert {d.content async for b in target.iter_documents() for d in b} == {f"chunk {i}" for i in range(5)}

    async def test_copy_from_an_empty_kb_copies_nothing(self, atlas_backend, other_cluster):
        source, target = other_cluster(kb_name="src"), atlas_backend(kb_name="dst")
        assert await target.copy_from(source) == 0
        assert await target.read_only_count() is None  # no empty collection created on the target


class TestDataOnAnotherCluster:
    """Langflow's record says the KB has chunks, but the connected database has none of them.

    That is what changing MONGODB_ATLAS_URI or MONGODB_ATLAS_DB_NAME after creating KBs looks
    like. Each test plays it by giving an empty KB a chunk count on record.
    """

    async def test_search_says_the_data_is_elsewhere(self, atlas_backend, embeddings):
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError

        backend = atlas_backend()
        backend.embedding_function = embeddings
        backend.recorded_chunks = 12
        with pytest.raises(BackendConfigurationError, match="MONGODB_ATLAS_URI and MONGODB_ATLAS_DB_NAME"):
            await backend.similarity_search("anything", k=3)

    async def test_listing_chunks_says_the_data_is_elsewhere(self, atlas_backend):
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError

        backend = atlas_backend()
        backend.recorded_chunks = 12
        with pytest.raises(BackendConfigurationError, match="none of them"):
            async for _ in backend.iter_documents():
                pass

    async def test_upload_does_not_start_a_second_copy(self, atlas_backend, embeddings):
        from lfx.base.knowledge_bases.backends.base import BackendConfigurationError

        backend = atlas_backend()
        backend.embedding_function = embeddings
        backend.recorded_chunks = 12
        with pytest.raises(BackendConfigurationError, match="none of them"):
            await backend.add_documents(_docs("alpha"))
        assert await backend._indexes().vector_field() is None  # no new index used up on the wrong cluster

    async def test_a_moved_cluster_with_its_data_still_works(self, searchable):
        searchable.recorded_chunks = 6  # the chunks are here, wherever "here" is now
        assert len(await searchable.similarity_search("apples", k=2)) == 2

    async def test_a_kb_emptied_by_a_delete_still_works(self, searchable):
        # An end user's erase can delete the last chunks before the record's count catches up.
        searchable.recorded_chunks = 6
        for session in ("s1", "s2", "s3"):
            await searchable.delete_by({"session_id": session})
        assert await searchable.count() == 0
        assert [batch async for batch in searchable.iter_documents()] == []
        assert await searchable.similarity_search("apples", k=2) == []

    async def test_a_new_kb_with_nothing_on_record_is_just_empty(self, atlas_backend, embeddings):
        backend = atlas_backend()
        backend.embedding_function = embeddings
        backend.recorded_chunks = 0
        assert await backend.similarity_search("anything", k=3) == []
        assert await backend.add_documents(_docs("alpha")) == 1

    async def test_a_deploy_staging_copy_is_not_checked(self, staged_pair):
        _live, staged = staged_pair()
        staged.recorded_chunks = 12  # the live record's count; staging starts empty by design
        async for _ in staged.iter_documents():
            pass


def test_the_runtime_passes_the_recorded_count():
    """backend_for_record builds every backend through _raw_backend, which copies the row's count."""
    from types import SimpleNamespace

    from langflow.services.knowledge_base_storage import runtime

    record = SimpleNamespace(
        backend_type="mongodb", name="kb", backend_config={}, user_id=uuid4(), chunks=7, id=uuid4(), status="ready"
    )
    assert runtime._raw_backend(record).recorded_chunks == 7


def test_old_class_name_still_imports():
    # Langflow 1.10 to 1.14 exported the stub as MongoDBBackend; old imports must keep working.
    from lfx.base.knowledge_bases.backends import MongoAtlasBackend as New
    from lfx.base.knowledge_bases.backends import MongoDBBackend as Old

    assert Old is New
