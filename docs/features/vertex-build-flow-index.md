# Vertex build flow-scoped read index

## What changed

The `vertex_build` table carries a composite index on `(flow_id, id, timestamp)`,
named `ix_vertex_build_flow_id_id_timestamp`.

With `flow_id` first, the index lets the planner narrow both queries to one
flow's rows instead of scanning the table. The plan tests assert this on the
seeded data, but the choice belongs to the planner and can differ, for example
on very small tables or with stale statistics. `id` second lets the flow-scoped
read group by vertex id in index order and look up each vertex's newest row, and
lets the per-vertex trim read one vertex's builds directly. The flow-scoped read
still sorts its small result by `timestamp` across vertex ids. For the
per-vertex trim, PostgreSQL typically handles the `build_id` tie-break with an
incremental sort and SQLite sorts the last term of the ordering. Both are
planner choices, not guarantees.

Before this change the table carried only its primary key on `build_id` and
`ix_vertex_build_job_id` on `job_id`. Neither `flow_id` nor `id` was indexed.

`VertexBuildTable.__table_args__` declares the index and the migration
`b3e7d1f5a9c2` creates it, so the ORM metadata and the migrated schema agree.
`alembic check` reports no difference between them.

## Queries the index serves

`TelemetryWriterService._run_retention_pass` in
`services/telemetry_writer/service.py` is the main caller. `telemetry_writer_enabled`
defaults to `True`, and `lfx/graph/utils.py` returns right after
`_try_enqueue_via_telemetry_writer` hands a build to the writer, so the writer's
retention sweep trims the builds. For each flow that received builds since the
last sweep, the pass runs one `SELECT DISTINCT` for the flow's vertex ids, then
one per-vertex trim per vertex. Each trim deletes a vertex's builds beyond
`max_vertex_builds_per_vertex`, keeping the newest rows for one `(flow_id, id)`
pair ordered by `timestamp DESC, build_id DESC`. Without the index the
`SELECT DISTINCT` scans the whole table and each trim scans it twice.

`get_vertex_builds_by_flow_id` in
`services/database/models/vertex_builds/crud.py` reads one flow's build history.
It groups the flow's rows by vertex `id` to find each vertex's newest timestamp,
joins that back to the table, and orders the result by `timestamp`. Without the
index each call scans the whole table twice.

`log_vertex_build`, in the same module, is the fallback caller. It runs only when
the telemetry writer is not up. Its per-vertex trim runs on every logged build
and selects the newest rows for one `(flow_id, id)` pair in the same order.
Without the index each logged build scans the whole table twice.

The flow-scoped deletes also filter on `flow_id`, so the planner can use the
index for them:
`delete_vertex_builds_by_flow_id` in `services/database/models/vertex_builds/crud.py`,
and the `vertex_build` delete in `cascade_delete_flow` in `api/utils/flow_utils.py`.
They were not timed for this change.

## Queries the index does not serve

The global trim in `_run_retention_pass` and in `log_vertex_build` deletes builds
beyond `max_vertex_builds_to_keep` across all flows. `clean_vertex_builds` in
`services/utils.py` does the same on a schedule. Neither filters on `flow_id`, so
both sort the whole table by `timestamp` and the index does not apply to them.
Both are unaffected by this index. Their timings are the same with and without
it.

Retention correctness is tracked in #16409.

## Migration behavior

The migration `b3e7d1f5a9c2_index_vertex_build_flow_reads.py` follows the pattern
of `a1b2c9d3e4f5_index_message_history_reads.py`. It is an `EXPAND` phase migration
and its `down_revision` is `a09a699afb52`.

`upgrade()` returns early when the `vertex_build` table is absent. It reads the
table's current index names through `sa.inspect` and creates the index only when
it is missing, so running the upgrade again over an existing index does nothing.

On PostgreSQL the migration builds the index with `postgresql_concurrently=True`
inside `op.get_context().autocommit_block()`. A plain `CREATE INDEX` holds a write
lock for the whole build, and a rolling deploy leaves an old pod logging builds
while the new one migrates. `CREATE INDEX CONCURRENTLY` cannot run inside the
migration transaction, which is why the autocommit block is required.

A cancelled concurrent build leaves an index that the inspector still reports but
the planner never uses. Before creating the index, the migration queries
`pg_index` for a matching entry with `indisvalid` false and drops it
concurrently. Without that step a retry treats the dead index as present and
skips it.

On other dialects the migration calls `op.create_index` directly.

`downgrade()` mirrors `upgrade()`. It returns early when the table is absent or
the index is not present, drops the index concurrently on PostgreSQL, and drops
it directly elsewhere. It removes only the index; `vertex_build` rows survive a
downgrade and a later upgrade.

## Measurements

### Retention pass

These measurements ran on November 26, 2026, on
PostgreSQL 17.12 in a throwaway container under WSL2 (`shared_buffers=256MB`,
`work_mem=16MB`) and on SQLite 3.46.1 with the app's pragmas (`journal_mode=WAL`,
`synchronous=NORMAL`). Python is 3.14.4. Each database is a fresh one built by
`alembic upgrade head`.

The harness calls the real `_run_retention_pass` for one flow, with the writer
wired the way `test_service.py` wires it. `max_vertex_builds_to_keep` is lifted
to 10,000,000 so that the global trim deletes nothing and the per-flow work is
visible. Each statement is timed with SQLAlchemy `before_cursor_execute` and
`after_cursor_execute` listeners. Each configuration ran 15 times per state,
alternating between the migrated schema and the same table with the index
dropped. The figures are medians in milliseconds. The ratio is index dropped
divided by index present.

The seeds are:

- 3,000 rows: 8 flows, 25 vertex ids per flow, 15 builds per vertex.
- 60,000 rows: 48 flows, 25 vertex ids per flow, 50 builds per vertex, with
  about 5,864 bytes of `data`, `params` and `artifacts` JSON per row.
- 60,000 rows, small JSON: the same keys and timestamps, with about 441 bytes of
  JSON per row.

Timestamps are spread over 30 days. No pass deleted any rows: every vertex holds
at most 50 builds, the per-vertex cap. The numbers measure the cost of checking
for rows to trim. Autovacuum was off on the scratch PostgreSQL `vertex_build`
table, and `VACUUM ANALYZE` ran after each reseed.

The per-flow statements are the `SELECT DISTINCT` plus the 25 per-vertex trims,
summed per pass.

| Database | Rows | Index dropped | Index present | Ratio |
| --- | --- | ---: | ---: | ---: |
| SQLite | 3,000 | 338.13 | 17.92 | 18.87x |
| SQLite | 60,000 | 5917.46 | 22.19 | 266.64x |
| SQLite | 60,000, small JSON | 744.05 | 21.07 | 35.32x |
| PostgreSQL | 3,000 | 52.39 | 18.76 | 2.79x |
| PostgreSQL | 60,000 | 1266.99 | 19.40 | 65.30x |
| PostgreSQL | 60,000, small JSON | 544.13 | 21.48 | 25.33x |

The global trim is unaffected by the index:

| Database | Rows | Index dropped | Index present | Ratio |
| --- | --- | ---: | ---: | ---: |
| SQLite | 3,000 | 17.65 | 16.87 | 1.05x |
| SQLite | 60,000 | 406.52 | 398.83 | 1.02x |
| SQLite | 60,000, small JSON | 182.47 | 186.06 | 0.98x |
| PostgreSQL | 3,000 | 3.27 | 3.95 | 0.83x |
| PostgreSQL | 60,000 | 76.56 | 77.83 | 0.98x |
| PostgreSQL | 60,000, small JSON | 56.78 | 60.05 | 0.95x |

The whole `_run_retention_pass` call at 60,000 rows also includes the commit,
the connection checkout and the maintenance-flag read:

| Database | Rows | Index dropped | Index present | Ratio |
| --- | --- | ---: | ---: | ---: |
| SQLite | 60,000 | 6323.33 | 443.54 | 14.26x |
| SQLite | 60,000, small JSON | 967.32 | 236.60 | 4.09x |
| PostgreSQL | 60,000 | 1377.72 | 122.28 | 11.27x |
| PostgreSQL | 60,000, small JSON | 631.21 | 110.77 | 5.70x |

### Flow read and per-vertex trim, PostgreSQL

These measurements come from an earlier run, on November 18, 2026, of the code
in this change (before the rebase onto the merged head, which only changed the
migration's parent revision), the model index and migration `b3e7d1f5a9c2`. The
schema is the one
`alembic upgrade head` builds, in a throwaway PostgreSQL 17.12 container on
Ubuntu 26.04 under WSL2, with `shared_buffers=256MB`, `work_mem=16MB` and
`track_io_timing=on`. The seed is 8 flows, 25 vertex ids per flow, and
timestamps spread over 30 days.

Each query ran under `EXPLAIN (ANALYZE, BUFFERS)` 15 times per state, alternating
between the migrated schema and the same table with the index dropped. Deletes
ran inside a transaction that rolls back, so the row count stays fixed. The
figure is PostgreSQL's reported execution time, in milliseconds. The ratio is
index dropped divided by index present.

| Query | Rows | Index dropped | Index present | Ratio |
| --- | ---: | ---: | ---: | ---: |
| `get_vertex_builds_by_flow_id` | 3,000 | 1.111 | 0.477 | 2.33x |
| Per-vertex trim | 3,000 | 0.920 | 0.085 | 10.82x |
| `get_vertex_builds_by_flow_id` | 60,000 | 20.171 | 2.662 | 7.58x |
| Per-vertex trim | 60,000 | 21.612 | 0.523 | 41.32x |

### Fallback write path, PostgreSQL

The fallback write path calls `log_vertex_build` once per build at the default
3,000-row retention cap, which runs the insert, the per-vertex trim, the global
trim and the commit. It ran 150 times per state, in blocks of 10, alternating,
on PostgreSQL only.

| Measurement | Index dropped | Index present |
| --- | ---: | ---: |
| Median | 11.784 | 10.770 |
| Mean | 12.621 | 11.342 |
| 10th percentile | 10.893 | 9.906 |
| 90th percentile | 16.012 | 13.899 |

The read gain does not carry over to the whole fallback write path: the global
trim dominates each logged build, and the index does not serve it.

### Write cost of the index

`TelemetryWriterService._flush` inserts 100-row `vertex_build` batches, built
the way `lfx/graph/utils.py` builds them, on the same databases and seeds as the
retention pass. Each state ran 120 batches in blocks of 10, alternating in the
order present, dropped, dropped, present, with one discarded warm-up batch per
block. The inserted rows were removed after each block, so the table stayed at
the seeded size. The figures are in milliseconds. The ratio is the index-present
median divided by the index-dropped median.

| Database | Rows | State | Median | Mean | 10th percentile | 90th percentile | Ratio |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| SQLite | 3,000 | Index present | 10.82 | 33.16 | 6.81 | 107.46 | 1.097x |
| SQLite | 3,000 | Index dropped | 9.86 | 27.74 | 6.16 | 99.18 | |
| SQLite | 60,000 | Index present | 18.47 | 41.17 | 9.18 | 109.91 | 1.677x |
| SQLite | 60,000 | Index dropped | 11.01 | 26.91 | 6.48 | 85.47 | |
| PostgreSQL | 3,000 | Index present | 27.11 | 27.56 | 23.32 | 31.93 | 1.056x |
| PostgreSQL | 3,000 | Index dropped | 25.67 | 26.10 | 20.35 | 31.13 | |
| PostgreSQL | 60,000 | Index present | 34.91 | 42.85 | 26.27 | 71.96 | 1.081x |
| PostgreSQL | 60,000 | Index dropped | 32.30 | 35.76 | 25.44 | 51.85 | |

SQLite batch times are bimodal: most batches take about 6 to 20 ms and some take
about 80 to 130 ms. The cause of the slow batches is unconfirmed. At 60,000
rows on SQLite, 29 of 120 batches with the index and 18 of 120 without it took
more than 50 ms. Counting only the batches at or under 50 ms, the medians are
12.93 ms with the index and 10.14 ms without it, a ratio of 1.275x, against
1.677x for all batches.

On SQLite at 60,000 rows the index adds a few milliseconds to each 100-row
flush, and the retention sweep saves far more than that on each pass. On
PostgreSQL the difference is within noise.

These are single-client measurements on one machine with both datasets resident
in cache. They are not a production guarantee.

## Verification

```bash
uv run --no-sync pytest \
  src/backend/tests/unit/alembic/ \
  src/backend/tests/unit/services/database/test_vertex_builds.py \
  src/backend/tests/unit/services/database/test_vertex_builds_flow_reads.py
```

Setting `LANGFLOW_TEST_DATABASE_URI` to a PostgreSQL 17 instance activates the
parametrized `db_url` fixture's postgres cases.

`src/backend/tests/unit/alembic/test_vertex_build_flow_index_migration.py`
covers the index on both backends: the ORM metadata declares it with the right
columns, the upgrade creates it, a second upgrade over the existing index does
nothing, a downgrade removes it, and `vertex_build` rows survive both
directions. A PostgreSQL-only test interrupts a concurrent build, leaves an
invalid index, and asserts that the next upgrade replaces it with a valid one.

`src/backend/tests/unit/alembic/test_vertex_build_flow_index_plans.py` captures
the SQL that the real functions issue and asserts that the query plans use the
index, on SQLite and PostgreSQL.

`src/backend/tests/unit/services/database/test_vertex_builds_flow_reads.py`
covers the read contract: `get_vertex_builds_by_flow_id` returns the newest
build per vertex in timestamp order, keeps two flows that share vertex ids
apart, and excludes flows owned by another user.
