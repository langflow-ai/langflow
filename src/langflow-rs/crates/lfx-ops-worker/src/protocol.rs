use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};
use tokio::sync::mpsc::{self, Receiver, Sender};
use tokio::time::Instant;
use uuid::Uuid;

use crate::store::WritePhases;
use crate::{Result, Settings};

const MAX_FRAME: usize = 128 * 1024 * 1024;

#[derive(Debug, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
enum Header {
    Write {
        id: u64,
        flow_id: Uuid,
        actor_id: Uuid,
        request_id: String,
        base_revision: Option<u64>,
    },
    Reset,
}

#[derive(Debug)]
pub(crate) struct Request {
    pub id: u64,
    pub flow_id: Uuid,
    pub actor_id: Uuid,
    pub request_id: String,
    pub base_revision: Option<u64>,
    pub operations: Vec<u8>,
    pub arrived: Instant,
}

#[derive(Debug)]
enum Message {
    Write(Request),
    Reset,
}

#[derive(Debug, Serialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub(crate) enum Reply {
    Ready {
        rss_bytes: u64,
    },
    Group {
        flow_id: Uuid,
        size: usize,
        accepted: usize,
        refused: usize,
        transaction_ms: f64,
        linger_ms: f64,
        cpu_ms: f64,
        rss_bytes: u64,
        db_transactions: u64,
        #[serde(flatten)]
        trace: Option<GroupTrace>,
        results: Vec<RequestReply>,
    },
}

#[derive(Debug, Serialize)]
pub(crate) struct GroupTrace {
    pub group_started_ns: u64,
    pub transaction_finished_ns: u64,
    pub previous_reply_flushed_ns: Option<u64>,
    pub write_phases: WritePhases,
}

#[derive(Debug, Serialize)]
pub(crate) struct RequestReply {
    pub id: u64,
    pub wait_ms: f64,
    #[serde(flatten)]
    pub outcome: Outcome,
}

#[derive(Clone, Debug, Serialize)]
pub(crate) struct Outcome {
    pub status: u16,
    pub body: Value,
}

pub(crate) async fn send(out: &mut (impl AsyncWrite + Unpin), reply: &Reply) -> Result<()> {
    let header = serde_json::to_vec(reply)?;
    out.write_u32(u32::try_from(header.len() + 1)?).await?;
    out.write_all(&header).await?;
    out.write_all(b"\n").await?;
    out.flush().await?;
    Ok(())
}

async fn read(input: &mut (impl AsyncRead + Unpin)) -> Result<Option<Message>> {
    let mut length = [0; 4];
    if input.read(&mut length[..1]).await? == 0 {
        return Ok(None);
    }
    input.read_exact(&mut length[1..]).await?;
    let length = u32::from_be_bytes(length) as usize;
    if length > MAX_FRAME {
        return Err("worker frame too large".into());
    }
    let mut frame = vec![0; length];
    input.read_exact(&mut frame).await?;
    let header_end = frame
        .iter()
        .position(|&byte| byte == b'\n')
        .ok_or("worker frame has no header delimiter")?;
    let message = match serde_json::from_slice(&frame[..header_end])? {
        Header::Write {
            id,
            flow_id,
            actor_id,
            request_id,
            base_revision,
        } => Message::Write(Request {
            id,
            flow_id,
            actor_id,
            request_id,
            base_revision,
            operations: frame.split_off(header_end + 1),
            arrived: Instant::now(),
        }),
        Header::Reset if header_end + 1 == frame.len() => Message::Reset,
        Header::Reset => return Err("worker reset frame has a body".into()),
    };
    Ok(Some(message))
}

async fn read_loop(
    mut input: impl AsyncRead + Unpin,
    sender: &Sender<Result<Message>>,
) -> Result<()> {
    while let Some(message) = read(&mut input).await? {
        if sender.send(Ok(message)).await.is_err() {
            break;
        }
    }
    Ok(())
}

pub(crate) enum Work {
    Reset,
    Group {
        requests: Vec<Request>,
        linger: Duration,
    },
}

pub(crate) struct Queue {
    receiver: Receiver<Result<Message>>,
    deferred: Option<Result<Message>>,
    /// When the previous group started: the batch window runs from it.
    last_start: Option<Instant>,
}

impl Queue {
    pub fn start(input: impl AsyncRead + Unpin + Send + 'static, capacity: usize) -> Self {
        let (sender, receiver) = mpsc::channel(capacity);
        tokio::spawn(async move {
            if let Err(error) = read_loop(input, &sender).await {
                let _ = sender.send(Err(error)).await;
            }
        });
        Self {
            receiver,
            deferred: None,
            last_start: None,
        }
    }

    pub async fn next(&mut self, settings: &Settings) -> Result<Option<Work>> {
        let message = match self.deferred.take() {
            Some(deferred) => Some(deferred),
            None => self.receiver.recv().await,
        };
        let Some(message) = message else {
            return Ok(None);
        };
        let Message::Write(first) = message? else {
            return Ok(Some(Work::Reset));
        };

        // The batch window runs from the start of the previous group, so writes collect
        // while that group's transaction runs. A worker that was idle for longer than the
        // window starts at once with the writes already queued.
        let flow_id = first.flow_id;
        let deadline = self
            .last_start
            .map_or_else(Instant::now, |start| start + settings.window);
        let mut bytes = first.operations.len();
        let mut group = vec![first];
        let mut linger = Duration::ZERO;
        let mut yielded = false;
        while group.len() < settings.group_max && bytes < settings.row_bytes_limit {
            let next = if Instant::now() >= deadline {
                match self.receiver.try_recv().ok() {
                    None if !yielded => {
                        // Let the reader queue the frames already in the pipe.
                        yielded = true;
                        tokio::task::yield_now().await;
                        continue;
                    }
                    next => next,
                }
            } else {
                let started = Instant::now();
                let next = tokio::time::timeout_at(deadline, self.receiver.recv())
                    .await
                    .ok()
                    .flatten();
                linger += started.elapsed();
                next
            };
            match next {
                Some(Ok(Message::Write(request)))
                    if request.flow_id == flow_id
                        && bytes + request.operations.len() <= settings.row_bytes_limit =>
                {
                    bytes += request.operations.len();
                    group.push(request);
                }
                None => break,
                other => {
                    self.deferred = other;
                    break;
                }
            }
        }
        self.last_start = Some(Instant::now());
        Ok(Some(Work::Group {
            requests: group,
            linger,
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::{GroupTrace, Outcome, Reply, RequestReply};
    use crate::store::WritePhases;
    use serde_json::{Value, json};
    use uuid::Uuid;

    fn group(trace: Option<GroupTrace>) -> Value {
        serde_json::to_value(Reply::Group {
            flow_id: Uuid::nil(),
            size: 1,
            accepted: 1,
            refused: 0,
            transaction_ms: 3.0,
            linger_ms: 200.0,
            cpu_ms: 0.5,
            rss_bytes: 1,
            db_transactions: 1,
            trace,
            results: vec![RequestReply {
                id: 3,
                wait_ms: 200.0,
                outcome: Outcome {
                    status: 200,
                    body: json!({"status": "applied"}),
                },
            }],
        })
        .expect("group is serializable")
    }

    #[test]
    fn trace_fields_extend_the_existing_group_reply() {
        let mut traced = group(Some(GroupTrace {
            group_started_ns: 105,
            transaction_finished_ns: 110,
            previous_reply_flushed_ns: Some(95),
            write_phases: WritePhases::default(),
        }));
        let fields = traced.as_object_mut().expect("group is a JSON object");
        assert_eq!(fields.remove("group_started_ns"), Some(json!(105)));
        assert_eq!(fields.remove("transaction_finished_ns"), Some(json!(110)));
        assert_eq!(fields.remove("previous_reply_flushed_ns"), Some(json!(95)));
        let phases = fields.remove("write_phases").expect("phase metrics");
        assert_eq!(phases["lock_head_ms"], json!(0.0));
        assert_eq!(traced, group(None));
    }

    fn frame(header: Value, body: &[u8]) -> Vec<u8> {
        let mut payload = serde_json::to_vec(&header).unwrap();
        payload.push(b'\n');
        payload.extend_from_slice(body);
        let mut bytes = u32::try_from(payload.len()).unwrap().to_be_bytes().to_vec();
        bytes.extend(payload);
        bytes
    }

    fn write(id: u64, flow_id: Uuid) -> Vec<u8> {
        frame(
            json!({"type": "write", "id": id, "flow_id": flow_id, "actor_id": Uuid::nil(),
                   "request_id": id.to_string(), "base_revision": null}),
            b"[]",
        )
    }

    fn settings() -> crate::Settings {
        crate::Settings {
            window: std::time::Duration::from_millis(50),
            group_max: 256,
            queue_max: 64,
            row_bytes_limit: 1 << 20,
            row_ops_limit: 1000,
            cadence: 100,
            checkpoint_min_interval_seconds: 0,
            checkpoint_atomic: false,
            trace_phases: false,
            trace_cpu_phases: false,
            pipeline_lock_head: false,
            retention: 0,
            compaction_step: 0,
        }
    }

    // The window runs from the previous group's start: an idle worker starts at once, and
    // the next group waits for the rest of the window while writes collect.
    #[tokio::test]
    async fn the_window_runs_from_the_previous_group_start() {
        use tokio::io::AsyncWriteExt;
        use tokio::time::{Duration, Instant};
        let flow = Uuid::from_u128(1);
        let (mut editor, worker) = tokio::io::duplex(1 << 16);
        let mut queue = super::Queue::start(worker, 16);
        let settings = settings();
        let ids = |work: Option<super::Work>| match work {
            Some(super::Work::Group { requests, .. }) => {
                requests.iter().map(|r| r.id).collect::<Vec<_>>()
            }
            _ => panic!("expected a group"),
        };

        editor.write_all(&write(1, flow)).await.unwrap();
        let started = Instant::now();
        assert_eq!(ids(queue.next(&settings).await.unwrap()), vec![1]);
        assert!(started.elapsed() < Duration::from_millis(25));

        editor.write_all(&write(2, flow)).await.unwrap();
        let sender = tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(10)).await;
            editor.write_all(&write(3, flow)).await.unwrap();
            editor
        });
        assert_eq!(ids(queue.next(&settings).await.unwrap()), vec![2, 3]);
        assert!(started.elapsed() >= Duration::from_millis(45));
        drop(sender.await.unwrap());
    }

    // When the Editor gives a busy worker to another flow, the worker must finish the
    // evicted flow's queued writes before the reset and the new flow's writes.
    #[tokio::test]
    async fn evicted_flow_writes_finish_before_reset_and_new_flow() {
        let (old, new) = (Uuid::from_u128(1), Uuid::from_u128(2));
        let mut input = Vec::new();
        input.extend(write(1, old));
        input.extend(write(2, old));
        input.extend(frame(json!({"type": "reset"}), b""));
        input.extend(write(3, new));
        let mut queue = super::Queue::start(std::io::Cursor::new(input), 16);
        let settings = settings();
        let ids = |work: Option<super::Work>| match work {
            Some(super::Work::Group { requests, .. }) => Some(
                requests
                    .iter()
                    .map(|r| (r.id, r.flow_id))
                    .collect::<Vec<_>>(),
            ),
            Some(super::Work::Reset) => None,
            None => panic!("queue ended early"),
        };
        assert_eq!(
            ids(queue.next(&settings).await.unwrap()),
            Some(vec![(1, old), (2, old)])
        );
        assert_eq!(ids(queue.next(&settings).await.unwrap()), None);
        assert_eq!(
            ids(queue.next(&settings).await.unwrap()),
            Some(vec![(3, new)])
        );
        assert!(queue.next(&settings).await.unwrap().is_none());
    }
}
