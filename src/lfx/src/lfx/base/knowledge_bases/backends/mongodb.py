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
     ├── MongoAtlasChunkWriter         upserts embedded chunks in batches
     ├── MongoAtlasChunkReader         reads chunks back
     ├── MongoAtlasVectorSearcher      runs $vectorSearch
     │    └── MongoAtlasFilter         turns a metadata filter into safe MongoDB queries
     ├── MongoAtlasMerger              moves chunks between collections inside Atlas ($merge)
     └── MongoAtlasErrors              turns a failure into a message for the user

Every class name starts with "MongoAtlas", so it can't be mixed up with any future MongoDB
code that is not about knowledge bases. Langflow finds this backend by its type string ``"mongodb"``
(``BackendType.MONGODB``), never by class name, so saved knowledge bases are unaffected.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import math
import os
import re
import time
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Self, TypeVar, cast
from urllib.parse import parse_qsl

from lfx.base.knowledge_bases.backends.base import (
    METADATA_KEY_JOB_ID,
    BackendConfigurationError,
    BackendType,
    BaseVectorStoreBackend,
    IngestedDocument,
    MissingDataError,
    TestConnectionResult,
)
from lfx.base.knowledge_bases.backends.destination_policy import enforce_kb_destination
from lfx.base.knowledge_bases.backends.naming import resolve_storage_name
from lfx.log.logger import logger
from lfx.utils.ssrf_protection import SSRFProtectionError, validate_connector_hostname_for_ssrf

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable

    from langchain_core.documents import Document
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
# A ``$merge`` moves a whole KB inside Atlas before it answers. Allow it this long.
MERGE_TIMEOUT_S = 1_800

INDEX_NAME = "lf_vector_index"
EMBEDDING_FIELD = "embedding"
# Metadata keys a search or delete can filter on. Atlas only filters on fields the
# index declares, so the memory base keys must be here from the start.
FILTER_FIELDS = (METADATA_KEY_JOB_ID, "session_id", "end_user_id", "flow_id")
# How long to wait for Atlas to forget the index of a deleted KB that had the same name. The upload
# holds the KB's storage lock meanwhile, and other calls give up on that after 30 seconds.
LEFTOVER_INDEX_TIMEOUT_S = 20
INDEX_FAILED_MESSAGE = (
    "MongoDB Atlas could not build this knowledge base's search index. See the Langflow server log, "
    f"delete the index {INDEX_NAME} in Atlas, then upload again to rebuild it."
)
# A host as a user may write it. Anything else, such as "#", can mean one host to the allow list and
# another to pymongo.
PLAIN_HOST = re.compile(r"[a-z0-9._:\[\]-]+")
# The server's code for "collection already exists", when two creates race past pymongo's own check.
NAMESPACE_EXISTS_CODE = 48
# Chunks per bulk write. Small enough that a retry after a dropped connection is cheap.
WRITE_BATCH_SIZE = 500
# $vectorSearch looks at this many candidates per result (Atlas recommends 10-20x),
# capped at Atlas's maximum of 10,000.
CANDIDATES_PER_RESULT = 20
MAX_CANDIDATES = 10_000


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


def mongodb_env_configured() -> bool:
    """Return True when MongoDB Atlas is provisioned via env (an auto-default trigger)."""
    return bool(read_mongodb_uri_from_env())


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


class IndexBuildFailedError(RuntimeError):
    """Atlas gave up building the index, so the KB can't be searched until someone repairs it."""


class MongoAtlasSimilarity(str, Enum):
    """The similarities an Atlas vector index can have. A new one needs only its line here.

    Each line gives Atlas's name, which ``backend_config`` uses, and Langflow's name for the metric.
    """

    COSINE = "cosine", "cosine"
    EUCLIDEAN = "euclidean", "l2"
    DOT_PRODUCT = "dotProduct", "inner_product"

    metric: str

    def __new__(cls, name: str, metric: str) -> Self:
        """Make a member whose value is Atlas's name, with Langflow's name as ``metric``."""
        member = str.__new__(cls, name)
        member._value_ = name
        member.metric = metric
        return member


class MongoAtlasIndexManager:
    """Creates and inspects the one vector search index of a knowledge base's collection.

    Atlas keeps search indexes apart from regular ones: they are listed with
    ``list_search_indexes`` and built in the background, so a new index is not searchable
    at once. A new instance is cheap, so the backend makes one per call.

    The index has one ``vector`` field (``EMBEDDING_FIELD``) and one ``filter`` field per key
    in ``FILTER_FIELDS``, so searches can filter by job, session, end user or flow.
    """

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

        Raises:
            BackendConfigurationError: The server is plain MongoDB, without Atlas Search.
                Without this check the first upload would fail with the misleading
                "index limit" message.
        """
        from pymongo.errors import OperationFailure

        try:
            return await (await self._collection.list_search_indexes(INDEX_NAME)).to_list()
        except OperationFailure as exc:
            if MongoAtlasErrors.lacks_role(exc):  # an upload's first command, so a missing role shows here
                raise MongoAtlasErrors.index_refused(exc) from exc
            if exc.code != MongoAtlasErrors.SEARCH_NOT_ENABLED_CODE:
                raise
            msg = "This MongoDB server doesn't support Atlas Vector Search. Use Atlas, or Atlas Local for development."
            raise BackendConfigurationError(msg) from exc

    async def vector_field(self, *, for_upload: bool = False) -> dict[str, Any] | None:
        """Read the vector field of the index.

        Args:
            for_upload: Refuse an index that Atlas failed to build. It never becomes searchable,
                so the KB would keep taking files that no search finds.

        Returns:
            The field's definition, such as ``{"type": "vector", "numDimensions": 384,
            "similarity": "cosine", ...}``, or None when the index doesn't exist yet.

        Raises:
            BackendConfigurationError: ``for_upload`` is set and the index failed to build.
        """
        for index in await self.search_indexes():
            if for_upload and index.get("status") == "FAILED":
                logger.error("MongoDB Atlas failed to build the index of KB %s: %s", self._kb_name, index)
                raise BackendConfigurationError(INDEX_FAILED_MESSAGE)
            if for_upload and index.get("status") == "DELETING":
                # Someone deleted it to repair the KB. Not permanent: the ingestion helper retries.
                msg = "MongoDB Atlas is still deleting this knowledge base's old search index. Try again in a minute."
                raise RuntimeError(msg)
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

    async def queryable_vector_field(self) -> dict[str, Any] | None:
        """Read the vector field of the index, once Atlas can search it.

        Returns:
            The vector field's definition, or None when nothing was uploaded yet.

        Raises:
            RuntimeError: The index exists but Atlas is still building it, or failed to build
                it. Saying so beats returning an empty result that looks like "nothing found".
            BackendConfigurationError: The collection holds chunks but the index is gone,
                most likely deleted in the Atlas UI. The next upload rebuilds it.
        """
        for index in await self.search_indexes():
            if index.get("status") == "FAILED":
                logger.error("MongoDB Atlas failed to build the index of KB %s: %s", self._kb_name, index)
                raise IndexBuildFailedError(INDEX_FAILED_MESSAGE)
            if not index.get("queryable"):
                msg = "MongoDB Atlas is still indexing this knowledge base. Try the search again in a minute."
                raise RuntimeError(msg)
            fields = (index.get("latestDefinition") or {}).get("fields", [])
            return next((f for f in fields if f.get("type") == "vector"), None)
        if await self._collection.find_one({}, {"_id": 1}) is not None:
            logger.error("MongoDB Atlas vector index is missing for KB %s", self._kb_name)
            msg = "This knowledge base's vector index is missing in MongoDB Atlas. Upload a file to rebuild it."
            raise BackendConfigurationError(msg)
        return None


class MongoAtlasChunkWriter:
    """Upserts embedded chunks into a knowledge base's collection.

    Each chunk is stored as ``{_id, text, embedding, metadata}`` and written by ``_id`` with
    an upsert, so writing the same chunk twice (a retry, a re-ingest) never duplicates it.
    Writes go in batches of ``WRITE_BATCH_SIZE``.

    A failed write never carries the chunk text onward: pymongo's error text can quote the
    failed operation, so only the error codes reach logs, retry warnings and results.
    """

    def __init__(self, collection: Any, kb_name: str) -> None:
        """Create a writer for one collection.

        Args:
            collection: The KB's ``pymongo`` async collection.
            kb_name: The knowledge base's name, for log lines.
        """
        self._collection = collection
        self._kb_name = kb_name

    @staticmethod
    def check_vectors(docs: list[IngestedDocument]) -> None:
        """Refuse vectors that search could never rank.

        A NaN, infinite or all-zero vector has no direction. Checking before anything is
        written makes the upload fail as a whole, instead of silently losing those chunks.

        Args:
            docs: The chunks about to be written.

        Raises:
            BackendConfigurationError: A chunk's vector is all zeros, NaN or infinite.
        """
        for doc in docs:
            vector = doc.embedding or ()
            if not any(vector) or not all(map(math.isfinite, vector)):
                msg = "The embedding model returned an all-zero or NaN vector for a chunk. Check the embedding model."
                raise BackendConfigurationError(msg)

    async def write(self, ids: list[str], docs: list[IngestedDocument]) -> int:
        """Upsert the chunks, one batch at a time.

        Args:
            ids: The chunk ids, one per document, in the same order.
            docs: The chunks, each with its embedding.

        Returns:
            How many chunks were new. Replaced chunks are not counted.

        Raises:
            BackendConfigurationError: A permanent failure: a chunk over 16 MB, a full cluster
                or a user without write rights. Nothing in the batch should be retried.
            OperationFailure: A failure worth retrying, such as a dropped connection. Its
                message holds only the error codes.
        """
        from pymongo import ReplaceOne

        upserted = 0
        for start in range(0, len(docs), WRITE_BATCH_SIZE):
            end = start + WRITE_BATCH_SIZE
            ops = [
                ReplaceOne(
                    {"_id": chunk_id},
                    {"text": doc.content, EMBEDDING_FIELD: doc.embedding, "metadata": doc.metadata or {}},
                    upsert=True,
                )
                for chunk_id, doc in zip(ids[start:end], docs[start:end], strict=False)
            ]
            upserted += await self._write_batch(ops)
        return upserted

    async def _write_batch(self, ops: list[Any]) -> int:
        """Send one batch, and turn a failure into an error that holds no chunk text.

        Args:
            ops: The ``ReplaceOne`` operations of one batch.

        Returns:
            How many chunks in the batch were new.

        Raises:
            BackendConfigurationError: A permanent failure (see ``MongoAtlasErrors.write_error``).
            OperationFailure: A failure worth retrying.
        """
        from pymongo.errors import BulkWriteError, DocumentTooLarge, OperationFailure

        try:
            # Unordered: one bad chunk doesn't stop the rest of the batch.
            result = await self._collection.bulk_write(ops, ordered=False)
        except (BulkWriteError, DocumentTooLarge, OperationFailure) as exc:
            codes = MongoAtlasErrors.write_codes(exc)
            summary = f"MongoDB Atlas write failed: {type(exc).__name__}, codes {sorted(codes)}"
            permanent = MongoAtlasErrors.write_error(exc, codes)
            if permanent is None:
                # The ingestion helper retries this with backoff; upserts by id make that safe.
                # "from None" keeps the original, which may quote chunk text, out of tracebacks.
                raise OperationFailure(summary, code=getattr(exc, "code", None)) from None
            logger.error("%s (KB %s)", summary, self._kb_name)
            raise permanent from None
        return result.upserted_count


class MongoAtlasChunkReader:
    """Reads chunks back from a knowledge base's collection.

    Large reads stream through one server cursor in ``_id`` order, so a big KB is never
    loaded into memory at once and a stopped copy can resume after the last id it handled.
    """

    def __init__(self, collection: Any) -> None:
        """Create a reader for one collection.

        Args:
            collection: The KB's ``pymongo`` async collection.
        """
        self._collection = collection

    async def vector_size(self) -> int | None:
        """Return the length of a stored chunk's vector, or None when there are no chunks."""
        chunk = await self._collection.find_one({}, {EMBEDDING_FIELD: 1})
        return len(chunk[EMBEDDING_FIELD]) if chunk else None

    async def by_ids(self, ids: list[str]) -> list[Document]:
        """Read chunks by id, without their vectors.

        Args:
            ids: The chunk ids to look for. Duplicates are fine.

        Returns:
            The chunks that exist, in no particular order. Missing ids are left out.
        """
        from langchain_core.documents import Document

        cursor = self._collection.find({"_id": {"$in": list(dict.fromkeys(ids))}}, {EMBEDDING_FIELD: 0})
        return [
            Document(id=d["_id"], page_content=d.get("text", ""), metadata=d.get("metadata", {})) async for d in cursor
        ]

    async def stream(
        self, query: dict[str, Any], *, batch_size: int, include_embeddings: bool
    ) -> AsyncGenerator[list[IngestedDocument], None]:
        """Yield the chunks that match ``query`` in ``_id`` order, ``batch_size`` at a time.

        Sorting by ``_id`` uses the collection's built-in index and gives the same order on
        every run. The server cursor is closed however the caller stops: at the end, early,
        on an error or on cancellation.

        Args:
            query: A MongoDB query on the chunks, such as ``{}`` for all of them.
            batch_size: How many chunks each yielded list holds (the last may hold fewer).
            include_embeddings: Read each chunk's vector too. Leave off when it isn't needed.

        Yields:
            Lists of chunks.
        """
        projection = None if include_embeddings else {EMBEDDING_FIELD: 0}
        cursor = self._collection.find(query, projection, batch_size=batch_size).sort("_id", 1)
        try:
            batch: list[IngestedDocument] = []
            async for row in cursor:
                batch.append(
                    IngestedDocument(
                        id=row["_id"],
                        content=row.get("text", ""),
                        metadata=row.get("metadata", {}),
                        embedding=row.get(EMBEDDING_FIELD) if include_embeddings else None,
                    )
                )
                if len(batch) >= batch_size:
                    yield batch
                    batch = []
            if batch:
                yield batch
        finally:
            await cursor.close()


class MongoAtlasFilter:
    """Turns Langflow's flat metadata filter into MongoDB queries that can't be abused.

    Langflow filters chunks by plain ``{key: value}`` pairs, such as ``{"session_id": "s1"}``.
    Chunk metadata lives under ``metadata.<key>``. Keys the vector index declares
    (``FILTER_FIELDS``) can run inside ``$vectorSearch``; any other key must run afterwards.
    """

    @staticmethod
    def split(where: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """Split a filter into the part ``$vectorSearch`` can run and the rest.

        Every key must be a plain name and every value a plain scalar, so a caller can't
        smuggle in an operator like ``{"$ne": None}`` or a dotted path.

        Args:
            where: A flat ``{key: value}`` filter. Empty means "no filter".

        Returns:
            ``(indexed, other)``: two queries on ``metadata.<key>`` with ``$eq``. ``indexed``
            holds the keys in ``FILTER_FIELDS``; ``other`` holds the rest.

        Raises:
            ValueError: A key is empty, starts with ``$``, has a dot, or a value is not a scalar.
        """
        indexed: dict[str, Any] = {}
        other: dict[str, Any] = {}
        for key, value in where.items():
            if not isinstance(key, str) or not key or key.startswith("$") or "." in key or "\0" in key:
                msg = f"Invalid metadata filter key {key!r}."
                raise ValueError(msg)
            if value is not None and not isinstance(value, str | int | float | bool):
                msg = f"Metadata filter {key!r} must be a plain value, not {type(value).__name__}."
                raise ValueError(msg)
            # $eq matches the value as a whole, even a string that starts with "$".
            (indexed if key in FILTER_FIELDS else other)[f"metadata.{key}"] = {"$eq": value}
        return indexed, other


class MongoAtlasVectorSearcher:
    """Runs one ``$vectorSearch`` query against a knowledge base's collection."""

    def __init__(self, collection: Any) -> None:
        """Create a searcher for one collection.

        Args:
            collection: The KB's ``pymongo`` async collection.
        """
        self._collection = collection

    async def search(
        self, query_vector: list[float], k: int, where: dict[str, Any], *, with_scores: bool
    ) -> list[tuple[Document, float]]:
        """Find the ``k`` chunks closest to ``query_vector``.

        Filters on indexed keys run inside the search. Others run after it, so the search
        fetches more candidates to still have ``k`` results once they drop some. If that isn't
        enough, it runs once more with as many as Atlas allows, ``MAX_CANDIDATES``.

        Args:
            query_vector: The embedded query. Its length must match the index.
            k: How many results to return, at most ``MAX_CANDIDATES``.
            where: A flat metadata filter (see ``MongoAtlasFilter``).
            with_scores: Return Atlas's score (higher is closer) instead of 0.0.

        Returns:
            ``(chunk, score)`` pairs, closest first, without vectors.
        """
        from langchain_core.documents import Document

        indexed, other = MongoAtlasFilter.split(where)
        limit = min(k * CANDIDATES_PER_RESULT, MAX_CANDIDATES) if other else k
        rows = await self._run(query_vector, k, limit, indexed, other)
        if other and len(rows) < k and limit < MAX_CANDIDATES:
            rows = await self._run(query_vector, k, MAX_CANDIDATES, indexed, other)
        return [
            (
                Document(id=r["_id"], page_content=r.get("text", ""), metadata=r.get("metadata", {})),
                r["score"] if with_scores else 0.0,
            )
            for r in rows
        ]

    async def _run(
        self, query_vector: list[float], k: int, limit: int, indexed: dict[str, Any], other: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Run the query: fetch ``limit`` chunks, apply ``other`` to them, and keep the first ``k``."""
        search: dict[str, Any] = {
            "index": INDEX_NAME,
            "path": EMBEDDING_FIELD,
            "queryVector": list(query_vector),
            "numCandidates": min(max(limit, k * CANDIDATES_PER_RESULT), MAX_CANDIDATES),
            "limit": limit,
        }
        if indexed:
            search["filter"] = indexed
        pipeline = [
            {"$vectorSearch": search},
            *([{"$match": other}] if other else []),
            {"$limit": k},
            {"$project": {EMBEDDING_FIELD: 0, "score": {"$meta": "vectorSearchScore"}}},
        ]
        return await (await self._collection.aggregate(pipeline)).to_list()


class MongoAtlasMerger:
    """Moves chunks into a knowledge base's live collection inside Atlas, with ``$merge``.

    ``$merge`` runs on the cluster, so no chunk passes through Langflow. It upserts by
    ``_id``, so running it again after a cut is safe. Used by deploys, which stage chunks
    in a hidden collection first and then move them live.
    """

    def __init__(self, db_name: str, collection_name: str, ensure_index: Callable[[int], Awaitable[Any]]) -> None:
        """Create a merger into one live collection.

        Args:
            db_name: The database of the live collection.
            collection_name: The live collection's name.
            ensure_index: The backend's ``ensure_index``. It builds the live index on a first
                deploy, and refuses vectors of another dimension.
        """
        self._into = {"db": db_name, "coll": collection_name}
        self._ensure_index = ensure_index

    async def merge_from(self, source: Any, match: dict[str, Any] | None = None) -> bool:
        """Upsert ``source``'s chunks into the live collection.

        Args:
            source: Any collection on the same cluster, in any database.
            match: A query that picks which chunks to move, or None for all of them.

        Returns:
            True when chunks were moved, False (writing nothing) when ``source`` is empty.

        Raises:
            BackendConfigurationError: The chunks' dimension doesn't match the live index, or
                they don't all have the same one.
        """
        first = await source.find_one({}, {EMBEDDING_FIELD: 1}, sort=[("_id", 1)])
        if first is None:
            return False
        dimension = len(first[EMBEDDING_FIELD])
        # Atlas silently leaves a vector of another size out of the index, so its chunk would go live
        # but never be found. Checked before the index, which a refused merge must not build.
        other = await self.find_other_width(source, dimension, match)
        if other is not None:
            raise MongoAtlasErrors.mixed_dimensions(dimension, len(other.get(EMBEDDING_FIELD) or []))
        await self._ensure_index(dimension)
        merge = {"into": self._into, "on": "_id", "whenMatched": "replace", "whenNotMatched": "insert"}
        pipeline = [{"$match": match}] if match is not None else []
        await self.run(source, [*pipeline, {"$merge": merge}])
        return True

    async def move_staging(self, staging: Any, limit: int | None) -> int:
        """Move a deploy's staged chunks live, and drop the staging collection once it is empty.

        Args:
            staging: The deploy's hidden staging collection.
            limit: Move only this many chunks (the lowest ids), or None to move them all in
                one step. Moved chunks leave staging, so calling again continues.

        Returns:
            How many chunks moved. 0 when nothing was staged, or an earlier run moved it all.
        """
        ids: list[Any] = []
        if limit is not None:
            ids = [d["_id"] async for d in staging.find({}, {"_id": 1}, sort=[("_id", 1)], limit=limit)]
        if not await self.merge_from(staging, {"_id": {"$in": ids}} if limit is not None else None):
            await staging.drop()
            return 0
        if limit is None:
            moved = await staging.count_documents({})
            await staging.drop()
            return moved
        # Merge before delete: a cut between the two leaves chunks in both, and the rerun re-upserts them.
        await staging.delete_many({"_id": {"$in": ids}})
        if await staging.find_one({}, {"_id": 1}) is None:
            await staging.drop()
        return len(ids)

    @staticmethod
    async def find_other_width(source: Any, dimension: int, match: dict[str, Any] | None) -> dict[str, Any] | None:
        """Find a chunk about to move whose vector isn't ``dimension`` long.

        No index answers this, so Atlas reads every chunk: it gets the merge's time limit.

        Args:
            source: The collection the chunks are read from.
            dimension: The length every vector should have.
            match: The same query the merge uses, or None for all chunks.

        Returns:
            One such chunk, or None when all of them fit.
        """
        import pymongo

        wrong_width = {EMBEDDING_FIELD: {"$not": {"$size": dimension}}}
        with pymongo.timeout(MERGE_TIMEOUT_S):
            return await source.find_one({**(match or {}), **wrong_width}, {EMBEDDING_FIELD: 1})

    @staticmethod
    async def run(source: Any, pipeline: list[dict[str, Any]]) -> None:
        """Run a ``$merge`` pipeline under its own, longer time limit.

        Atlas answers only when the whole move is done, which for a large KB can take longer
        than ``SOCKET_TIMEOUT_MS`` allows any reply.

        Args:
            source: The collection the pipeline reads.
            pipeline: The aggregation stages, ending with ``$merge``.
        """
        import pymongo

        with pymongo.timeout(MERGE_TIMEOUT_S):
            await (await source.aggregate(pipeline)).to_list()


class MongoAtlasErrors:
    """Turns a failure into a message that is safe to show and says what to fix.

    The raw error goes to the server log only. The user sees one of these sentences, which
    never contain the URI or password.
    """

    AUTH_FAILED_CODE = 18  # a wrong user or password; Atlas often says it with its generic 8000 instead
    ATLAS_CODE = 8000
    UNAUTHORIZED_CODE = 13  # the user lacks a role the command needs
    # A plain MongoDB server (not Atlas or Atlas Local) answers search index commands with this.
    SEARCH_NOT_ENABLED_CODE = 31082
    # The server's "document over 16 MB" (BSONObjectTooLarge); pymongo raises DocumentTooLarge when it sees it first.
    TOO_LARGE_CODE = 10334
    # Out of disk on a dedicated cluster. A shared tier says "over your space quota" with
    # Atlas's generic 8000 instead, which it also uses for throttling, so the text decides.
    OUT_OF_DISK_CODE = 14031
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
        if isinstance(exc, OperationFailure):
            # A full or throttled cluster answers with 8000 too, so there only the text tells.
            text = str(exc).lower()
            if "space quota" in text:
                return "MongoDB Atlas refused the request: the cluster's storage is full."
            if exc.code == cls.AUTH_FAILED_CODE or (exc.code == cls.ATLAS_CODE and "auth" in text):
                return "MongoDB Atlas authentication failed. Check the user name and password in the connection string."
            return "MongoDB Atlas refused the request. See the server log for details."
        if isinstance(exc, ServerSelectionTimeoutError):
            return (
                "Could not reach the MongoDB Atlas cluster. Check that it isn't paused and that this "
                "server's IP address is on the Atlas Network Access list."
            )
        return "MongoDB Atlas connection failed. See the server log for details."

    @classmethod
    def without_address(cls, exc: Exception) -> Exception:
        """Replace a driver or server error's text, which can list the cluster's hosts and addresses.

        The type stays the same, because callers retry or classify by it.

        Args:
            exc: Any exception a backend method raised.

        Returns:
            A new error of the same type with a safe message, or ``exc`` itself when it isn't a
            MongoDB error or is already safe. The original goes to the server log.
        """
        try:
            from pymongo.errors import BulkWriteError, ConfigurationError, ConnectionFailure, OperationFailure
        except ImportError:
            return exc
        # Langflow's own sentences start with one of these. The writer already cleans a bulk write error.
        ours = ("MongoDB Atlas", "Could not reach the MongoDB Atlas")
        if str(exc).startswith(ours) or isinstance(exc, BulkWriteError):
            return exc
        if not isinstance(exc, ConfigurationError | ConnectionFailure | OperationFailure):
            return exc
        logger.error("MongoDB Atlas error: %s: %s", type(exc).__name__, exc)
        if isinstance(exc, OperationFailure):
            return type(exc)(cls.explain(exc), exc.code)
        return type(exc)(cls.explain(exc))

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
    def write_codes(exc: Exception) -> set[int]:
        """Collect the server's error codes from a failed write.

        Args:
            exc: The exception a bulk write raised.

        Returns:
            The batch's own code and each failed chunk's code. Empty when there are none.
        """
        from pymongo.errors import BulkWriteError

        details = exc.details.get("writeErrors", []) if isinstance(exc, BulkWriteError) else []
        return {code for code in (getattr(exc, "code", None), *(e.get("code") for e in details)) if code is not None}

    @staticmethod
    def server_text(exc: Exception) -> str:
        """Return only what the server said, never the chunks that a bulk write error quotes.

        Args:
            exc: The exception a write raised.

        Returns:
            The server's messages. A document that mentions a "space quota" must not read as one.
        """
        from pymongo.errors import BulkWriteError

        if not isinstance(exc, BulkWriteError):
            return str(exc)
        details = exc.details or {}
        errors = [*details.get("writeErrors", []), *details.get("writeConcernErrors", [])]
        return " ".join(str(error.get("errmsg", "")) for error in errors)

    @classmethod
    def write_error(cls, exc: Exception, codes: set[int]) -> BackendConfigurationError | None:
        """Decide whether a failed write is permanent, and word it if so.

        Network drops and throttling are not permanent: the ingestion helper retries them.

        Args:
            exc: The exception a bulk write raised.
            codes: Its error codes, from ``write_codes``.

        Returns:
            The error to raise for a permanent failure, or None when the write should be retried.
        """
        from pymongo.errors import DocumentTooLarge

        if isinstance(exc, DocumentTooLarge) or cls.TOO_LARGE_CODE in codes:
            msg = "A chunk is larger than MongoDB's 16 MB document limit. Use a smaller chunk size."
        elif cls.OUT_OF_DISK_CODE in codes or "space quota" in cls.server_text(exc).lower():
            msg = "MongoDB Atlas refused the write: the cluster's storage is full."
        elif cls.UNAUTHORIZED_CODE in codes or cls.NOT_ALLOWED_TEXT in cls.server_text(exc).lower():
            msg = "The MongoDB Atlas user can't write to this database. It needs readWrite."
        else:
            return None
        return BackendConfigurationError(msg)

    @staticmethod
    def data_missing() -> MissingDataError:
        """Build the error for a KB whose chunks aren't on the connected database.

        Returns:
            The error to raise. It points at the two settings that most likely moved.
        """
        return MissingDataError(
            "Langflow has chunks on record for this knowledge base, but the connected MongoDB Atlas database "
            "has none of them. Check that MONGODB_ATLAS_URI and MONGODB_ATLAS_DB_NAME still point to the "
            "cluster and database where it was created."
        )

    @staticmethod
    def query_dimension_mismatch(kb_name: str, stored: int, current: int) -> BackendConfigurationError:
        """Build the error for a search query whose embedding size doesn't match the KB.

        Args:
            kb_name: The knowledge base's name.
            stored: The dimension of the KB's embeddings.
            current: The dimension the current embedding model makes.

        Returns:
            The error to raise.
        """
        return BackendConfigurationError(
            f"Knowledge base {kb_name!r} holds {stored}-dimension embeddings, but the current model makes {current}."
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

    @staticmethod
    def mixed_dimensions(first: int, other: int) -> BackendConfigurationError:
        """Build the error for a merge whose chunks don't all have vectors of one size.

        Args:
            first: The dimension of the first chunk.
            other: The dimension of a chunk that differs.

        Returns:
            The error to raise.
        """
        return BackendConfigurationError(
            f"The chunks to merge mix {first}-dimension and {other}-dimension embeddings. "
            "Embed them all with one model, then try again."
        )


# --------------------------------------------------------------------------------------------
# The backend: what the rest of Langflow calls. Each method delegates to a class above.
# --------------------------------------------------------------------------------------------


_Class = TypeVar("_Class", bound=type)


def _without_addresses(cls: _Class) -> _Class:
    """Class decorator: no public async method lets the cluster's address out in an error.

    Uploads save the error on the knowledge base and flows show it, so every user would see it.
    Wrapping the class covers methods added later too, and those it inherits, such as the
    ``add_embedded_documents`` that uploads go through.
    """

    def wrap(method: Any) -> Any:
        if inspect.isasyncgenfunction(method):

            @functools.wraps(method)
            async def stream(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
                try:
                    async with contextlib.aclosing(method(*args, **kwargs)) as items:
                        async for item in items:
                            yield item
                except Exception as exc:
                    if (safe := MongoAtlasErrors.without_address(exc)) is exc:
                        raise
                    raise safe from None

            return stream

        @functools.wraps(method)
        async def call(*args: Any, **kwargs: Any) -> Any:
            try:
                return await method(*args, **kwargs)
            except Exception as exc:
                if (safe := MongoAtlasErrors.without_address(exc)) is exc:
                    raise
                raise safe from None

        return call

    for name, method in inspect.getmembers(cls, inspect.isfunction):
        if not name.startswith("_") and (inspect.iscoroutinefunction(method) or inspect.isasyncgenfunction(method)):
            setattr(cls, name, wrap(method))
    return cls


@_without_addresses
class MongoAtlasBackend(BaseVectorStoreBackend):
    """MongoDB Atlas Vector Search as a Langflow knowledge base backend.

    A facade: it keeps the interface Langflow expects from every backend and hands the work
    to ``MongoAtlasSettingsReader``, ``MongoAtlasConnection`` and ``MongoAtlasErrors``.

    Lifecycle:
        1. ``ensure_ready`` (from the base class) calls ``_resolve_secrets`` once.
        2. Commands use ``_collection``; the first one opens the connection.
        3. The first upload calls ``ensure_index``, which builds the vector index, then
           ``MongoAtlasChunkWriter`` writes the chunks.
        4. ``teardown`` closes the connection.
    """

    backend_type = BackendType.MONGODB
    # A deploy stages chunks in a hidden collection of its own (collection_name reads staging_token).
    supports_staging = True
    # Both are set by _resolve_secrets, which ensure_ready runs before any other method.
    _settings: MongoAtlasSettings
    _connection: MongoAtlasConnection
    # The dimension ensure_index last confirmed, so later uploads skip the round trip to Atlas.
    _index_dimension: int | None = None
    # How many chunks the last write added, for add_documents to return.
    _last_upserted: int = 0

    async def _resolve_secrets(self) -> None:
        """Read and check the settings, and prepare the connection.

        Raises:
            ValueError: No connection string is set, or it is invalid.
            SSRFProtectionError: The connection string points somewhere it must not.
        """
        self._settings = await self._settings_reader().read()
        self._connection = MongoAtlasConnection(self._settings)

    def _settings_reader(self) -> MongoAtlasSettingsReader:
        """Return the reader that finds this backend's settings. Tests replace it."""
        return MongoAtlasSettingsReader(self)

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
    def similarity(self) -> MongoAtlasSimilarity:
        """The similarity a new index gets, from ``backend_config``. Cosine unless it says otherwise.

        Raises:
            ValueError: ``backend_config`` names any other similarity.
        """
        similarity = self.backend_config.get("similarity") or MongoAtlasSimilarity.COSINE
        try:
            return MongoAtlasSimilarity(similarity)
        except ValueError:
            allowed = ", ".join(s.value for s in MongoAtlasSimilarity)
            msg = f"MongoDB Atlas similarity must be one of {allowed}; got {similarity!r}."
            raise ValueError(msg) from None

    @property
    def distance_metric(self) -> str:
        """The metric a new index gets, in Langflow's names. ``get_distance_metric`` reads an existing one.

        Returns:
            ``cosine``, ``l2`` or ``inner_product``.
        """
        return self.similarity.metric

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
        name = vector["similarity"]
        return next((s.metric for s in MongoAtlasSimilarity if s.value == name), name)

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
        if self.staging_token:
            # Nothing searches a staging collection, so it gets no index: an index there would
            # only use up the tier's index quota. The collection appears on the first write.
            self._index_dimension = dimension
            return
        await self.ensure_ready()
        indexes = self._indexes()
        vector = await indexes.vector_field(for_upload=True)
        if vector is None or await indexes.is_unfinished():
            await self._ensure_data_is_here()  # else this upload would start a second copy elsewhere
            # The index may be missing while the chunks are still there. One of another size would fit none of them.
            stored = await MongoAtlasChunkReader(self._collection()).vector_size()
            if stored not in (None, dimension):
                raise MongoAtlasErrors.dimension_mismatch(self.kb_name, stored, dimension)
            # Atlas builds the index in the background. Writes work meanwhile, and a search says so.
            vector = await indexes.create(dimension, self.similarity.value)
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
        """Not used: this backend talks to Atlas through pymongo directly.

        It overrides every method that would use a LangChain store, so there is no store to build.

        Raises:
            NotImplementedError: Always.
        """
        msg = "MongoAtlasBackend has no LangChain vector store; use the backend's own methods."
        raise NotImplementedError(msg)

    async def add_documents(self, docs: list[Document]) -> int | None:
        """Embed chunks and upsert them.

        Args:
            docs: The chunks to store, without vectors.

        Returns:
            How many chunks were new.

        Raises:
            ValueError: The backend has no embedding function.
        """
        if not docs:
            return 0
        await self.ensure_ready()
        if self.embedding_function is None:
            msg = "An embedding function is required to add documents to MongoDB Atlas."
            raise ValueError(msg)
        vectors = await self.embedding_function.aembed_documents([doc.page_content for doc in docs])
        embedded = [
            IngestedDocument(id=doc.id, content=doc.page_content, metadata=doc.metadata, embedding=list(vector))
            for doc, vector in zip(docs, vectors, strict=True)
        ]
        await self.add_embedded_documents(embedded)
        return self._last_upserted

    async def _write_embedded(self, ids: list[str], docs: list[IngestedDocument]) -> None:
        """Upsert chunks that already have vectors. Called by the base class's ``add_embedded_documents``.

        Args:
            ids: The chunk ids, one per document.
            docs: The chunks, each with its embedding.

        Raises:
            BackendConfigurationError: A vector is unusable, the index can't be created, or the
                write failed for good.
        """
        MongoAtlasChunkWriter.check_vectors(docs)
        from pymongo.errors import OperationFailure

        first = await self._prepare_to_write(len(docs[0].embedding or ()))
        try:
            self._last_upserted = await MongoAtlasChunkWriter(self._collection(), self.kb_name).write(ids, docs)
        except (OperationFailure, BackendConfigurationError):
            # Atlas refused it, so don't claim chunks: on another cluster this KB would look like a moved
            # one. After a lost connection the write may still land, so the record keeps saying it has some.
            if first and self.mark_has_chunks:
                with contextlib.suppress(Exception):  # the refusal is the error to report
                    if await self._collection().find_one({}, {"_id": 1}) is None:
                        await self.mark_has_chunks(False)  # noqa: FBT003 - the callback takes only this
                        self.recorded_chunks = 0
            raise

    async def _prepare_to_write(self, dimension: int) -> bool:
        """Create the collection and index, then say on Langflow's record that the KB has chunks.

        In that order and before any chunk is written: an upload cut off later has its chunks on
        record, so an erase can't miss them, and one cut off earlier has left nothing to erase.
        Asked on every write, because another upload's rollback may have cleared the record.

        Args:
            dimension: Length of the vectors about to be written.

        Returns:
            True when the record said until now that the KB has no chunks.
        """
        await self.ensure_index(dimension)
        if self.staging_token or not self.mark_has_chunks:
            return False
        first = await self.mark_has_chunks(True)  # noqa: FBT003 - the callback takes only this
        self.recorded_chunks = self.recorded_chunks or 1
        return first

    def normalize_score(self, score: float) -> float:
        """Return Atlas's score unchanged: ``vectorSearchScore`` is already higher-is-better.

        Args:
            score: Atlas's ``vectorSearchScore`` (0 to 1 for cosine).

        Returns:
            The same score, as a float.
        """
        return float(score)

    async def similarity_search(
        self,
        query: str,
        k: int,
        *,
        filter: dict[str, Any] | None = None,  # noqa: A002 — matches the base class
        with_scores: bool = False,
    ) -> list[tuple[Document, float]]:
        """Find the chunks closest to a text query.

        Args:
            query: The text to search for. It is embedded with the KB's embedding function.
            k: How many results to return. Atlas returns at most 10,000.
            filter: An optional flat metadata filter, such as ``{"session_id": "s1"}``.
            with_scores: Return Atlas's score with each chunk instead of 0.0.

        Returns:
            ``(chunk, score)`` pairs, closest first. Empty when nothing was uploaded yet.

        Raises:
            ValueError: No embedding function, or an invalid filter.
            RuntimeError: Atlas is still building the index.
            BackendConfigurationError: The query's embedding size doesn't match the KB's.
        """
        await self.ensure_ready()
        if self.embedding_function is None:
            msg = "An embedding function is required to search MongoDB Atlas."
            raise ValueError(msg)
        MongoAtlasFilter.split(filter or {})  # reject a bad filter before the slower calls below
        try:
            vector_field = await self._indexes().queryable_vector_field()
        except IndexBuildFailedError:
            # The build failed after the upload had said it worked, so this is the first sign of it.
            if self.mark_failed and not self.staging_token:
                await self.mark_failed(INDEX_FAILED_MESSAGE, True)  # noqa: FBT003 - see BaseVectorStoreBackend
            raise
        if vector_field is None:
            await self._ensure_data_is_here()  # an empty KB, or one whose chunks are elsewhere
            return []
        if self.mark_failed and self.recorded_failure == INDEX_FAILED_MESSAGE and not self.staging_token:
            # Repaired since. A memory base has no upload page that would say so.
            await self.mark_failed(INDEX_FAILED_MESSAGE, False)  # noqa: FBT003
        if k < 1:
            return []
        k = min(k, MAX_CANDIDATES)  # Atlas returns at most 10,000 results; a larger k would be refused
        query_vector = await self.embedding_function.aembed_query(query)
        if len(query_vector) != vector_field["numDimensions"]:
            raise MongoAtlasErrors.query_dimension_mismatch(
                self.kb_name, vector_field["numDimensions"], len(query_vector)
            )
        return await MongoAtlasVectorSearcher(self._collection()).search(
            query_vector, k, filter or {}, with_scores=with_scores
        )

    async def delete_by(self, where: dict[str, Any]) -> None:
        """Delete the chunks that match a flat metadata filter.

        Used to remove one ingestion job, one session or one end user's chunks.

        Args:
            where: A flat ``{key: value}`` filter (see ``MongoAtlasFilter``). An empty filter
                deletes nothing: emptying the KB is ``delete_collection``'s job.

        Raises:
            ValueError: The filter is invalid, or a value is None.
        """
        if not where:
            return
        # In MongoDB, {"$eq": None} also matches chunks that don't have the field at all,
        # so a None value could delete most of the KB. A delete must name a real value.
        missing = [key for key, value in where.items() if value is None]
        if missing:
            msg = f"Metadata filter {missing[0]!r} needs a value to delete by, not None."
            raise ValueError(msg)
        await self.ensure_ready()
        indexed, other = MongoAtlasFilter.split(where)
        await self._collection().delete_many({**indexed, **other})

    async def count(self) -> int:
        """Count this KB's chunks.

        Returns:
            The number of chunks. 0 for a KB nothing was uploaded to, which has no collection.
        """
        await self.ensure_ready()
        return await self._collection().count_documents({})

    async def read_only_count(self) -> int | None:
        """Count this KB's chunks without creating anything.

        Returns:
            The number of chunks, or None when the collection doesn't exist.
        """
        await self.ensure_ready()
        names = await self._database().list_collection_names(filter={"name": self.collection_name})
        return await self.count() if names else None

    async def storage_size_bytes(self) -> int:
        """Report the disk this KB uses, as Atlas sees it.

        Never raises: the size is informational, so a failure only goes to the debug log.

        Returns:
            Bytes used by the chunks plus their regular indexes, or 0 when Atlas can't say.
        """
        await self.ensure_ready()
        try:
            stats = await self._database().command("collStats", self.collection_name)
        except Exception as exc:  # noqa: BLE001 — never fail a page over a size
            logger.debug("MongoDB Atlas collStats failed for KB %s: %s", self.kb_name, exc)
            return 0
        return int(stats.get("storageSize", 0)) + int(stats.get("totalIndexSize", 0))

    async def delete_collection(self) -> None:
        """Drop this KB's vector index and collection, leaving nothing behind.

        The index goes first. Atlas would drop it with the collection too, but then it keeps
        counting towards the cluster's index limit for about 20 seconds, and uploading to a
        new KB in that time can be refused.
        """
        from pymongo.errors import OperationFailure

        await self.ensure_ready()
        with contextlib.suppress(OperationFailure):  # no index yet; the drop below still cleans up
            await self._collection().drop_search_index(INDEX_NAME)
        await self._collection().drop()
        self._index_dimension = None  # a later upload must build a fresh index

    # The two readers below must be ``async def`` generators: the storage guard in langflow-base
    # only passes async generators through (anything else is refused as a synchronous operation).
    # Each runs ``_stream`` inside ``aclosing``, so closing it early closes the server cursor.
    async def iter_documents(
        self, *, batch_size: int = 5000, include_embeddings: bool = False
    ) -> AsyncIterator[list[IngestedDocument]]:
        """Stream every chunk of this KB in batches.

        Args:
            batch_size: How many chunks each yielded list holds.
            include_embeddings: Read each chunk's vector too.

        Yields:
            Lists of chunks, in ``_id`` order.
        """
        async with contextlib.aclosing(
            self._stream({}, batch_size=batch_size, include_embeddings=include_embeddings)
        ) as batches:
            async for batch in batches:
                yield batch

    async def iter_job_documents(
        self, job_id: str | None, *, batch_size: int = 5000, after_id: str | None = None
    ) -> AsyncIterator[list[IngestedDocument]]:
        """Stream one ingestion job's chunks, with vectors.

        Args:
            job_id: The job whose chunks to read, or None for every chunk.
            batch_size: How many chunks each yielded list holds.
            after_id: Resume after this chunk id, the last one a stopped copy handled.

        Yields:
            Lists of chunks, in ``_id`` order.
        """
        query: dict[str, Any] = {} if job_id is None else {f"metadata.{METADATA_KEY_JOB_ID}": str(job_id)}
        if after_id is not None:
            query["_id"] = {"$gt": after_id}
        async with contextlib.aclosing(self._stream(query, batch_size=batch_size, include_embeddings=True)) as batches:
            async for batch in batches:
                yield batch

    async def count_job(self, job_id: str) -> int:
        """Count the chunks one ingestion job wrote.

        Args:
            job_id: The ingestion job's id.

        Returns:
            The number of chunks tagged with that job.
        """
        await self.ensure_ready()
        return await self._collection().count_documents({f"metadata.{METADATA_KEY_JOB_ID}": str(job_id)})

    async def _stream(
        self, query: dict[str, Any], *, batch_size: int, include_embeddings: bool
    ) -> AsyncGenerator[list[IngestedDocument], None]:
        """Connect, then stream ``query``'s chunks with ``MongoAtlasChunkReader.stream``.

        Yields:
            Lists of chunks, in ``_id`` order.
        """
        await self.ensure_ready()
        await self._ensure_data_is_here()
        reader = MongoAtlasChunkReader(self._collection())
        async with contextlib.aclosing(
            reader.stream(query, batch_size=batch_size, include_embeddings=include_embeddings)
        ) as batches:
            async for batch in batches:
                yield batch

    def staging(self, token: str) -> MongoAtlasBackend:
        """Return the base class's staging copy of this backend, typed as this class.

        Args:
            token: The deploy's staging token.

        Returns:
            A backend that reads and writes the deploy's hidden staging collection.
        """
        return cast("MongoAtlasBackend", super().staging(token))

    async def merge_staging(self, token: str, *, limit: int | None = None) -> int:
        """Move one deploy's staged chunks into this live collection, then drop staging.

        Args:
            token: The deploy's staging token.
            limit: Move at most this many chunks per call, or None to move them all at once.

        Returns:
            How many chunks moved.

        Raises:
            ValueError: ``limit`` is less than 1.
            BackendConfigurationError: The staged chunks' dimension doesn't match the live index.
        """
        if limit is not None and limit < 1:
            msg = f"limit must be at least 1, got {limit}"
            raise ValueError(msg)
        await self.ensure_ready()
        staging = self._database()[self.staging(token).collection_name]
        return await self._merger().move_staging(staging, limit)

    async def copy_from(self, source: BaseVectorStoreBackend, *, batch_size: int = WRITE_BATCH_SIZE) -> int:
        """Copy every chunk of another KB, with its vector, into this one.

        Two paths, chosen here:

        * Same Atlas cluster and same connection string: one ``$merge`` inside Atlas, so no
          chunk passes through Langflow. This KB's user runs it, so it must be able to read
          the source database; an identical connection string guarantees that.
        * Anything else (another cluster, other credentials, another backend type): stream
          the source's chunks in ``batch_size`` batches and upsert each one. Memory holds one
          batch at a time.

        Both upsert by chunk id, so rerunning a copy that stopped halfway never duplicates.

        Args:
            source: The KB to copy from, on any backend.
            batch_size: How many chunks each batch of the streaming path holds.

        Returns:
            How many chunks were copied.

        Raises:
            BackendConfigurationError: The source's vectors don't fit this KB's index.
        """
        await self.ensure_ready()
        await source.ensure_ready()
        if isinstance(source, MongoAtlasBackend) and source._settings.uri == self._settings.uri:  # noqa: SLF001
            if source.store_location == self.store_location:
                return await self.count()  # copying a KB onto itself changes nothing
            await source._ensure_data_is_here()  # noqa: SLF001 - iter_documents does this for the other path
            source_collection = source._collection()  # noqa: SLF001 - same class
            await self._merger().merge_from(source_collection)
            return await source_collection.count_documents({})
        copied = 0
        # Every backend's iter_documents is an async generator; aclosing ends its read cursor on failure.
        reader = source.iter_documents(batch_size=batch_size, include_embeddings=True)
        batches = cast("AsyncGenerator[list[IngestedDocument], None]", reader)
        async with contextlib.aclosing(batches):
            async for batch in batches:
                await self.add_embedded_documents(batch)
                copied += len(batch)
        return copied

    async def missing_data_error(self) -> MissingDataError | None:
        """Say whether Langflow has chunks on record for this KB but its collection doesn't exist.

        That is what changing ``MONGODB_ATLAS_URI`` or ``MONGODB_ATLAS_DB_NAME`` after the KB was
        created looks like. A cluster that was moved with its data still passes, because the
        collection is there. The check is for the collection, not for chunks in it: deleting a
        KB's last chunks leaves the collection, and the record's count catches up later.

        Returns:
            The error to raise, or None. None for a deploy's staging copy too, because the record
            counts the live chunks.
        """
        if self.staging_token or not self.recorded_chunks:
            return None
        await self.ensure_ready()
        if await self._database().list_collection_names(filter={"name": self.collection_name}):
            return None
        logger.error(
            "KB %s records %s chunks but its MongoDB collection %s doesn't exist",
            self.kb_name,
            self.recorded_chunks,
            self.collection_name,
        )
        return MongoAtlasErrors.data_missing()

    async def _ensure_data_is_here(self) -> None:
        """Refuse a search, read or upload that would treat a KB on another cluster as an empty one.

        Raises:
            BackendConfigurationError: See ``missing_data_error``.
        """
        if error := await self.missing_data_error():
            raise error

    def _merger(self) -> MongoAtlasMerger:
        """Return a merger into this KB's live collection. Call ``ensure_ready`` first."""
        return MongoAtlasMerger(self._settings.db_name, self.collection_name, self._prepare_to_write)

    async def get_documents_by_ids(self, ids: list[str]) -> list[Document]:
        """Read chunks by id. Ingestion uses this to skip chunks it already stored.

        Args:
            ids: The chunk ids to look for.

        Returns:
            The chunks that exist, without vectors.
        """
        if not ids:
            return []
        await self.ensure_ready()
        return await MongoAtlasChunkReader(self._collection()).by_ids(ids)

    async def test_connection(self) -> TestConnectionResult:
        """Check the settings, and that Langflow can reach the cluster and read the database.

        Creating a KB runs this, so a similarity Atlas doesn't have is refused before the first upload.

        Never raises: every failure becomes a result with a plain-words message.

        Returns:
            ``ok=True`` on success. On failure, ``ok=False`` with a message from
            ``MongoAtlasErrors`` and the exception type in ``details``.
        """
        try:
            _ = self.similarity  # raises for a name Atlas doesn't have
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
