"""MongoDB Atlas Vector Search backend for Knowledge Bases.

Overview:
    Stores each knowledge base (KB) in its own MongoDB Atlas collection, with its own
    vector search index. Langflow talks only to ``MongoAtlasBackend``; that class hands each
    job to a small helper class below.

Configuration:
    Like OpenSearch, a KB's ``backend_config`` holds variable *names*, never secrets.
    Each name is looked up as the user's Langflow variable first, then as a server env var:

    * ``uri_variable``: the connection string. Default ``MONGODB_ATLAS_URI``.
      (Not ``MONGODB_URI``: that name is reserved and blocked from user lookups.)
    * ``db_name_variable``: the database name. Default ``MONGODB_ATLAS_DB_NAME``,
      and ``langflow`` when that is unset too.
    * ``similarity``: ``cosine`` (default), ``euclidean`` or ``dotProduct``.
    * ``collection_name``: superuser-only override, like OpenSearch's ``index_name``.

Storage:
    Each KB gets its own collection (owner-scoped ``lf_<hash>``, so two users' same-named
    KBs never share one) and its own vector search index. Each chunk is stored as
    ``{_id, text, embedding, metadata}``.

Layout (one class per job)::

    MongoAtlasBackend                  the facade Langflow calls; it only delegates
     ├── MongoAtlasSettingsReader      reads the URI and database name -> MongoAtlasSettings
     │    └── MongoAtlasUriPolicy      refuses unsafe connection strings
     ├── MongoAtlasConnection          owns the pymongo client
     ├── MongoAtlasIndexManager        creates and inspects the KB's vector search index
     └── MongoAtlasErrors              turns a failure into a message for the user

Every class name starts with "MongoAtlas", so it can't be mixed up with any future MongoDB
code that is not about knowledge bases. Langflow finds this backend by its type string ``"mongodb"``
(``BackendType.MONGODB``), never by class name, so saved knowledge bases are unaffected.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl

from lfx.base.knowledge_bases.backends.base import (
    METADATA_KEY_JOB_ID,
    BackendConfigurationError,
    BackendType,
    BaseVectorStoreBackend,
    TestConnectionResult,
)
from lfx.base.knowledge_bases.backends.destination_policy import enforce_kb_destination
from lfx.base.knowledge_bases.backends.naming import resolve_storage_name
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
# Both are only defaults: the same option in the connection string wins (see MongoAtlasConnection).

INDEX_NAME = "lf_vector_index"
EMBEDDING_FIELD = "embedding"
# Metadata keys a search or delete can filter on. Atlas only filters on fields the
# index declares, so the memory base keys must be here from the start.
FILTER_FIELDS = (METADATA_KEY_JOB_ID, "session_id", "end_user_id", "flow_id")
# Atlas builds an index in the background. Wait this long on the first upload before writing anyway.
INDEX_READY_TIMEOUT_S = 60
# How long to wait for Atlas to forget the index of a deleted KB that had the same name.
LEFTOVER_INDEX_TIMEOUT_S = 60
# A host as a user may write it. Anything else, such as "#", can mean one host to the allow list and
# another to pymongo.
PLAIN_HOST = re.compile(r"[a-z0-9._:\[\]-]+")
# The server's code for "collection already exists", when two creates race past pymongo's own check.
NAMESPACE_EXISTS_CODE = 48


# --------------------------------------------------------------------------------------------
# Public helpers. Other modules (the startup preflight, relocate-kb) import these by name.
# --------------------------------------------------------------------------------------------


def read_mongodb_uri_from_env() -> str | None:
    """Read the operator's connection string from the server environment.

    ``MONGODB_ATLAS_URI`` is on the reserved env list (``env_var_security``), so a flow field
    can't read it through the shared env fallback. Only server code, like this, reads it.

    Returns:
        The connection string with surrounding spaces removed, or None when MongoDB Atlas
        isn't set up on this server.
    """
    return os.getenv(DEFAULT_URI_VARIABLE, "").strip() or None


def mongodb_hosts(uri: str) -> list[str]:
    """List every host a connection string names.

    A URI can list several hosts (``mongodb://a:27017,b:27017/``), and ``urlsplit`` would see
    only the first, so the host part is cut out by hand.

    Args:
        uri: A ``mongodb://`` or ``mongodb+srv://`` connection string.

    Returns:
        Each ``host`` or ``host:port``, lowercased, without the user name or password.
    """
    hosts = uri.partition("://")[2].split("/", 1)[0].split("?", 1)[0].rpartition("@")[2]
    return [h.strip().lower() for h in hosts.split(",") if h.strip()]


def validate_mongodb_uri(uri: str, uri_variable: str, uri_source: str) -> None:
    """Refuse a connection string that is malformed or points somewhere it must not.

    A thin wrapper around ``MongoAtlasUriPolicy``, kept because other modules import it by name.
    It blocks (an SRV URI does a DNS lookup), so call it with ``asyncio.to_thread``.

    Args:
        uri: The connection string to check.
        uri_variable: Name of the variable it came from. Used in error messages instead of
            the URI itself, because the URI holds the password.
        uri_source: Who wrote it: ``"environment"`` for the operator, anything else for a user.

    Raises:
        ValueError: The string is not a valid MongoDB connection string.
        SSRFProtectionError: It points at a host the user may not reach.
    """
    MongoAtlasUriPolicy(uri_variable, uri_source).check(uri)


# --------------------------------------------------------------------------------------------
# Settings: what to connect to, and the safety checks on it.
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MongoAtlasSettings:
    """Where one knowledge base's data lives.

    Built once per backend by ``MongoAtlasSettingsReader``, during ``ensure_ready``. Frozen, so
    nothing can change it afterwards.

    Attributes:
        uri: The connection string. It holds the password: never log it or show it.
        db_name: The database that holds the knowledge base collections.
    """

    uri: str
    db_name: str


class MongoAtlasUriPolicy:
    """Safety checks that every connection string must pass before Langflow connects.

    A user can type any URI into a Langflow variable, so the checks stop them from pointing
    the server at internal machines (SSRF) or making it use its own files or cloud identity.
    The operator's URI (from the server env) is trusted a little more: it may use the
    server-only options.

    Error messages name the variable, never the URI, because the URI holds the password.
    """

    # URI options only the operator may set: TLS files make pymongo read files on the server, and
    # MONGODB-AWS / MONGODB-OIDC sign in with the server's own cloud identity instead of a password.
    SERVER_ONLY_OPTIONS = frozenset(
        {"tlscafile", "tlscertificatekeyfile", "tlscrlfile", "authmechanism=mongodb-aws", "authmechanism=mongodb-oidc"}
    )

    def __init__(self, uri_variable: str, source: str) -> None:
        """Create a policy for one connection string.

        Args:
            uri_variable: Name of the variable the URI came from, for error messages.
            source: Who wrote the URI: ``"environment"`` for the operator, else a user.
        """
        self.uri_variable = uri_variable
        self.source = source
        self.invalid = f"MongoDB connection string from variable {uri_variable!r} is invalid."

    def check(self, uri: str) -> None:
        """Run every check, cheapest first, and stop at the first failure.

        Args:
            uri: The connection string to check.

        Raises:
            ValueError: The string is not a valid MongoDB connection string.
            SSRFProtectionError: It uses a server-only option, or points at a host the user
                may not reach.
        """
        self._check_scheme(uri)
        self._check_server_only_options(uri)
        try:
            self._check_allow_list(uri)
            self._check_resolved_hosts(uri)
        except SSRFProtectionError as exc:
            # Both name the host or its address. A user may use a variable without being able to read it.
            logger.warning("MongoDB connection string from variable %s refused: %s", self.uri_variable, exc)
            msg = (
                f"The MongoDB connection string from variable {self.uri_variable!r} points to a host that Langflow "
                "can't resolve or isn't allowed to reach. Ask your administrator to check the server log, "
                "LANGFLOW_KB_ALLOWED_HOSTS and LANGFLOW_SSRF_ALLOWED_HOSTS."
            )
            raise SSRFProtectionError(msg) from None

    def _check_scheme(self, uri: str) -> None:
        """Require ``mongodb://`` or ``mongodb+srv://``.

        Raises:
            ValueError: Any other scheme, or none.
        """
        if not uri.startswith(("mongodb://", "mongodb+srv://")):
            msg = f"{self.invalid} It must start with mongodb+srv:// or mongodb://."
            raise ValueError(msg)

    def _check_server_only_options(self, uri: str) -> None:
        """Refuse TLS file and cloud sign-in options in a URI that a user wrote.

        Raises:
            SSRFProtectionError: A user's URI sets one of ``SERVER_ONLY_OPTIONS``.
        """
        # Keep each option as "key" and as "key=value", so one set lookup covers both kinds.
        pairs = parse_qsl(uri.partition("?")[2].replace(";", "&"))
        options = {o.casefold() for k, v in pairs for o in (k, f"{k}={v}")}
        if self.source != "environment" and options & self.SERVER_ONLY_OPTIONS:
            msg = f"{self.invalid} It sets a TLS file or MONGODB-AWS/OIDC sign-in, which only a server env var may do."
            raise SSRFProtectionError(msg)

    def _check_allow_list(self, uri: str) -> None:
        """Gate 1: every host a user wrote must be on ``LANGFLOW_KB_ALLOWED_HOSTS``.

        Every host is checked, not just the first, so ``allowed.com,evil.test`` can't slip
        ``evil.test`` through. See ``destination_policy`` for the rules.

        Raises:
            ValueError: A user's URI names no host, or one that isn't written plainly.
            SSRFProtectionError: A host is not allowed.
        """
        hosts = mongodb_hosts(uri)
        if self.source != "environment" and not (hosts and all(map(PLAIN_HOST.fullmatch, hosts))):
            raise ValueError(self.invalid)
        for host in hosts:
            where = f"Langflow variable {self.uri_variable!r}"
            enforce_kb_destination(f"mongodb://{host}", source=self.source, description=where)

    def _check_resolved_hosts(self, uri: str) -> None:
        """Gate 2: no host may be a private, loopback or cloud-metadata address.

        An SRV URI names a DNS record, not a host, so pymongo resolves it into the real hosts
        first. This does a DNS lookup, so it blocks.

        Raises:
            ValueError: The URI can't be parsed, or the SRV lookup fails.
            SSRFProtectionError: A resolved host is an internal address.
        """
        from pymongo.errors import ConfigurationError
        from pymongo.uri_parser import parse_uri

        try:
            nodes = parse_uri(uri)["nodelist"]
        except (ConfigurationError, ValueError) as exc:  # bad URI, bad port, or a failed SRV lookup
            raise ValueError(self.invalid) from exc
        for host, _port in nodes:
            validate_connector_hostname_for_ssrf(host)


class MongoAtlasSettingsReader:
    """Builds ``MongoAtlasSettings`` for one backend.

    Reads the variable names from the KB's ``backend_config``, looks each one up (the user's
    Langflow variable first, then the server env) and checks the connection string with
    ``MongoAtlasUriPolicy``.
    """

    def __init__(self, backend: BaseVectorStoreBackend) -> None:
        """Create a reader for one backend.

        Args:
            backend: The backend whose ``backend_config`` and variable lookup to use.
        """
        self._config = backend.backend_config  # variable *names*, written by the user
        self._resolve_secret = backend.resolve_secret_with_source  # finds the user's Langflow variables

    async def read(self) -> MongoAtlasSettings:
        """Look up the connection string and database name, and check the string.

        Returns:
            The settings to connect with. The database name falls back to ``langflow``.

        Raises:
            ValueError: No connection string is set, or it is invalid.
            SSRFProtectionError: The connection string points somewhere it must not.
        """
        uri_variable = self._config.get("uri_variable") or DEFAULT_URI_VARIABLE
        uri, source = await self.lookup("uri_variable", DEFAULT_URI_VARIABLE)
        if not uri:
            msg = f"MongoDB Atlas needs the {uri_variable!r} Langflow variable set to a connection string."
            raise ValueError(msg)
        await asyncio.to_thread(validate_mongodb_uri, uri, uri_variable, source)  # blocks on DNS
        db_name, _ = await self.lookup("db_name_variable", DEFAULT_DB_NAME_VARIABLE)
        return MongoAtlasSettings(uri=uri, db_name=db_name or DEFAULT_DB_NAME)

    async def lookup(self, field: str, default_name: str) -> tuple[str | None, str]:
        """Read one setting: the user's Langflow variable first, then the server env.

        The env is read only for the default name. ``backend_config`` is written by the user,
        so honouring any env name there would let them read server secrets (for example,
        ``OPENAI_API_KEY`` given as the database name). The default name is the operator's.

        Args:
            field: The ``backend_config`` key that holds the variable name, such as
                ``"uri_variable"``.
            default_name: The variable name to use when ``field`` is not set.

        Returns:
            A ``(value, source)`` pair. ``value`` has spaces stripped, or is None when unset.
            ``source`` is ``"variable"``, ``"environment"`` or ``"missing"``.
        """
        name = self._config.get(field) or default_name
        value, source = await self._resolve_secret(name)
        if source != "variable":
            # Read the env directly: MONGODB_ATLAS_URI is reserved, so the shared fallback refuses it.
            value, source = (os.getenv(name), "environment") if name == default_name else (None, "missing")
        return (value or "").strip() or None, source


# --------------------------------------------------------------------------------------------
# Connection and errors.
# --------------------------------------------------------------------------------------------


class MongoAtlasConnection:
    """Owns the pymongo client for one backend.

    The client is built on first use, and pymongo connects on the first command, so creating
    this object never touches the network.
    """

    def __init__(self, settings: MongoAtlasSettings) -> None:
        """Create a connection holder. Nothing connects yet.

        Args:
            settings: Where to connect.
        """
        self._settings = settings
        self._client: Any = None

    def client(self) -> Any:
        """Return the client, building it on the first call.

        Returns:
            A ``pymongo.AsyncMongoClient`` with Langflow's timeouts and app name.

        Raises:
            ImportError: pymongo is not installed.
        """
        if self._client is None:
            from pymongo import AsyncMongoClient

            timeouts = self.default_timeouts(self._settings.uri)
            self._client = AsyncMongoClient(self._settings.uri, appname="langflow-kb", **timeouts)
        return self._client

    @staticmethod
    def default_timeouts(uri: str) -> dict[str, Any]:
        """Return Langflow's timeouts that the connection string doesn't set itself.

        pymongo lets a keyword argument beat the same option in the URI. Passing only the
        missing ones lets an operator tune a timeout the standard MongoDB way, for example
        ``...?socketTimeoutMS=300000``.

        Args:
            uri: The connection string.

        Returns:
            Keyword arguments for ``AsyncMongoClient``. Typed loosely, because pymongo's stubs
            reject an int-valued ``**`` dict.
        """
        in_uri = {key.lower() for key, _ in parse_qsl(uri.partition("?")[2].replace(";", "&"))}  # names ignore case
        defaults = {"serverSelectionTimeoutMS": SERVER_SELECTION_TIMEOUT_MS, "socketTimeoutMS": SOCKET_TIMEOUT_MS}
        return {key: value for key, value in defaults.items() if key.lower() not in in_uri}

    async def close(self) -> None:
        """Close the client's connection pool. Safe to call more than once."""
        client, self._client = self._client, None
        if client is not None:
            await client.close()


class MongoAtlasIndexManager:
    """Creates and inspects the one vector search index of a knowledge base's collection.

    Atlas keeps search indexes apart from regular ones: they are listed with
    ``list_search_indexes`` and built in the background, so a new index is not searchable
    at once. A new instance is cheap, so the backend makes one per call.

    The index has one ``vector`` field (``EMBEDDING_FIELD``) and one ``filter`` field per key
    in ``FILTER_FIELDS``, so searches can filter by job, session, end user or flow.
    """

    # Langflow's metric name for each Atlas similarity.
    METRICS = {"cosine": "cosine", "euclidean": "l2", "dotProduct": "inner_product"}

    def __init__(self, database: Any, collection: Any, collection_name: str, kb_name: str) -> None:
        """Create a manager for one collection.

        Args:
            database: The ``pymongo`` async database that holds the collection.
            collection: The KB's ``pymongo`` async collection. It may not exist yet.
            collection_name: The collection's name, used to create it.
            kb_name: The knowledge base's name, for log lines.
        """
        self._database = database
        self._collection = collection
        self._collection_name = collection_name
        self._kb_name = kb_name

    async def search_indexes(self) -> list[dict[str, Any]]:
        """List this KB's search index.

        Returns:
            Atlas's description of the index, as a list of zero or one entries.
        """
        return [index async for index in await self._collection.list_search_indexes(INDEX_NAME)]

    async def vector_field(self) -> dict[str, Any] | None:
        """Read the vector field of the index.

        Returns:
            The field's definition, such as ``{"type": "vector", "numDimensions": 384,
            "similarity": "cosine", ...}``, or None when the index doesn't exist yet.
        """
        for index in await self.search_indexes():
            definition = index.get("latestDefinition") or {}
            return next((f for f in definition.get("fields", []) if f.get("type") == "vector"), None)
        return None

    async def create(self, dimension: int, similarity: str) -> dict[str, Any] | None:
        """Create the collection, its regular indexes and its vector search index.

        Two first uploads at once both see no index and both try to create it. The loser's
        create fails; if the winner's index is there, the loser carries on with it.

        Args:
            dimension: Length of the embedding vectors.
            similarity: ``cosine``, ``euclidean`` or ``dotProduct``.

        Returns:
            None when this call created the index, or the vector field of the index another
            upload created first.

        Raises:
            BackendConfigurationError: Atlas refused, and no other upload made the index.
        """
        from pymongo.errors import OperationFailure
        from pymongo.operations import IndexModel, SearchIndexModel

        fields = [
            {"type": "vector", "path": EMBEDDING_FIELD, "numDimensions": dimension, "similarity": similarity},
            *({"type": "filter", "path": f"metadata.{key}"} for key in FILTER_FIELDS),
        ]
        model = SearchIndexModel(definition={"fields": fields}, name=INDEX_NAME, type="vectorSearch")
        try:
            if await self._create_collection() or await self.is_unfinished():
                await self._clear_leftover_index()
            # Regular indexes on the filter keys too: the search index can't serve a count or a
            # delete by job or session, which would otherwise scan the whole collection.
            await self._collection.create_indexes([IndexModel(f"metadata.{key}") for key in FILTER_FIELDS])
            await self._collection.create_search_index(model)
        except OperationFailure as exc:
            if (winner := await self.vector_field()) is not None:
                return winner
            logger.error("MongoDB Atlas refused the vector index for KB %s: %s", self._kb_name, exc)
            raise MongoAtlasErrors.index_refused(exc) from exc
        return None

    async def _create_collection(self) -> bool:
        """Create the KB's collection, or do nothing when another upload created it first.

        pymongo reports an existing collection as ``CollectionInvalid`` when it sees it first,
        and the server as ``NamespaceExists`` when both uploads checked before either created it.

        Returns:
            True when this call created the collection.

        Raises:
            OperationFailure: Atlas refused the create for another reason.
        """
        from pymongo.errors import CollectionInvalid, OperationFailure

        try:
            await self._database.create_collection(self._collection_name)
        except CollectionInvalid:
            return False
        except OperationFailure as exc:
            if exc.code != NAMESPACE_EXISTS_CODE:
                raise
            return False
        return True

    async def is_unfinished(self) -> bool:
        """Say whether an earlier ``create`` stopped before it had cleared a deleted KB's index.

        ``create`` makes the regular indexes right after that, so an empty collection without them
        was cut off earlier, and a vector index listed on it is not to be trusted.
        """
        if set(await self._collection.index_information()) - {"_id_"}:
            return False
        return await self._collection.find_one({}, {"_id": 1}) is None

    async def _clear_leftover_index(self) -> None:
        """Remove the index of a deleted KB from the collection this call just created.

        Atlas forgets a dropped collection's search index in the background. Recreate the
        collection under the same name before that, and the old index shows up on it, still
        "ready". Creating the new index then does nothing, the old one disappears, and the
        chunks can't be searched. A collection that ``create`` hasn't finished has no index of its
        own, so whatever is listed is a leftover.

        That holds because Langflow's storage lock lets one upload at a time into a KB. Without it,
        a second upload could have built its index by now, and this would remove it.

        Raises:
            RuntimeError: Atlas still lists the old index after ``LEFTOVER_INDEX_TIMEOUT_S``.
                Nothing was written, so the ingestion helper can retry.
        """
        from pymongo.errors import OperationFailure

        if not await self.search_indexes():
            return
        with contextlib.suppress(OperationFailure):  # it may vanish by itself first; the loop checks
            await self._collection.drop_search_index(INDEX_NAME)
        deadline = time.monotonic() + LEFTOVER_INDEX_TIMEOUT_S
        while await self.search_indexes():
            if time.monotonic() >= deadline:
                # Without the collection, the retry starts here again instead of trusting the old index.
                if await self._collection.find_one({}, {"_id": 1}) is None:  # never one with data
                    await self._collection.drop()
                msg = (
                    "MongoDB Atlas is still removing the old index of a deleted knowledge base. Try again in a minute."
                )
                raise RuntimeError(msg)
            await asyncio.sleep(1)

    async def wait_until_queryable(self) -> None:
        """Wait until Atlas can search the new index, for at most ``INDEX_READY_TIMEOUT_S``.

        Not waiting long enough is not an error: writes work while the index builds, and a
        search in the meantime says "still indexing".
        """
        deadline = time.monotonic() + INDEX_READY_TIMEOUT_S
        while time.monotonic() < deadline:
            if any(index.get("queryable") for index in await self.search_indexes()):
                return
            await asyncio.sleep(1)
        logger.warning(
            "MongoDB Atlas index for KB %s is still building after %ss", self._kb_name, INDEX_READY_TIMEOUT_S
        )


class MongoAtlasErrors:
    """Turns a failure into a message that is safe to show and says what to fix.

    The raw error goes to the server log only. The user sees one of these sentences, which
    never contain the URI or password.
    """

    AUTH_FAILED_CODES = frozenset({18, 8000})  # Atlas's codes for a wrong user or password
    UNAUTHORIZED_CODE = 13  # the user lacks a role the command needs
    # Atlas also reports a missing role with its generic 8000, so there only the text tells.
    NOT_ALLOWED_TEXT = "not allowed to do action"

    @classmethod
    def explain(cls, exc: Exception) -> str:
        """Pick the message for one failure.

        Args:
            exc: The exception raised while connecting or running a command.

        Returns:
            One sentence for the user. Langflow's own ``ValueError`` messages pass through
            unchanged, because they are already safe and specific.
        """
        if isinstance(exc, ValueError):
            return str(exc)
        if isinstance(exc, ImportError):  # checked before the import below, which would fail the same way
            return "MongoDB Atlas needs the pymongo package. Install Langflow's 'mongodb' extra."
        from pymongo.errors import OperationFailure, ServerSelectionTimeoutError

        if isinstance(exc, OperationFailure) and cls.lacks_role(exc):
            return (
                "MongoDB Atlas accepted the login, but this database user isn't allowed to do that. Give it the "
                "readWrite role in Atlas, under Database Access."
            )
        if isinstance(exc, OperationFailure) and exc.code in cls.AUTH_FAILED_CODES:
            return "MongoDB Atlas authentication failed. Check the user name and password in the connection string."
        if isinstance(exc, ServerSelectionTimeoutError):
            return (
                "Could not reach the MongoDB Atlas cluster. Check that it isn't paused and that this "
                "server's IP address is on the Atlas Network Access list."
            )
        return "MongoDB Atlas connection failed. See the server log for details."

    @classmethod
    def lacks_role(cls, exc: Exception) -> bool:
        """Say whether the server refused a command because the user lacks a role for it.

        Args:
            exc: The ``OperationFailure`` the command raised.

        Returns:
            True for a missing role, False for a wrong password or anything else.
        """
        return getattr(exc, "code", None) == cls.UNAUTHORIZED_CODE or cls.NOT_ALLOWED_TEXT in str(exc).lower()

    @classmethod
    def index_refused(cls, exc: Exception) -> BackendConfigurationError:
        """Build the error for Atlas refusing to create a KB's collection or index.

        Args:
            exc: The ``OperationFailure`` Atlas raised. Only its code is used.

        Returns:
            The error to raise. Atlas's own reason goes to the log, not into the message.
        """
        if cls.lacks_role(exc):
            return BackendConfigurationError(
                "The MongoDB Atlas user can't create collections or search indexes. It needs readWrite."
            )
        # Most often the tier's search index limit, which counts every index on the cluster,
        # including ones Langflow didn't create.
        return BackendConfigurationError(
            "MongoDB Atlas refused to create the vector index for this knowledge base. The cluster "
            "may have reached its search index limit, which also counts search indexes created "
            "outside Langflow: delete an unused knowledge base or search index, or use a larger "
            "cluster tier."
        )

    @staticmethod
    def dimension_mismatch(kb_name: str, stored: int, current: int) -> BackendConfigurationError:
        """Build the error for embeddings whose size doesn't match the KB's index.

        Args:
            kb_name: The knowledge base's name.
            stored: The dimension the KB's index was built with.
            current: The dimension the current embedding model makes.

        Returns:
            The error to raise.
        """
        return BackendConfigurationError(
            f"Knowledge base {kb_name!r} was built with {stored}-dimension embeddings, but the current "
            f"model makes {current}. Use the original embedding model or a new knowledge base."
        )


# --------------------------------------------------------------------------------------------
# The backend: what the rest of Langflow calls. Each method delegates to a class above.
# --------------------------------------------------------------------------------------------


class MongoAtlasBackend(BaseVectorStoreBackend):
    """MongoDB Atlas Vector Search as a Langflow knowledge base backend.

    A facade: it keeps the interface Langflow expects from every backend and hands the work
    to ``MongoAtlasSettingsReader``, ``MongoAtlasConnection`` and ``MongoAtlasErrors``.

    Lifecycle:
        1. ``ensure_ready`` (from the base class) calls ``_resolve_secrets`` once.
        2. Commands use ``_collection``; the first one opens the connection.
        3. The first upload calls ``ensure_index``, which builds the vector index.
        4. ``teardown`` closes the connection.
    """

    backend_type = BackendType.MONGODB
    # Both are set by _resolve_secrets, which ensure_ready runs before any other method.
    _settings: MongoAtlasSettings
    _connection: MongoAtlasConnection
    # The dimension ensure_index last confirmed, so later uploads skip the round trip to Atlas.
    _index_dimension: int | None = None

    async def _resolve_secrets(self) -> None:
        """Read and check the settings, and prepare the connection.

        Raises:
            ValueError: No connection string is set, or it is invalid.
            SSRFProtectionError: The connection string points somewhere it must not.
        """
        self._settings = await MongoAtlasSettingsReader(self).read()
        self._connection = MongoAtlasConnection(self._settings)

    @property
    def store_location(self) -> tuple[Any, ...]:
        """Where the data lives, used to tell whether two KBs share a store.

        Returns:
            ``(sorted hosts with ports, database name, collection name)``. Never includes
            credentials.
        """
        return (tuple(sorted(mongodb_hosts(self._settings.uri))), self._settings.db_name, self.collection_name)

    @property
    def collection_name(self) -> str:
        """The name of this KB's own collection.

        Returns:
            The owner-scoped ``lf_<hash>`` name, the superuser's ``collection_name`` override,
            or a staging copy's hidden name.
        """
        if self.staging_token:
            return self._staging_name()
        return resolve_storage_name(
            kb_name=self.kb_name,
            owner_id=self._coerce_user_uuid(),
            override=self.backend_config.get("collection_name"),
            override_key="collection_name",
            backend="MongoAtlasBackend",
            storage="collection",
        )

    @property
    def similarity(self) -> str:
        """The similarity a new index gets, from ``backend_config``.

        Returns:
            ``cosine`` (the default), ``euclidean`` or ``dotProduct``.

        Raises:
            ValueError: ``backend_config`` names any other similarity.
        """
        similarity = self.backend_config.get("similarity") or "cosine"
        allowed = MongoAtlasIndexManager.METRICS
        if similarity not in allowed:
            msg = f"MongoDB Atlas similarity must be one of {', '.join(allowed)}; got {similarity!r}."
            raise ValueError(msg)
        return similarity

    @property
    def distance_metric(self) -> str:
        """The metric a new index gets, in Langflow's names. ``get_distance_metric`` reads an existing one.

        Returns:
            ``cosine``, ``l2`` or ``inner_product``.
        """
        return MongoAtlasIndexManager.METRICS[self.similarity]

    async def get_distance_metric(self) -> str:
        """Read the metric of the index Atlas actually holds.

        Returns:
            The index's metric in Langflow's names, or ``distance_metric`` when there is no
            index yet.
        """
        await self.ensure_ready()
        vector = await self._indexes().vector_field()
        if vector is None:
            return self.distance_metric
        return MongoAtlasIndexManager.METRICS.get(vector["similarity"], vector["similarity"])

    async def ensure_index(self, dimension: int) -> None:
        """Make sure this KB's collection and vector index exist. Safe to call again.

        Like OpenSearch and Postgres, the index waits for the first upload, because only then
        is the embedding dimension known.

        Args:
            dimension: Length of the vectors about to be written.

        Raises:
            BackendConfigurationError: Atlas refused to create the index, or the KB's index was
                built for another dimension.
        """
        if self._index_dimension == dimension:
            return
        await self.ensure_ready()
        indexes = self._indexes()
        vector = await indexes.vector_field()
        if vector is None or await indexes.is_unfinished():
            vector = await indexes.create(dimension, self.similarity)
            await indexes.wait_until_queryable()
        if vector is not None and vector["numDimensions"] != dimension:
            raise MongoAtlasErrors.dimension_mismatch(self.kb_name, vector["numDimensions"], dimension)
        self._index_dimension = dimension

    def _get_client(self) -> Any:
        """Return the pymongo client. Call ``ensure_ready`` first.

        Returns:
            The shared ``AsyncMongoClient`` for this backend.
        """
        return self._connection.client()

    def _database(self) -> Any:
        """Return the database that holds this KB's collection. Call ``ensure_ready`` first."""
        return self._get_client()[self._settings.db_name]

    def _collection(self) -> Any:
        """Return this KB's collection. Call ``ensure_ready`` first."""
        return self._database()[self.collection_name]

    def _indexes(self) -> MongoAtlasIndexManager:
        """Return an index manager for this KB's collection. Call ``ensure_ready`` first."""
        return MongoAtlasIndexManager(self._database(), self._collection(), self.collection_name, self.kb_name)

    def _build_vector_store(self) -> VectorStore:
        """Not supported yet: reads and writes arrive in a later change.

        Raises:
            NotImplementedError: Always.
        """
        msg = "MongoDB Atlas reads and writes are not available in this build yet."
        raise NotImplementedError(msg)

    async def test_connection(self) -> TestConnectionResult:
        """Check that Langflow can reach the cluster and read the database.

        Never raises: every failure becomes a result with a plain-words message.

        Returns:
            ``ok=True`` on success. On failure, ``ok=False`` with a message from
            ``MongoAtlasErrors`` and the exception type in ``details``.
        """
        try:
            await self.ensure_ready()
            await self._database().list_collection_names()
        except Exception as exc:  # noqa: BLE001 — a failed check is a result, never a 500
            # pymongo never puts the password in its errors, so the raw error is safe to log.
            logger.warning("MongoDB Atlas test connection failed: %s: %s", type(exc).__name__, exc)
            return TestConnectionResult(
                ok=False, message=MongoAtlasErrors.explain(exc), details={"type": type(exc).__name__}
            )
        # The database name is not echoed: it may come from a variable the user can't otherwise read.
        return TestConnectionResult(ok=True, message="Connected to MongoDB Atlas")

    async def teardown(self) -> None:
        """Close the connection pool. Safe to call even if ``ensure_ready`` never ran."""
        connection = getattr(self, "_connection", None)
        if connection is not None:
            await connection.close()
        self._vector_store = None


# The name this class had while it was a stub (Langflow 1.10 to 1.14). Kept so old imports still work.
MongoDBBackend = MongoAtlasBackend
