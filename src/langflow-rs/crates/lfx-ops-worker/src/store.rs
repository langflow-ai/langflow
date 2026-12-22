use std::collections::{HashMap, HashSet};
use std::env;
use std::future::Future;
use std::time::{Duration, Instant};

use lfwriter::bindings::{self, BindingError, Input};
use lfwriter::{ApplyOptions, GraphState, ReplayOptions};
use rustix::time::{ClockId, clock_gettime};
use serde::{Deserialize, Serialize};
use serde_json::value::RawValue;
use serde_json::{Value, json};
use tokio_postgres::types::{ToSql, Type};
use tokio_postgres::{Client, NoTls, Transaction};
use uuid::Uuid;

use crate::protocol::{Outcome, Request};
use crate::{Result, Settings};

const EMPTY_GRAPH: &str = r#"{"nodes":[],"edges":[]}"#;
const LOCK: &str = "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))";

// The GIN index on request_ids (jsonb_path_ops) answers the jsonpath OR of all of
// the group's request IDs in one index scan (`retry_path`).
const HEAD_AND_RETRIES: &str = "
    SELECT f.locked, f.history_paused, f.latest_revision,
           (SELECT coalesce(max(end_revision), 0) FROM flow_operation WHERE flow_id = f.id) AS head,
           EXISTS (SELECT 1 FROM flow_version
                     WHERE flow_id = f.id AND operation_revision = 0 AND version_number IS NULL
                       AND graph_hash IS NOT NULL AND view_only = false) AS has_anchor,
           (SELECT json_agg(json_build_object('s', start_revision, 'ops', ops)
                            ORDER BY start_revision)::text
              FROM flow_operation
             WHERE flow_id = f.id AND request_ids @@ $2::jsonpath) AS retries,
           f.user_id
      FROM flow f WHERE f.id = $1";

const FLOW_DATA: &str = "SELECT data::text, current_revision FROM flow WHERE id = $1";

const ROWS_BETWEEN: &str = "
    SELECT start_revision, end_revision, ops::text FROM flow_operation
     WHERE flow_id = $1 AND end_revision > $2 AND start_revision <= $3
     ORDER BY start_revision";

const INSERT_ROWS: &str = "
    INSERT INTO flow_operation (id, flow_id, start_revision, end_revision, ops, actor_user_ids,
                                request_ids, created_at)
    SELECT rows.id, $1, rows.start_revision, rows.end_revision, rows.ops::json,
           jsonb_build_array(rows.actor_user_id), jsonb_build_array(rows.request_id), statement_timestamp()
      FROM unnest($2::uuid[], $3::bigint[], $4::bigint[], $5::text[], $6::uuid[], $7::text[])
        AS rows(id, start_revision, end_revision, ops, actor_user_id, request_id)";

const INSERT_ANCHOR: &str = "
    INSERT INTO flow_version (id, flow_id, user_id, data, version_number, operation_revision,
                              graph_hash, retained, view_only, created_at)
    VALUES ($1, $2, $3, $4::json, NULL, $5, $6, false, false, clock_timestamp())";

const RESUME_HISTORY: &str = "
    UPDATE flow SET latest_revision = $2, current_revision = $2, history_paused = false WHERE id = $1";

const CLAIM_CHECKPOINT: &str = "SELECT pg_try_advisory_xact_lock(hashtextextended($1, 0))";

// The newest system checkpoint's revision and its age in seconds (NULL without one).
const LAST_CHECKPOINT: &str = "
    SELECT c.operation_revision, extract(epoch FROM clock_timestamp() - c.created_at)::float8
      FROM flow f
      LEFT JOIN LATERAL (
          SELECT v.operation_revision, v.created_at FROM flow_version v
           WHERE v.flow_id = f.id AND v.version_number IS NULL AND v.graph_hash IS NOT NULL
             AND v.operation_revision IS NOT NULL
           ORDER BY v.operation_revision DESC, v.created_at DESC LIMIT 1
      ) AS c ON true
     WHERE f.id = $1";

const CHECKPOINT_FLOW: &str = "
    UPDATE flow SET data = $2::json, current_revision = $3, latest_revision = greatest(latest_revision, $3)
     WHERE id = $1 AND current_revision < $3";

const INSERT_CHECKPOINT: &str = "
    INSERT INTO flow_version (id, flow_id, user_id, data, version_number, operation_revision,
                              graph_hash, retained, view_only, created_at)
    SELECT $1, f.id, f.user_id, $3::json, NULL, $4, $5, false, false, clock_timestamp()
      FROM flow f
     WHERE f.id = $2 AND f.current_revision >= $4
       AND EXISTS (SELECT 1 FROM flow_operation WHERE flow_id = $2)
       AND NOT EXISTS (SELECT 1 FROM flow_version v
                        WHERE v.flow_id = $2 AND v.operation_revision = $4
                          AND v.version_number IS NULL AND v.graph_hash IS NOT NULL)";

// The snapshot is sent and parsed once. RETURNING passes the updated row to the
// INSERT because a data-modifying CTE reads the same snapshot as its caller.
const ATOMIC_CHECKPOINT: &str = "
    WITH snapshot AS MATERIALIZED (SELECT $2::json AS data),
    eligible AS (
        SELECT f.id, f.user_id, f.current_revision
          FROM flow f
         WHERE f.id = $1
           AND EXISTS (SELECT 1 FROM flow_operation WHERE flow_id = $1)
           AND NOT EXISTS (
               SELECT 1 FROM flow_version v
                WHERE v.flow_id = $1 AND v.operation_revision = $3
                  AND v.version_number IS NULL AND v.graph_hash IS NOT NULL
           )
    ), moved AS (
        UPDATE flow f SET data = snapshot.data, current_revision = $3,
                          latest_revision = greatest(f.latest_revision, $3)
          FROM snapshot, eligible
         WHERE f.id = eligible.id AND f.current_revision < $3
         RETURNING f.id, f.user_id
    )
    INSERT INTO flow_version (id, flow_id, user_id, data, version_number, operation_revision,
                              graph_hash, retained, view_only, created_at)
    SELECT $4, target.id, target.user_id, snapshot.data, NULL, $3, $5, false, false, clock_timestamp()
      FROM snapshot CROSS JOIN (
          SELECT id, user_id FROM moved
          UNION ALL
          SELECT id, user_id FROM eligible WHERE current_revision >= $3
      ) AS target";

const RETAINED_RANGE: &str =
    "SELECT min(start_revision), max(end_revision) FROM flow_operation WHERE flow_id = $1";

const COMPACTION_CUT: &str = "
    SELECT v.id, v.operation_revision, v.graph_hash, o.start_revision
      FROM flow_version v
      JOIN flow_operation o ON o.flow_id = v.flow_id AND o.end_revision = v.operation_revision
      JOIN flow f ON f.id = v.flow_id
     WHERE v.flow_id = $1 AND f.user_id IS NOT NULL
       AND v.version_number IS NULL AND v.graph_hash IS NOT NULL
       AND v.operation_revision <= $2
       AND v.operation_revision > (SELECT min(end_revision) FROM flow_operation WHERE flow_id = $1)
     ORDER BY v.operation_revision DESC
     LIMIT 1";

const COMPACT_ROWS: &str = "
    DELETE FROM flow_operation
     WHERE flow_id = $1 AND end_revision < $2
       AND EXISTS (SELECT 1 FROM flow_operation WHERE flow_id = $1 AND end_revision = $3
                     AND start_revision = $2)
       AND EXISTS (SELECT 1 FROM flow_version WHERE id = $4 AND flow_id = $1)";

const COMPACT_CHECKPOINTS: &str = "
    DELETE FROM flow_version
     WHERE flow_id = $1 AND version_number IS NULL AND operation_revision < $2 AND retained = false";

#[derive(Debug, Deserialize)]
struct ReadEnvelope {
    batches: Vec<ReadBatch>,
}

#[derive(Debug, Deserialize)]
struct ReadBatch {
    request_id: Option<String>,
    body_sha256: Option<String>,
    operations: Vec<Operation<Box<RawValue>>>,
}

#[derive(Debug, Deserialize, Serialize)]
struct Operation<T> {
    revision: i64,
    operation: T,
}

#[derive(Debug, Deserialize)]
struct RetryRow {
    #[serde(rename = "s")]
    start: i64,
    ops: ReadEnvelope,
}

#[derive(Debug)]
struct Retry {
    hash: Option<String>,
    start: i64,
    end: i64,
}

#[derive(Debug, Serialize)]
struct WriteEnvelope<'a> {
    version: u8,
    batches: [WriteBatch<'a>; 1],
}

#[derive(Debug, Serialize)]
struct WriteBatch<'a> {
    request_id: &'a str,
    actor_user_id: Uuid,
    body_sha256: &'a str,
    operations: Vec<Operation<Box<RawValue>>>,
}

#[derive(Debug)]
struct WriteRow<'a> {
    id: Uuid,
    start_revision: i64,
    end_revision: i64,
    ops: WriteEnvelope<'a>,
    actor_user_id: Uuid,
    request_id: &'a str,
}

impl<'a> WriteRow<'a> {
    fn new(request: &'a Request, hash: &'a str, operations: Vec<Operation<Box<RawValue>>>) -> Self {
        Self {
            id: Uuid::new_v4(),
            start_revision: operations[0].revision,
            end_revision: operations[operations.len() - 1].revision,
            ops: WriteEnvelope {
                version: 1,
                batches: [WriteBatch {
                    request_id: &request.request_id,
                    actor_user_id: request.actor_id,
                    body_sha256: hash,
                    operations,
                }],
            },
            actor_user_id: request.actor_id,
            request_id: &request.request_id,
        }
    }
}

struct Cached {
    flow_id: Uuid,
    revision: i64,
    last_checkpoint: i64,
    // When last_checkpoint was written; None when not known.
    last_checkpoint_at: Option<Instant>,
    graph: GraphState,
}

pub(crate) struct Committed {
    pub outcomes: Vec<Outcome>,
    pub written: Option<i64>,
}

#[derive(Debug, Default, Serialize)]
pub(crate) struct WritePhases {
    // BEGIN, the flow lock and the head and retry read: one round trip.
    begin_lock_head_ms: f64,
    load_replay_ms: f64,
    engine_decode_ms: f64,
    engine_decode_cpu_ms: f64,
    engine_apply_ms: f64,
    engine_apply_cpu_ms: f64,
    encode_rows_ms: f64,
    anchor_ms: f64,
    // The insert and COMMIT: one round trip.
    append_commit_ms: f64,
    rollback_ms: f64,
    #[serde(skip_serializing_if = "Option::is_none")]
    begin_lock_head_cpu_ms: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    load_replay_cpu_ms: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    encode_rows_cpu_ms: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    anchor_cpu_ms: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    append_commit_cpu_ms: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    rollback_cpu_ms: Option<f64>,
}

fn thread_cpu() -> Duration {
    Duration::try_from(clock_gettime(ClockId::ThreadCPUTime)).unwrap_or_default()
}

struct PhaseStart {
    wall: Option<Instant>,
    cpu: Option<Duration>,
}

struct PhaseTiming {
    wall_ms: f64,
    cpu_ms: Option<f64>,
}

impl PhaseStart {
    fn new(trace: bool, trace_cpu: bool) -> Self {
        Self {
            wall: trace.then(Instant::now),
            cpu: trace_cpu.then(crate::process_cpu),
        }
    }

    fn finish(self) -> PhaseTiming {
        PhaseTiming {
            wall_ms: elapsed_ms(self.wall),
            cpu_ms: self
                .cpu
                .map(|start| crate::ms(crate::process_cpu().saturating_sub(start))),
        }
    }
}

async fn timed<T>(
    trace: bool,
    trace_cpu: bool,
    future: impl Future<Output = T>,
) -> (T, PhaseTiming) {
    let start = PhaseStart::new(trace, trace_cpu);
    let result = future.await;
    (result, start.finish())
}

fn elapsed_ms(start: Option<Instant>) -> f64 {
    start.map_or(0.0, |start| crate::ms(start.elapsed()))
}

fn elapsed_cpu_ms(start: Option<Duration>) -> f64 {
    start.map_or(0.0, |start| crate::ms(thread_cpu().saturating_sub(start)))
}

async fn rollback(
    db: &Client,
    phases: &mut Option<&mut WritePhases>,
    trace_cpu: bool,
) -> Result<()> {
    let (result, timing) = timed(phases.is_some(), trace_cpu, db.batch_execute("ROLLBACK")).await;
    if let Some(phases) = phases {
        phases.rollback_ms = timing.wall_ms;
        phases.rollback_cpu_ms = timing.cpu_ms;
    }
    result?;
    Ok(())
}

pub(crate) struct Worker {
    db: Client,
    cached: Option<Cached>,
}

impl Worker {
    pub async fn connect() -> Result<Self> {
        let url = env::var("LANGFLOW_DATABASE_URL")?;
        let url = url
            .strip_prefix("postgresql+psycopg:")
            .or_else(|| url.strip_prefix("postgresql+asyncpg:"))
            .map_or(url.clone(), |suffix| format!("postgresql:{suffix}"));
        let (db, connection) = tokio_postgres::connect(&url, NoTls)
            .await
            .map_err(|_| "could not connect to the worker database")?;
        tokio::spawn(async move {
            // The next use of the client detects a closed connection and exits.
            let _ = connection.await;
        });
        Ok(Self { db, cached: None })
    }

    pub fn reset(&mut self) {
        self.cached = None;
    }

    /// Apply a group in one transaction with two round trips in the common case: BEGIN,
    /// the flow lock and the head and retry read, then the insert and COMMIT. An error
    /// ends the worker; the transaction is rolled back first.
    pub async fn apply(
        &mut self,
        requests: &[Request],
        settings: &Settings,
        phases: Option<&mut WritePhases>,
    ) -> Result<Committed> {
        let result = self.apply_in_transaction(requests, settings, phases).await;
        if result.is_err() {
            self.cached = None;
            let _ = self.db.batch_execute("ROLLBACK").await;
        }
        result
    }

    async fn apply_in_transaction(
        &mut self,
        requests: &[Request],
        settings: &Settings,
        mut phases: Option<&mut WritePhases>,
    ) -> Result<Committed> {
        let trace = phases.is_some();
        let trace_cpu = trace && settings.trace_cpu_phases;
        let flow_id = requests[0].flow_id;
        let request_ids = requests
            .iter()
            .map(|request| request.request_id.as_str())
            .collect::<HashSet<_>>()
            .into_iter()
            .collect::<Vec<_>>();
        let db = &self.db;
        let key = lock_key(flow_id);
        let retry_path = retry_path(&request_ids)?;
        let lock_params: [(&(dyn ToSql + Sync), Type); 1] = [(&key, Type::TEXT)];
        let head_params: [(&(dyn ToSql + Sync), Type); 2] =
            [(&flow_id, Type::UUID), (&retry_path, Type::TEXT)];
        // tokio-postgres sends requests in first-poll order and does not wait between them.
        // The lock and the read are separate statements, so under READ COMMITTED the read
        // takes its snapshot after the lock is granted and sees every group committed before.
        let ((begun, locked, header), begin_lock_head) = timed(trace, trace_cpu, async {
            tokio::join!(
                biased;
                db.batch_execute("BEGIN"),
                db.query_typed_one(LOCK, &lock_params),
                db.query_typed_opt(HEAD_AND_RETRIES, &head_params),
            )
        })
        .await;
        begun?;
        locked?;
        let header = header?;
        if let Some(phases) = phases.as_mut() {
            phases.begin_lock_head_ms = begin_lock_head.wall_ms;
            phases.begin_lock_head_cpu_ms = begin_lock_head.cpu_ms;
        }
        let Some(header) = header else {
            self.cached = None;
            rollback(&self.db, &mut phases, trace_cpu).await?;
            return Ok(refuse_all(
                requests,
                Outcome {
                    status: 404,
                    body: json!({"code":"FLOW_NOT_FOUND","message":"Flow not found"}),
                },
            ));
        };
        if header.try_get::<_, Option<bool>>(0)?.unwrap_or(false) {
            self.cached = None;
            rollback(&self.db, &mut phases, trace_cpu).await?;
            return Ok(refuse_all(
                requests,
                Outcome {
                    status: 423,
                    body: json!("Flow is locked. Unlock it before making changes."),
                },
            ));
        }
        let paused: bool = header.try_get(1)?;
        let latest: i64 = header.try_get(2)?;
        let mut head: i64 = header.try_get(3)?;
        let has_anchor: bool = header.try_get(4)?;
        let retries = retry_index(header.try_get(5)?, &request_ids)?;
        let owner: Option<Uuid> = header.try_get(6)?;
        if owner.is_none() {
            self.cached = None;
            rollback(&self.db, &mut phases, trace_cpu).await?;
            return Ok(refuse_all(
                requests,
                Outcome {
                    status: 403,
                    body: json!("You don't have permission to edit this flow."),
                },
            ));
        }
        if !paused {
            head = head.max(latest);
        }
        let start_history = paused || (head == 0 && !has_anchor);

        let hashes = requests
            .iter()
            .map(|request| bindings::text_sha256(&request.operations))
            .collect::<Vec<_>>();
        let mut seen = HashMap::<&str, (&str, Outcome)>::new();
        let mut rows = Vec::new();
        let mut outcomes = Vec::with_capacity(requests.len());
        let mut initialized = false;
        let mut anchor = None;
        let mut wrote_history = false;
        for (request, hash) in requests.iter().zip(&hashes) {
            let id = request.request_id.as_str();
            let outcome = if let Some((original, outcome)) = seen.get(id) {
                if original == hash {
                    outcome.clone()
                } else {
                    reused(head)
                }
            } else if let Some(retry) = retries.get(id) {
                if retry.hash.as_deref() == Some(hash) {
                    answer("already_applied", head, retry.start, retry.end)
                } else {
                    outcomes.push(reused(head));
                    continue;
                }
            } else if request
                .base_revision
                .is_some_and(|base| base > head.unsigned_abs())
            {
                conflict(
                    "BASE_REVISION_AHEAD",
                    "base_revision is newer than the flow's latest revision.",
                    head,
                )
            } else {
                if !initialized {
                    let load_start = PhaseStart::new(trace, trace_cpu);
                    if start_history {
                        let revision = if paused {
                            head.max(latest).checked_add(1).ok_or("revision overflow")?
                        } else {
                            0
                        };
                        let (graph, _) = read_flow(&self.db, flow_id).await?;
                        self.cached = Some(Cached {
                            flow_id,
                            revision,
                            last_checkpoint: revision,
                            last_checkpoint_at: Some(Instant::now()),
                            graph: bindings::graph_state(Input::Text(&graph))?,
                        });
                        anchor = Some((graph, revision));
                    } else {
                        load_at_head(&self.db, &mut self.cached, flow_id, head, settings.cadence)
                            .await?;
                    }
                    if let Some(phases) = phases.as_mut() {
                        let load = load_start.finish();
                        phases.load_replay_ms = load.wall_ms;
                        phases.load_replay_cpu_ms = load.cpu_ms;
                    }
                    initialized = true;
                }
                let cached = self.cached.as_mut().ok_or("graph was not initialized")?;
                let decode_start = trace.then(Instant::now);
                let decode_cpu_start = trace.then(thread_cpu);
                let operations = std::str::from_utf8(&request.operations)?;
                let decoded = bindings::operations(Input::Text(operations));
                if let Some(phases) = phases.as_mut() {
                    phases.engine_decode_cpu_ms += elapsed_cpu_ms(decode_cpu_start);
                    phases.engine_decode_ms += elapsed_ms(decode_start);
                }
                let result = decoded.and_then(|operations| {
                    let apply_start = trace.then(Instant::now);
                    let apply_cpu_start = trace.then(thread_cpu);
                    let applied = cached
                        .graph
                        .apply(
                            operations,
                            ApplyOptions {
                                forward: true,
                                backward: false,
                            },
                        )
                        .map_err(BindingError::from);
                    if let Some(phases) = phases.as_mut() {
                        phases.engine_apply_cpu_ms += elapsed_cpu_ms(apply_cpu_start);
                        phases.engine_apply_ms += elapsed_ms(apply_start);
                    }
                    applied
                });
                match result {
                    Err(error) => engine_refusal(&error, cached.revision)?,
                    Ok(applied) => {
                        head = cached.revision;
                        let start = head + 1;
                        let encode_start = PhaseStart::new(trace, trace_cpu);
                        append_to_group(
                            &mut rows,
                            request,
                            hash,
                            applied.forward,
                            &mut head,
                            settings,
                        )?;
                        if let Some(phases) = phases.as_mut() {
                            let encode = encode_start.finish();
                            phases.encode_rows_ms += encode.wall_ms;
                            if let Some(cpu_ms) = encode.cpu_ms {
                                *phases.encode_rows_cpu_ms.get_or_insert(0.0) += cpu_ms;
                            }
                        }
                        cached.revision = head;
                        wrote_history = true;
                        answer("applied", head, start, head)
                    }
                }
            };
            seen.entry(id).or_insert((hash, outcome.clone()));
            outcomes.push(outcome);
        }
        let written = (!rows.is_empty()).then_some(head);
        if wrote_history {
            if let Some((graph, revision)) = anchor {
                let (result, timing) = timed(
                    trace,
                    trace_cpu,
                    write_anchor(&self.db, flow_id, owner, &graph, revision, paused),
                )
                .await;
                result?;
                if let Some(phases) = phases.as_mut() {
                    phases.anchor_ms = timing.wall_ms;
                    phases.anchor_cpu_ms = timing.cpu_ms;
                }
            }
            // When the insert fails, the server rolls the transaction back at COMMIT.
            let db = &self.db;
            let ((inserted, committed), timing) = timed(trace, trace_cpu, async {
                tokio::join!(
                    biased;
                    async {
                        if written.is_some() {
                            insert_rows(db, flow_id, &rows).await
                        } else {
                            Ok(())
                        }
                    },
                    db.batch_execute("COMMIT"),
                )
            })
            .await;
            inserted?;
            committed?;
            if let Some(phases) = phases.as_mut() {
                phases.append_commit_ms = timing.wall_ms;
                phases.append_commit_cpu_ms = timing.cpu_ms;
            }
        } else {
            rollback(&self.db, &mut phases, trace_cpu).await?;
            if initialized && start_history {
                self.cached = None;
            }
        }
        for outcome in &mut outcomes {
            if outcome.status == 200 {
                outcome.body["revision"] = json!(head);
            }
        }
        Ok(Committed { outcomes, written })
    }

    /// Checkpoint the cached graph at `end` when `settings.cadence` revisions and the
    /// minimum interval have both passed since the newest checkpoint. When the cadence
    /// is reached sooner, the operations stay in the log until the first write after the
    /// interval. The worker's own record skips most groups without a query.
    pub async fn checkpoint(&mut self, flow_id: Uuid, end: i64, settings: &Settings) -> Result<()> {
        let min_interval = f64::from(settings.checkpoint_min_interval_seconds);
        let cached = self.cached.as_mut().ok_or("no graph to checkpoint")?;
        let known_age = cached
            .last_checkpoint_at
            .map(|at| at.elapsed().as_secs_f64());
        if !checkpoint_due(
            end - cached.last_checkpoint,
            known_age,
            settings.cadence,
            min_interval,
        ) {
            return Ok(());
        }
        let tx = self.db.transaction().await?;
        if !claim_checkpoint(&tx, flow_id).await? {
            // The holder is checkpointing this flow now.
            cached.last_checkpoint = end;
            cached.last_checkpoint_at = Some(Instant::now());
            tx.rollback().await?;
            return Ok(());
        }
        let Some(row) = tx
            .query_typed_opt(LAST_CHECKPOINT, &[(&flow_id, Type::UUID)])
            .await?
        else {
            tx.rollback().await?;
            return Ok(());
        };
        let newest = row.try_get::<_, Option<i64>>(0)?.unwrap_or_default();
        let age = row.try_get::<_, Option<f64>>(1)?;
        cached.last_checkpoint = newest;
        cached.last_checkpoint_at =
            age.and_then(|age| Instant::now().checked_sub(Duration::from_secs_f64(age.max(0.0))));
        if !checkpoint_due(end - newest, age, settings.cadence, min_interval) {
            tx.rollback().await?;
            return Ok(());
        }
        let timing = write_checkpoint(&tx, flow_id, end, &cached.graph, settings).await?;
        tx.commit().await?;
        timing.report(flow_id, end, settings);
        cached.last_checkpoint = end;
        cached.last_checkpoint_at = Some(Instant::now());
        self.compact(flow_id, settings).await
    }

    async fn compact(&mut self, flow_id: Uuid, settings: &Settings) -> Result<()> {
        let range = self
            .db
            .query_typed_one(RETAINED_RANGE, &[(&flow_id, Type::UUID)])
            .await?;
        let (Some(first), Some(last)) = (
            range.try_get::<_, Option<i64>>(0)?,
            range.try_get::<_, Option<i64>>(1)?,
        ) else {
            return Ok(());
        };
        if last - first + 1 <= settings.retention.saturating_add(settings.compaction_step) {
            return Ok(());
        }
        let Some(cut) = self
            .db
            .query_typed_opt(
                COMPACTION_CUT,
                &[
                    (&flow_id, Type::UUID),
                    (&(last - settings.retention), Type::INT8),
                ],
            )
            .await?
        else {
            return Ok(());
        };
        let id: Uuid = cut.try_get(0)?;
        let Some(checkpoint) = self
            .db
            .query_typed_opt(
                "SELECT data::text FROM flow_version WHERE id = $1",
                &[(&id, Type::UUID)],
            )
            .await?
        else {
            return Ok(());
        };
        let data: String = checkpoint.try_get(0)?;
        let expected: &str = cut.try_get(2)?;
        if bindings::text_sha256(data.as_bytes()) != expected {
            return Err("checkpoint does not match its hash".into());
        }
        let revision: i64 = cut.try_get(1)?;
        let first_kept: i64 = cut.try_get(3)?;
        let tx = self.db.transaction().await?;
        lock(&tx, flow_id).await?;
        tx.batch_execute("SET LOCAL langflow.flow_history_maintenance = 'on'")
            .await?;
        let deleted = tx
            .execute_typed(
                COMPACT_ROWS,
                &[
                    (&flow_id, Type::UUID),
                    (&first_kept, Type::INT8),
                    (&revision, Type::INT8),
                    (&id, Type::UUID),
                ],
            )
            .await?;
        tx.commit().await?;
        if deleted > 0 {
            self.db
                .execute_typed(
                    COMPACT_CHECKPOINTS,
                    &[(&flow_id, Type::UUID), (&revision, Type::INT8)],
                )
                .await?;
        }
        Ok(())
    }
}

struct CheckpointTiming {
    id: Uuid,
    bytes: usize,
    inserted: u64,
    sql_ms: f64,
    total_started: Instant,
}

impl CheckpointTiming {
    fn report(&self, flow_id: Uuid, revision: i64, settings: &Settings) {
        if std::env::var_os("LANGFLOW_OPS_BENCH_DIR").is_some() {
            let total_ms = crate::ms(self.total_started.elapsed());
            eprintln!(
                "lfx-checkpoint flow={flow_id} revision={revision} version={} bytes={} inserted={} sql_ms={:.3} total_ms={total_ms:.3} atomic={} min_interval_seconds={}",
                self.id,
                self.bytes,
                self.inserted,
                self.sql_ms,
                settings.checkpoint_atomic,
                settings.checkpoint_min_interval_seconds,
            );
        }
    }
}

async fn write_checkpoint(
    tx: &Transaction<'_>,
    flow_id: Uuid,
    revision: i64,
    graph: &GraphState,
    settings: &Settings,
) -> Result<CheckpointTiming> {
    let total_started = Instant::now();
    let data = graph.to_json();
    let hash = bindings::text_sha256(data.as_bytes());
    let id = Uuid::new_v4();
    let sql_started = Instant::now();
    let inserted = if settings.checkpoint_atomic {
        tx.execute_typed(
            ATOMIC_CHECKPOINT,
            &[
                (&flow_id, Type::UUID),
                (&data, Type::TEXT),
                (&revision, Type::INT8),
                (&id, Type::UUID),
                (&hash, Type::TEXT),
            ],
        )
        .await?
    } else {
        tx.execute_typed(
            CHECKPOINT_FLOW,
            &[
                (&flow_id, Type::UUID),
                (&data, Type::TEXT),
                (&revision, Type::INT8),
            ],
        )
        .await?;
        tx.execute_typed(
            INSERT_CHECKPOINT,
            &[
                (&id, Type::UUID),
                (&flow_id, Type::UUID),
                (&data, Type::TEXT),
                (&revision, Type::INT8),
                (&hash, Type::TEXT),
            ],
        )
        .await?
    };
    Ok(CheckpointTiming {
        id,
        bytes: data.len(),
        inserted,
        sql_ms: crate::ms(sql_started.elapsed()),
        total_started,
    })
}

/// Due when `cadence` revisions and `min_interval` seconds have both passed since the
/// newest checkpoint (`age` is None when the flow has none).
fn checkpoint_due(revisions: i64, age: Option<f64>, cadence: i64, min_interval: f64) -> bool {
    revisions >= cadence && age.is_none_or(|age| age >= min_interval)
}

fn lock_key(flow_id: Uuid) -> String {
    format!("flow_oplog:{flow_id}")
}

async fn claim_checkpoint(tx: &Transaction<'_>, flow_id: Uuid) -> Result<bool> {
    Ok(tx
        .query_typed_one(
            CLAIM_CHECKPOINT,
            &[(&format!("flow_checkpoint:{flow_id}"), Type::TEXT)],
        )
        .await?
        .try_get(0)?)
}

async fn lock(tx: &Transaction<'_>, flow_id: Uuid) -> Result<()> {
    tx.query_typed_one(LOCK, &[(&lock_key(flow_id), Type::TEXT)])
        .await?;
    Ok(())
}

/// A jsonpath that matches a `request_ids` array holding any of `ids`. A JSON string
/// literal is a valid jsonpath string literal, so serde_json escapes each ID.
fn retry_path(ids: &[&str]) -> Result<String> {
    let mut path = String::new();
    for id in ids {
        if !path.is_empty() {
            path.push_str(" || ");
        }
        path.push_str("$[*] == ");
        path.push_str(&serde_json::to_string(id)?);
    }
    Ok(path)
}

async fn insert_rows(tx: &Client, flow_id: Uuid, rows: &[WriteRow<'_>]) -> Result<()> {
    let mut ids = Vec::with_capacity(rows.len());
    let mut starts = Vec::with_capacity(rows.len());
    let mut ends = Vec::with_capacity(rows.len());
    let mut operations = Vec::with_capacity(rows.len());
    let mut actors = Vec::with_capacity(rows.len());
    let mut requests = Vec::with_capacity(rows.len());
    for row in rows {
        ids.push(row.id);
        starts.push(row.start_revision);
        ends.push(row.end_revision);
        operations.push(serde_json::to_string(&row.ops)?);
        actors.push(row.actor_user_id);
        requests.push(row.request_id);
    }
    tx.execute_typed(
        INSERT_ROWS,
        &[
            (&flow_id, Type::UUID),
            (&ids, Type::UUID_ARRAY),
            (&starts, Type::INT8_ARRAY),
            (&ends, Type::INT8_ARRAY),
            (&operations, Type::TEXT_ARRAY),
            (&actors, Type::UUID_ARRAY),
            (&requests, Type::TEXT_ARRAY),
        ],
    )
    .await?;
    Ok(())
}

async fn write_anchor(
    tx: &Client,
    flow_id: Uuid,
    owner: Option<Uuid>,
    graph: &str,
    revision: i64,
    paused: bool,
) -> Result<()> {
    tx.execute_typed(
        INSERT_ANCHOR,
        &[
            (&Uuid::new_v4(), Type::UUID),
            (&flow_id, Type::UUID),
            (&owner, Type::UUID),
            (&graph, Type::TEXT),
            (&revision, Type::INT8),
            (&bindings::text_sha256(graph.as_bytes()), Type::TEXT),
        ],
    )
    .await?;
    if paused {
        tx.execute_typed(
            RESUME_HISTORY,
            &[(&flow_id, Type::UUID), (&revision, Type::INT8)],
        )
        .await?;
    }
    Ok(())
}

async fn read_flow(tx: &Client, flow_id: Uuid) -> Result<(String, i64)> {
    let row = tx
        .query_typed_one(FLOW_DATA, &[(&flow_id, Type::UUID)])
        .await?;
    let data = row
        .try_get::<_, Option<String>>(0)?
        .unwrap_or_else(|| EMPTY_GRAPH.to_owned());
    Ok((data, row.try_get(1)?))
}

async fn load_at_head(
    tx: &Client,
    cache: &mut Option<Cached>,
    flow_id: Uuid,
    head: i64,
    cadence: i64,
) -> Result<()> {
    if cache
        .as_ref()
        .is_none_or(|entry| entry.flow_id != flow_id || entry.revision > head)
    {
        let (data, revision) = read_flow(tx, flow_id).await?;
        *cache = Some(Cached {
            flow_id,
            revision,
            last_checkpoint: -cadence,
            last_checkpoint_at: None,
            graph: bindings::graph_state(Input::Text(&data))?,
        });
    }
    let cached = cache.as_mut().ok_or("graph was not loaded")?;
    if cached.revision > head {
        return Err("flow revision is ahead of the operation log".into());
    }
    if cached.revision < head {
        let mut replay = replay_between(tx, flow_id, cached.revision, head).await?;
        if replay.is_none() {
            let (data, revision) = read_flow(tx, flow_id).await?;
            cached.graph = bindings::graph_state(Input::Text(&data))?;
            cached.revision = revision;
            cached.last_checkpoint = -cadence;
            cached.last_checkpoint_at = None;
            replay = replay_between(tx, flow_id, revision, head).await?;
        }
        for (revision, payload) in replay.ok_or("operation log has a gap")? {
            bindings::replay_to(
                &mut cached.graph,
                Input::Text(&payload),
                ReplayOptions::default(),
            )?;
            cached.revision = revision;
        }
    }
    Ok(())
}

/// Each request ends at its own revision and replays as one JSON array.
type ReplayBatches = Vec<(i64, String)>;

async fn replay_between(
    tx: &Client,
    flow_id: Uuid,
    after: i64,
    head: i64,
) -> Result<Option<ReplayBatches>> {
    let rows = tx
        .query_typed(
            ROWS_BETWEEN,
            &[
                (&flow_id, Type::UUID),
                (&after, Type::INT8),
                (&head, Type::INT8),
            ],
        )
        .await?;
    let rows = rows
        .iter()
        .map(|row| Ok((row.try_get(0)?, row.try_get(1)?, row.try_get(2)?)));
    replay_batches(rows, after, head)
}

fn replay_batches<'a>(
    rows: impl IntoIterator<Item = Result<(i64, i64, &'a str)>>,
    after: i64,
    head: i64,
) -> Result<Option<ReplayBatches>> {
    let mut expected = after + 1;
    let mut batches = Vec::new();
    let mut replay = String::new();
    let mut previous_id = None;
    for row in rows {
        let (mut revision, end, payload) = row?;
        let envelope: ReadEnvelope = serde_json::from_str(payload)?;
        for batch in envelope.batches {
            // Requests may span rows. Without a request id each batch stands alone.
            if !replay.is_empty() && (batch.request_id.is_none() || batch.request_id != previous_id)
            {
                replay.push(']');
                batches.push((expected - 1, std::mem::take(&mut replay)));
            }
            previous_id = batch.request_id;
            for element in batch.operations {
                if revision > after && revision <= head {
                    if element.revision != revision || revision != expected {
                        return Ok(None);
                    }
                    replay.push(if replay.is_empty() { '[' } else { ',' });
                    let raw = element.operation.get();
                    if raw.contains("\"secrets\"") {
                        replay.push_str(&serde_json::to_string(&without_secrets(raw)?)?);
                    } else {
                        replay.push_str(raw);
                    }
                    expected += 1;
                }
                revision += 1;
            }
        }
        if revision != end + 1 {
            return Ok(None);
        }
    }
    if !replay.is_empty() {
        replay.push(']');
        batches.push((expected - 1, replay));
    }
    Ok((expected == head + 1).then_some(batches))
}

/// A stored operation as the engine reads it: each node update without its `secrets` part.
fn without_secrets(raw: &str) -> Result<Value> {
    let mut operation: Value = serde_json::from_str(raw)?;
    if operation["type"] == "update_nodes"
        && let Some(updates) = operation["updates"].as_array_mut()
    {
        for update in updates {
            if let Some(fields) = update.as_object_mut() {
                fields.remove("secrets");
            }
        }
    }
    Ok(operation)
}

fn retry_index(payload: Option<&str>, ids: &[&str]) -> Result<HashMap<String, Retry>> {
    let rows: Vec<RetryRow> = serde_json::from_str(payload.unwrap_or("[]"))?;
    let wanted = ids.iter().copied().collect::<HashSet<_>>();
    let mut index = HashMap::<String, Retry>::new();
    for row in rows {
        let mut start = row.start;
        for batch in row.ops.batches {
            let count = i64::try_from(batch.operations.len())?;
            let end = start + count - 1;
            if let Some(id) = batch.request_id.filter(|id| wanted.contains(id.as_str())) {
                let retry = index.entry(id).or_insert(Retry {
                    hash: None,
                    start,
                    end,
                });
                if batch.body_sha256.is_some() {
                    retry.hash = batch.body_sha256;
                }
                retry.end = end;
            }
            start = end + 1;
        }
    }
    Ok(index)
}

fn append_to_group<'a>(
    rows: &mut Vec<WriteRow<'a>>,
    request: &'a Request,
    hash: &'a str,
    forward: Vec<lfwriter::Operation>,
    head: &mut i64,
    settings: &Settings,
) -> Result<()> {
    let mut chunk = Vec::new();
    let mut bytes = 0;
    let mut encoded = Vec::new();
    for operation in forward {
        bindings::encode_operation_json(&mut encoded, &operation);
        let added = encoded.len() + 32;
        if !chunk.is_empty()
            && (chunk.len() >= settings.row_ops_limit || bytes + added > settings.row_bytes_limit)
        {
            rows.push(WriteRow::new(request, hash, std::mem::take(&mut chunk)));
            bytes = 0;
        }
        *head += 1;
        bytes += added;
        chunk.push(Operation {
            revision: *head,
            operation: RawValue::from_string(String::from_utf8(encoded.clone())?)?,
        });
    }
    if !chunk.is_empty() {
        rows.push(WriteRow::new(request, hash, chunk));
    }
    Ok(())
}

fn refuse_all(requests: &[Request], outcome: Outcome) -> Committed {
    Committed {
        outcomes: vec![outcome; requests.len()],
        written: None,
    }
}

fn answer(status: &str, head: i64, start: i64, end: i64) -> Outcome {
    Outcome {
        status: 200,
        body: json!({
            "status": status, "revision": head, "start_revision": start, "end_revision": end,
        }),
    }
}

fn conflict(code: &str, message: &str, head: i64) -> Outcome {
    Outcome {
        status: 409,
        body: json!({"code":code,"message":message,"latest_revision":head}),
    }
}

fn reused(head: i64) -> Outcome {
    conflict(
        "REQUEST_ID_REUSED",
        "This request_id was already used for another batch.",
        head,
    )
}

fn engine_refusal(error: &BindingError, head: i64) -> Result<Outcome> {
    let mut body: Value = serde_json::from_str(&bindings::json_text(&error.details()))?;
    if body.get("violations").is_none() {
        body["violations"] = json!([]);
    }
    body["latest_revision"] = json!(head);
    Ok(Outcome { status: 422, body })
}

#[cfg(test)]
mod checkpoint_policy_tests {
    use super::checkpoint_due;

    #[test]
    fn needs_both_the_cadence_and_the_interval() {
        assert!(!checkpoint_due(99, Some(600.0), 100, 60.0));
        assert!(!checkpoint_due(250, Some(59.9), 100, 60.0));
        assert!(checkpoint_due(100, Some(60.0), 100, 60.0));
        assert!(checkpoint_due(100, None, 100, 60.0));
        assert!(checkpoint_due(100, Some(0.0), 100, 0.0));
    }
}

#[cfg(test)]
mod replay_tests {
    use super::{replay_batches, without_secrets};
    use serde_json::json;

    #[test]
    fn replay_groups_requests_across_and_within_rows() {
        let first =
            r#"{"batches":[{"request_id":"a","operations":[{"revision":1,"operation":1}]}]}"#;
        let second = r#"{"batches":[
            {"request_id":"a","operations":[{"revision":2,"operation":2}]},
            {"request_id":"b","operations":[{"revision":3,"operation":3}]}
        ]}"#;
        let rows = [Ok((1, 1, first)), Ok((2, 3, second))];
        assert_eq!(
            replay_batches(rows, 0, 3).unwrap().unwrap(),
            [(2, "[1,2]".to_owned()), (3, "[3]".to_owned())]
        );
        assert!(
            replay_batches([Ok((2, 3, second))], 0, 3)
                .unwrap()
                .is_none()
        );
    }

    #[test]
    fn secrets_are_removed_only_from_node_updates() {
        let raw = r#"{"type":"update_nodes","updates":[{"id":"a","secrets":{"k":"v"},"value":1}]}"#;
        assert_eq!(
            without_secrets(raw).unwrap(),
            json!({"type":"update_nodes","updates":[{"id":"a","value":1}]})
        );
        let other = r#"{"type":"add_nodes","nodes":[{"id":"a","secrets":"kept"}]}"#; // pragma: allowlist secret
        assert_eq!(
            without_secrets(other).unwrap(),
            json!({"type":"add_nodes","nodes":[{"id":"a","secrets":"kept"}]}) // pragma: allowlist secret
        );
    }
}
