"""MongoDB Atlas Vector Search backend for Knowledge Bases.

Like OpenSearch, ``backend_config`` holds variable *names*, never secrets. Each
name is looked up as a Langflow variable first, then as a server env var:

* ``uri_variable``: the connection string. Default ``MONGODB_ATLAS_URI``.
  (Not ``MONGODB_URI``: that name is reserved and blocked from tenant lookups.)
* ``db_name_variable``: the database name. Default ``MONGODB_ATLAS_DB_NAME``,
  and ``langflow`` when that is unset too.

Each knowledge base gets its own collection and vector search index.
"""

from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl

from lfx.base.knowledge_bases.backends.base import BackendType, BaseVectorStoreBackend, TestConnectionResult
from lfx.base.knowledge_bases.backends.destination_policy import enforce_kb_destination
from lfx.log.logger import logger
from lfx.utils.ssrf_protection import SSRFProtectionError, validate_connector_hostname_for_ssrf

if TYPE_CHECKING:
    from langchain_core.vectorstores import VectorStore

DEFAULT_URI_VARIABLE = "MONGODB_ATLAS_URI"
DEFAULT_DB_NAME_VARIABLE = "MONGODB_ATLAS_DB_NAME"
DEFAULT_DB_NAME = "langflow"
# Give up after 5 s, so a paused cluster or a blocked IP fails fast instead of hanging.
SERVER_SELECTION_TIMEOUT_MS = 5_000
# Once connected, wait at most this long for any one reply, so a stalled connection can't hang
# a search or an upload. Long server-side work (``$merge``) sets its own, longer limit.
SOCKET_TIMEOUT_MS = 120_000
# URI options only the operator may set: TLS files make pymongo read files on the server, and
# MONGODB-AWS / MONGODB-OIDC sign in with the server's own cloud identity instead of a password.
_SERVER_ONLY_OPTIONS = frozenset(
    {"tlscafile", "tlscertificatekeyfile", "tlscrlfile", "authmechanism=mongodb-aws", "authmechanism=mongodb-oidc"}
)
# Atlas answers a wrong user or password with one of these codes.
_AUTH_FAILED_CODES = frozenset({18, 8000})


def read_mongodb_uri_from_env() -> str | None:
    """The deployment-level connection string, or None when MongoDB Atlas isn't set up.

    ``MONGODB_ATLAS_URI`` is on the reserved env list (``env_var_security``), so a flow field
    can't read it through the env fallback. Only server code, like this, reads it.
    """
    return os.getenv(DEFAULT_URI_VARIABLE, "").strip() or None


def mongodb_hosts(uri: str) -> list[str]:
    """Every ``host:port`` the URI names, lowercased, without the user or password.

    A URI can list several hosts (``mongodb://a:27017,b:27017/``); urlsplit sees only the first.
    """
    hosts = uri.partition("://")[2].split("/", 1)[0].split("?", 1)[0].rpartition("@")[2]
    return [h.strip().lower() for h in hosts.split(",") if h.strip()]


def validate_mongodb_uri(uri: str, uri_variable: str, uri_source: str) -> None:
    """Refuse a connection string that is malformed or points somewhere it must not.

    Blocking (an SRV URI does a DNS lookup), so run it off the event loop. Errors
    never repeat the URI, because it holds the password.
    """
    from pymongo.errors import ConfigurationError
    from pymongo.uri_parser import parse_uri

    invalid = f"MongoDB connection string from variable {uri_variable!r} is invalid."
    if not uri.startswith(("mongodb://", "mongodb+srv://")):
        msg = f"{invalid} It must start with mongodb+srv:// or mongodb://."
        raise ValueError(msg)
    # Each option as "key" and as "key=value", so one set lookup covers both kinds of server-only option.
    pairs = parse_qsl(uri.partition("?")[2].replace(";", "&"))
    options = {o.casefold() for k, v in pairs for o in (k, f"{k}={v}")}
    if uri_source != "environment" and options & _SERVER_ONLY_OPTIONS:
        msg = f"{invalid} It sets a TLS file or MONGODB-AWS/OIDC sign-in, which only a server env var may do."
        raise SSRFProtectionError(msg)
    # Gate 1: every host a tenant wrote must be on LANGFLOW_KB_ALLOWED_HOSTS (see destination_policy),
    # not just the first: "allowed.com,evil.test" must not get evil.test through.
    for host in mongodb_hosts(uri):
        destination = f"mongodb://{host}"
        enforce_kb_destination(destination, source=uri_source, description=f"Langflow variable {uri_variable!r}")
    try:
        nodes = parse_uri(uri)["nodelist"]  # resolves SRV records into the real hosts
    except (ConfigurationError, ValueError) as exc:  # bad URI, bad port, or a failed SRV lookup
        raise ValueError(invalid) from exc
    # Gate 2: no node may be a private, loopback or cloud-metadata address (SSRF).
    for host, _port in nodes:
        validate_connector_hostname_for_ssrf(host)


class MongoDBBackend(BaseVectorStoreBackend):
    """MongoDB Atlas Vector Search as a Langflow KB backend."""

    backend_type = BackendType.MONGODB

    async def _lookup(self, field: str, default_name: str) -> tuple[str | None, str]:
        """Read one setting: the user's Langflow variable first, then the server env.

        The env is read only for the default name. ``backend_config`` is written by the user,
        so honouring any env name there would let them read server secrets (a name like
        ``OPENAI_API_KEY`` given as the database name). The default name is the operator's.
        """
        name = self.backend_config.get(field) or default_name
        value, source = await self.resolve_secret_with_source(name)
        if source != "variable":
            # Not the user's own variable: only the default name may come from the env. Read it
            # directly, because MONGODB_ATLAS_URI is reserved and the shared env fallback refuses it.
            value, source = (os.getenv(name), "environment") if name == default_name else (None, "missing")
        return (value or "").strip() or None, source

    async def _resolve_secrets(self) -> None:
        """Resolve and check the connection string and database name. Runs once, in ``ensure_ready``."""
        uri_variable = self.backend_config.get("uri_variable") or DEFAULT_URI_VARIABLE
        uri, source = await self._lookup("uri_variable", DEFAULT_URI_VARIABLE)
        if not uri:
            msg = f"MongoDB Atlas needs the {uri_variable!r} Langflow variable set to a connection string."
            raise ValueError(msg)
        await asyncio.to_thread(validate_mongodb_uri, uri, uri_variable, source)
        self._uri = uri
        self._db_name = (await self._lookup("db_name_variable", DEFAULT_DB_NAME_VARIABLE))[0] or DEFAULT_DB_NAME
        self._client: Any = None

    @property
    def store_location(self) -> tuple[Any, ...]:
        """Every host with its port, and the database. Never includes credentials."""
        return (tuple(sorted(mongodb_hosts(self._uri))), self._db_name)

    def _get_client(self) -> Any:
        """Build the async client on first use. Connecting happens lazily, on the first command."""
        if self._client is None:
            from pymongo import AsyncMongoClient

            timeouts: dict[str, Any]  # typed loosely: pymongo's stubs reject an int-valued ** dict
            timeouts = {"serverSelectionTimeoutMS": SERVER_SELECTION_TIMEOUT_MS, "socketTimeoutMS": SOCKET_TIMEOUT_MS}
            self._client = AsyncMongoClient(self._uri, appname="langflow-kb", **timeouts)
        return self._client

    def _build_vector_store(self) -> VectorStore:
        msg = "MongoDB Atlas reads and writes are not available in this build yet."
        raise NotImplementedError(msg)

    async def test_connection(self) -> TestConnectionResult:
        """Ping the cluster and list the database's collections, with a plain-words error on failure."""
        try:
            await self.ensure_ready()
            await self._get_client()[self._db_name].list_collection_names()
        except Exception as exc:  # noqa: BLE001 — every failure becomes a result, never a 500
            # The raw error goes to the server log only. pymongo never puts the password in it.
            logger.warning("MongoDB Atlas test connection failed: %s: %s", type(exc).__name__, exc)
            return TestConnectionResult(
                ok=False, message=explain_connection_error(exc), details={"type": type(exc).__name__}
            )
        # The database name is not echoed: it may come from a variable the user can't otherwise read.
        return TestConnectionResult(ok=True, message="Connected to MongoDB Atlas")

    async def teardown(self) -> None:
        """Close the client's connection pool."""
        client, self._client = getattr(self, "_client", None), None
        if client is not None:
            await client.close()
        self._vector_store = None


def explain_connection_error(exc: Exception) -> str:
    """Turn a connection failure into a message that is safe to show and says what to fix."""
    if isinstance(exc, ValueError):  # our own config and SSRF messages, already safe
        return str(exc)
    if isinstance(exc, ImportError):  # checked before the import below, which would fail the same way
        return "MongoDB Atlas needs the pymongo package. Install Langflow's 'mongodb' extra."
    from pymongo.errors import OperationFailure, ServerSelectionTimeoutError

    if isinstance(exc, OperationFailure) and exc.code in _AUTH_FAILED_CODES:
        return "MongoDB Atlas authentication failed. Check the user name and password in the connection string."
    if isinstance(exc, ServerSelectionTimeoutError):
        return (
            "Could not reach the MongoDB Atlas cluster. Check that it isn't paused and that this "
            "server's IP address is on the Atlas Network Access list."
        )
    return "MongoDB Atlas connection failed. See the server log for details."
