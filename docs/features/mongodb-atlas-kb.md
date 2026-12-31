# MongoDB Atlas as a knowledge base provider

MongoDB Atlas Vector Search is a remote provider for knowledge bases and memory
bases, next to OpenSearch and Postgres pgvector. The backend is
`lfx/base/knowledge_bases/backends/mongodb.py` (`MongoAtlasBackend`). It talks to
Atlas through `pymongo`'s `AsyncMongoClient` directly and does not build a
LangChain vector store.

This note records how the backend works, the decisions behind it, and its limits.
The UI provider card is not part of this change. Until it ships, a server that has
another default provider needs the API to create an Atlas knowledge base.

## Code layout

The module has one class per job. `MongoAtlasBackend` is a facade: it keeps the
interface every knowledge base backend has and hands each job to a helper class.
Every class name starts with `MongoAtlas`, so it can't be mixed up with any future
MongoDB code that is not about knowledge bases.

| Class | Job |
|---|---|
| `MongoAtlasBackend` | The facade Langflow calls. Registered for `BackendType.MONGODB` |
| `MongoAtlasSettings` | The connection string and database name, read once per backend |
| `MongoAtlasSettingsReader` | Reads the settings from Langflow variables and the server environment |
| `MongoAtlasUriPolicy` | The safety checks on a connection string (scheme, server-only options, allow list, SSRF) |
| `MongoAtlasConnection` | Owns the `pymongo` client |
| `MongoAtlasIndexManager` | Creates and inspects the knowledge base's vector search index |
| `MongoAtlasChunkWriter` | Upserts embedded chunks in batches |
| `MongoAtlasChunkReader` | Reads chunks by id, or streams them in `_id` order |
| `MongoAtlasVectorSearcher` | Runs `$vectorSearch` |
| `MongoAtlasFilter` | Turns a flat metadata filter into safe MongoDB queries |
| `MongoAtlasMerger` | Moves chunks between collections inside Atlas with `$merge` |
| `MongoAtlasErrors` | Words every failure for the user. Raw errors go to the server log only |

`MongoDBBackend` stays as an alias of `MongoAtlasBackend`, because Langflow
exported that name while the backend was a stub. Langflow finds the backend by
its type string `mongodb`, never by class name, so saved knowledge bases are
unaffected by the name.

## Configuration

The backend never stores a connection string. It reads the user's Langflow
variables first. It falls back to the server environment only for the two
default names, `MONGODB_ATLAS_URI` and `MONGODB_ATLAS_DB_NAME`, which belong to
the operator. A custom name in `backend_config` must be a Langflow variable: the
backend never reads a user-chosen name from the environment, because that would
let a user read any server secret by naming it.

`MONGODB_ATLAS_URI` is on the reserved list in `lfx/utils/env_var_security.py`,
so a flow field can't read it through the generic environment fallback. The
backend reads it directly, the same way the Postgres backend reads
`PGVECTOR_CONNECTION_STRING`.

| `backend_config` key | Default | Meaning |
|---|---|---|
| `uri_variable` | `MONGODB_ATLAS_URI` | Name of the variable that holds the `mongodb+srv://` or `mongodb://` connection string |
| `db_name_variable` | `MONGODB_ATLAS_DB_NAME` | Name of the variable that holds the database name. When the variable is unset, the database is `langflow` |
| `similarity` | `cosine` | Vector metric: `cosine`, `euclidean` or `dotProduct` |
| `collection_name` | owner-scoped | Superuser only. Points a knowledge base at an existing collection |

Before it connects, the backend checks the connection string:

* The scheme is `mongodb` or `mongodb+srv`.
* A connection string from a user's variable can't set TLS options that read a
  local file (`tlsCAFile`, `tlsCertificateKeyFile` and similar), or sign in with
  `MONGODB-AWS` or `MONGODB-OIDC`, which use the server's own cloud identity. Only
  the operator's environment variable may use them.
* Every host the connection string lists, not just the first, must be named in
  `LANGFLOW_KB_ALLOWED_HOSTS` when the string comes from a user's variable.
* Every host, after SRV resolution, passes the connector SSRF check.

These checks cover the hosts in the connection string only. The MongoDB driver also connects
to the other replica set members that those hosts name, without a check. So list a host in
`LANGFLOW_KB_ALLOWED_HOSTS` only if you trust whoever runs it.

The client waits at most 5 seconds to find a server and at most 2 minutes for any
reply, so a stalled connection can't hang a search or an upload. A `$merge`,
which answers only when a whole knowledge base has moved, gets 30 minutes.
The first two are defaults: when the connection string sets
`serverSelectionTimeoutMS` or `socketTimeoutMS`, its value wins
(`MongoAtlasConnection.default_timeouts`). pymongo would otherwise let Langflow's
keyword argument override the URI.

Errors that reach the UI or API never contain the connection string, and Test
Connection doesn't echo the database name. Atlas's own error text is written to
the server log only. A failed write is reduced to its error codes before it is
logged or passed on, because pymongo's write errors quote the chunks they were
writing.

### Default provider and production startup

A new knowledge base or memory base that names no provider goes to pgvector when
`PGVECTOR_CONNECTION_STRING` is set, else to OpenSearch when `OPENSEARCH_URL` is
set, else to MongoDB Atlas when `MONGODB_ATLAS_URI` is set, else to local SQLite.

The production startup check needs that default provider to be reachable, so a
server with only MongoDB Atlas set up starts. The check reads the environment
only: a connection string stored just as a Langflow variable doesn't count, the
same as for OpenSearch.

The UI follows the same default, so on a server with only Atlas the knowledge
base window, the memory base window and the canvas picker select it. With another
default they show Atlas as coming soon, so create Atlas knowledge bases through the
API there.

## Storage layout

Each knowledge base and memory base gets its own collection, named `lf_`
followed by 24 hexadecimal characters derived from the owner and the name, the
same naming as OpenSearch indexes and pgvector tables. A chunk is one document:

```json
{"_id": "<chunk id>", "text": "...", "embedding": [0.1, ...], "metadata": {"job_id": "...", "...": "..."}}
```

Each collection has one Atlas Vector Search index, `lf_vector_index`. It indexes
`embedding` with the configured similarity and adds filter fields for
`metadata.job_id`, `metadata.session_id`, `metadata.end_user_id` and
`metadata.flow_id`, which memory base retrieval filters on. The same four
fields also get ordinary indexes, so counting or deleting one ingestion job's or
one session's chunks doesn't scan the whole collection.

## Lifecycle

```mermaid
sequenceDiagram
  participant U as User
  participant L as Langflow
  participant A as Atlas
  U->>L: Create KB (backend_type mongodb)
  L->>A: ping (test_connection)
  Note over A: nothing created yet
  U->>L: Upload a file
  L->>A: create collection + vector index (width of the first vector)
  L->>A: bulk upsert chunks by _id
  U->>L: Search
  L->>A: $vectorSearch (+ $match for other filters)
  U->>L: Delete KB
  L->>A: drop collection (drops its index too)
```

* **Index on first upload.** The index is built when the first chunks arrive,
  because the vector width is known only then. This matches OpenSearch and
  pgvector. Creating a knowledge base only checks the connection. When two first
  uploads race, both try to create the index; the one that loses uses the
  winner's index instead of failing.
* **Index build lag.** Atlas builds a search index asynchronously. The first
  upload doesn't wait for it, because it holds the knowledge base's storage lock and
  other calls give up on that after 30 seconds. A search that arrives before the index
  is ready gets a "still indexing" error instead of empty results.
* **Failed index.** Atlas can fail to build an index after the upload has finished.
  The next search or upload says so and marks the knowledge base as failed. To repair
  it, delete the index `lf_vector_index` of its collection in Atlas and upload any file
  on the Knowledge page: the new index covers the earlier files too.
* **Quick recreate.** Atlas forgets a deleted collection's search index in the
  background. When a knowledge base is deleted and recreated under the same name
  within that window, the old index shows up on the new collection. The first
  upload removes it and waits until it's gone, for at most 20 seconds, before it
  builds the new index. The fix is on the upload rather than the delete because
  Atlas lists no index while the collection is gone, so a delete has nothing to
  wait for.
* **Rights.** The database user needs the built-in `readWrite` role on the whole
  database. It includes the `createSearchIndexes` action; a `readWrite` grant
  scoped to single collections is not enough for search indexes.
* **Writes** are unordered bulk upserts keyed by chunk id, in batches of 500. A
  retry or a re-ingest overwrites instead of duplicating. Permanent errors (out of
  disk, a chunk over 16 MB, missing write rights) raise
  `BackendConfigurationError`, which the ingestion helper does not retry.
* **Unusable vectors.** A batch with an all-zero, NaN or infinite vector fails
  before anything is written, because search could never rank that chunk. This
  usually means the embedding model or provider is broken.
* **Search** uses `$vectorSearch` with `numCandidates` set to 20 times the result
  count, up to 10,000. Filters on the four indexed fields go into the search
  stage. Other metadata filters go into a `$match` after it. A Top K over 10,000,
  Atlas's maximum, is capped at 10,000.
* **Plain MongoDB.** A MongoDB server without Atlas Search (not Atlas or Atlas
  Local) answers search index commands with code 31082. The first upload or
  search then says the server doesn't support Atlas Vector Search, instead of
  the index-limit message.
* **Connection moved.** Langflow's record keeps each KB's chunk count. If the
  record has chunks but the connected database has no collection for the KB,
  search, chunk listing, uploads and deletes by session, job or end user fail with a message to check
  `MONGODB_ATLAS_URI` and `MONGODB_ATLAS_DB_NAME`. The check looks for the
  collection, not for chunks in it, so a KB whose last chunks were deleted
  (an end user's erase) keeps working until the record's count catches up. Without the check, changing either variable after
  creating KBs would make them look empty, and the next upload would start a
  second copy on the new cluster. A cluster that was moved with its data still
  works, because the chunks are there. The storage runtime sets the count on
  every backend it builds (`recorded_chunks`), and the first upload saves a count
  before it writes any chunk, so one that is cut off still counts. A deploy's staging copy is not
  checked, since it starts empty. Every delete asks the same
  question first, in `check_data_is_here` (`knowledge_base_storage/runtime.py`).
  An account erase fails and stays open until the collection is reachable
  again, and an admin's cleanup retry is refused unless it sets `data_is_gone`.
  A delete interrupted after it dropped the collection looks the same, so finish
  that one with the retry and `data_is_gone` too.
  Deleting a whole KB, its memory base, flow or project goes through, so a KB whose
  old cluster is gone can be removed, and the server log names the collection left behind.
* **Embedding model.** Each KB stores its embedding model on its record, and
  upload and search always use that model, so the app can't mix two models in
  one KB. A provider that changes the model behind the same name, such as a new
  `nomic-embed-text:latest`, can't be detected: pin a model version if that matters.
* **Index deleted by hand.** If someone deletes the index in the Atlas UI, search
  reports that the index is missing and the next upload rebuilds it.

## Copying chunks

Three operations move chunks, and each picks the cheapest safe path.

| Operation | Same connection string | Anything else |
|---|---|---|
| Deploy (`staging` and `merge_staging`) | `$merge` inside Atlas from a hidden staging collection | Not applicable: staging is always on the target's cluster |
| `copy_from(source)` | `$merge` inside Atlas, across databases if needed | Stream `iter_documents` in batches and upsert each one |
| `relocate-kb` | Skipped when the source and target are the same store | Batched copy through Langflow, with count checks |

`$merge` runs as the target's database user, which must be able to read the
source database. Only an identical connection string guarantees that, so the same
host with other credentials takes the streamed path. Every path upserts by chunk
id, so a rerun after a failure never duplicates chunks.

Staging collections get no search index, because nothing searches them and an
index there would use up the cluster's index quota.

## Tier limits

Atlas limits the number of search indexes per cluster on its shared tiers, and
each knowledge base uses one. Langflow does not hard-code those limits and shows
no warning ahead of time. When Atlas refuses an index, the upload fails and the
server log has Atlas's message. The user's message says the limit is the likely
cause, notes that search indexes created outside Langflow count too, and
suggests deleting an unused knowledge base or search index, or using a larger
tier.
Choosing a tier that fits the number of knowledge bases is up to whoever runs the
cluster.

Deleting a knowledge base drops its search index first, then its collection. An index
that goes with its collection counts towards the limit for about 20 more seconds, and
an upload in that window is refused at the limit. Dropped first, the index frees its
slot within the time it takes to recreate the knowledge base. A free cluster can also
hold search indexes from other databases, such as the vector index that Atlas's
sample movie data (`sample_mflix`) can add, so the limit can be reached with
fewer Langflow knowledge bases than the tier allows. Langflow lists only the
knowledge bases recorded in its own database, so those indexes don't appear in
the app.

## Deploys and migration

* The deploy packager keeps `uri_variable`, `db_name_variable`, `similarity` and
  `collection_name`. Anything else, an inline connection string above all, is
  dropped, and strict packaging refuses it.
* The instance migration lists `MONGODB_ATLAS_URI` and `MONGODB_ATLAS_DB_NAME`
  and asks the admin to set them on the new instance. It never prints their values.
  Custom variable names are Langflow variables, which move with the database.
* `relocate-kb --to mongodb` maps metrics as `cosine` to `cosine`, `l2` to
  `euclidean` and `inner_product` to `dotProduct`. When a move would change
  rankings, the refusal names the `similarity` that keeps the source's metric.

## Testing

The integration tests run against a real Atlas Local container
(`mongodb/mongodb-atlas-local`) and skip without one:

| Variable | Used by |
|---|---|
| `LANGFLOW_TEST_MONGODB_ATLAS_URI` | Every live test |
| `LANGFLOW_TEST_MONGODB_ATLAS_URI_2` | Cross-cluster copy tests (a second container) |
| `LANGFLOW_RUN_PGVECTOR_INTEGRATION_TESTS`, `PGVECTOR_CONNECTION_STRING` | The SQLite to MongoDB to Postgres relocation test |

Atlas Local needs `directConnection=true` in its connection string.

Test files:

* `src/backend/tests/unit/base/knowledge_bases/test_mongodb_backend.py`: the backend.
* `src/backend/tests/unit/test_mongodb_kb_api.py`: create, ingest, search and delete through the API.
* `src/backend/tests/unit/base/knowledge_bases/test_relocation_mongodb.py`: relocate-kb.

## Not included

* The UI provider card: DB Providers still shows MongoDB Atlas as coming soon.
* The EE control plane and `langflow_ctl` allow lists, which live in their own repositories.
* A CI job with an Atlas Local service. Until one exists, the live tests run only
  where `LANGFLOW_TEST_MONGODB_ATLAS_URI` is set.
