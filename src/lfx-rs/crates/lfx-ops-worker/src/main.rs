//! Process one flow's queued writes using the shared Rust operation engine.

mod protocol;
mod store;

use std::env;
use std::io;
use std::io::Write;
use std::num::NonZeroUsize;
use std::time::Duration;

use protocol::{GroupTrace, Queue, Reply, RequestReply, Work};
use rustix::time::{ClockId, clock_gettime};
use tokio::io::BufWriter;
use tokio::time::Instant;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;

#[derive(Clone)]
struct Settings {
    window: Duration,
    group_max: usize,
    queue_max: usize,
    row_bytes_limit: usize,
    row_ops_limit: usize,
    cadence: i64,
    checkpoint_min_interval_seconds: i32,
    checkpoint_atomic: bool,
    trace_phases: bool,
    trace_cpu_phases: bool,
    pipeline_lock_head: bool,
    retention: i64,
    compaction_step: i64,
}

fn setting<T>(name: &str, default: T) -> Result<T>
where
    T: std::str::FromStr,
    T::Err: std::error::Error + Send + Sync + 'static,
{
    match env::var(name) {
        Ok(value) => value
            .parse()
            .map_err(|error| format!("{name}: {error}").into()),
        Err(env::VarError::NotPresent) => Ok(default),
        Err(error) => Err(error.into()),
    }
}

impl Settings {
    fn load() -> Result<Self> {
        let positive = |name, default| -> Result<usize> {
            Ok(setting(name, NonZeroUsize::new(default).ok_or("invalid default")?)?.get())
        };
        let cadence = setting("LANGFLOW_FLOW_REVISION_CHECKPOINT_CADENCE", 100_i64)?;
        let checkpoint_min_interval_seconds =
            setting("LANGFLOW_FLOW_CHECKPOINT_MIN_INTERVAL_SECONDS", 60_i32)?;
        let retention = setting("LANGFLOW_FLOW_REVISION_RETENTION_WINDOW", 5000_i64)?;
        let compaction_step = setting(
            "LANGFLOW_FLOW_REVISION_COMPACTION_STEP",
            cadence.saturating_mul(10),
        )?;
        if cadence <= 0 || retention <= 0 || compaction_step <= 0 {
            return Err("checkpoint and compaction settings must be positive".into());
        }
        if checkpoint_min_interval_seconds < 0 {
            return Err("checkpoint minimum interval must be nonnegative".into());
        }
        Ok(Self {
            window: Duration::from_millis(setting("LANGFLOW_FLOW_WRITE_WINDOW_MS", 200)?),
            group_max: positive("LANGFLOW_FLOW_WRITE_GROUP_MAX", 256)?,
            queue_max: positive("LANGFLOW_FLOW_WRITE_QUEUE_MAX", 1024)?,
            row_bytes_limit: positive("LANGFLOW_FLOW_OP_LOG_ROW_BYTES_LIMIT", 204_800)?,
            row_ops_limit: positive("LANGFLOW_FLOW_OP_LOG_ROW_OPS_LIMIT", 100)?,
            cadence,
            checkpoint_min_interval_seconds,
            checkpoint_atomic: setting("LANGFLOW_FLOW_CHECKPOINT_ATOMIC", false)?,
            trace_phases: setting("LANGFLOW_FLOW_WRITE_TRACE_PHASES", false)?,
            trace_cpu_phases: setting("LANGFLOW_FLOW_WRITE_TRACE_CPU_PHASES", false)?,
            pipeline_lock_head: setting("LANGFLOW_FLOW_WRITE_PIPELINE_LOCK_HEAD", false)?,
            retention,
            compaction_step,
        })
    }
}

fn rss_bytes() -> u64 {
    std::fs::read_to_string("/proc/self/status")
        .ok()
        .and_then(|status| {
            status
                .lines()
                .find_map(|line| line.strip_prefix("VmRSS:"))?
                .split_whitespace()
                .next()?
                .parse::<u64>()
                .ok()
        })
        .unwrap_or_default()
        * 1024
}

fn process_cpu() -> Duration {
    let elapsed = clock_gettime(ClockId::ProcessCPUTime);
    Duration::try_from(elapsed).unwrap_or_default()
}

fn monotonic_ns() -> u64 {
    let duration = Duration::try_from(clock_gettime(ClockId::Monotonic)).unwrap_or_default();
    u64::try_from(duration.as_nanos()).unwrap_or(u64::MAX)
}

fn ms(duration: Duration) -> f64 {
    duration.as_secs_f64() * 1000.
}

fn report_error(stage: &str, error: &(dyn std::error::Error + Send + Sync + 'static)) {
    let mut stderr = io::stderr().lock();
    let _ = if let Some(db) = error.downcast_ref::<tokio_postgres::Error>() {
        if let Some(code) = db.code() {
            writeln!(
                stderr,
                "lfx-ops-worker {stage} failed: SQLSTATE {}",
                code.code()
            )
        } else {
            writeln!(
                stderr,
                "lfx-ops-worker {stage} failed: database connection or protocol error"
            )
        }
    } else if let Some(engine) = error.downcast_ref::<lfx_ops::bindings::BindingError>() {
        writeln!(
            stderr,
            "lfx-ops-worker {stage} failed: engine {}",
            engine.code()
        )
    } else {
        writeln!(stderr, "lfx-ops-worker {stage} failed: {error}")
    };
}

async fn run() -> Result<()> {
    let settings = Settings::load()?;
    let mut worker = store::Worker::connect().await?;
    let mut input = Queue::start(tokio::io::stdin(), settings.queue_max);
    let mut output = BufWriter::new(tokio::io::stdout());
    protocol::send(
        &mut output,
        &Reply::Ready {
            rss_bytes: rss_bytes(),
        },
    )
    .await?;
    let mut previous_reply_flushed_ns = None;
    while let Some(work) = input.next(&settings).await? {
        let Work::Group { requests, linger } = work else {
            worker.reset();
            continue;
        };
        let started = Instant::now();
        let group_started_ns = settings.trace_phases.then(monotonic_ns);
        let cpu_started = process_cpu();
        let mut write_phases = settings.trace_phases.then(store::WritePhases::default);
        let commit = worker
            .apply(&requests, &settings, write_phases.as_mut())
            .await?;
        let transaction_finished_ns = settings.trace_phases.then(monotonic_ns);
        let transaction_ms = ms(started.elapsed());
        let cpu_ms = ms(process_cpu().saturating_sub(cpu_started));
        let size = requests.len();
        let flow_id = requests[0].flow_id;
        let results = requests
            .into_iter()
            .zip(commit.outcomes)
            .map(|(request, outcome)| RequestReply {
                id: request.id,
                wait_ms: ms(started.saturating_duration_since(request.arrived)),
                outcome,
            })
            .collect::<Vec<_>>();
        let accepted = results
            .iter()
            .filter(|entry| entry.outcome.status == 200)
            .count();
        let reply = Reply::Group {
            flow_id,
            size,
            accepted,
            refused: size - accepted,
            transaction_ms,
            linger_ms: ms(linger),
            cpu_ms,
            rss_bytes: rss_bytes(),
            db_transactions: 1,
            trace: group_started_ns
                .zip(transaction_finished_ns)
                .zip(write_phases)
                .map(
                    |((group_started_ns, transaction_finished_ns), write_phases)| GroupTrace {
                        group_started_ns,
                        transaction_finished_ns,
                        previous_reply_flushed_ns,
                        write_phases,
                    },
                ),
            results,
        };
        protocol::send(&mut output, &reply).await?;
        previous_reply_flushed_ns = settings.trace_phases.then(monotonic_ns);
        // The writer checkpoints from its cached graph after the reply, when the cadence and
        // the minimum interval have both passed (store::Worker::checkpoint).
        if let Some(revision) = commit.written
            && let Err(error) = worker.checkpoint(flow_id, revision, &settings).await
        {
            report_error("checkpoint", error.as_ref());
        }
    }
    Ok(())
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    if let Err(error) = run().await {
        // Exiting explicitly avoids waiting for Tokio's blocking stdin reader.
        // Do not print database connection options or request payloads.
        report_error("operation", error.as_ref());
        std::process::exit(1);
    }
}
