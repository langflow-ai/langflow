from pydantic import BaseModel, Field


class FlowHistorySettings(BaseModel):
    """Operation history of flow graphs: how accepted edits are stored."""

    flow_history_enabled: bool = False
    """Record every graph write in the flow's operation history.

    Off, graph writes behave as before history existed: nothing is recorded or
    checked against the history, and the history API and timeline are hidden.
    A flow saved while it is off starts its history again, from a new
    checkpoint, at its first save after it is turned on; the history recorded
    before stays readable. Turn it on only when every Langflow backend that uses
    the database runs a version that has it: an older backend writes flows
    without the mark.
    """
    flow_op_log_row_ops_limit: int = Field(default=100, ge=1)
    """Maximum operations stored in one flow history row.

    Rows are only ever deleted whole, so smaller rows give compaction finer cut
    points. The default matches the checkpoint cadence so neither is coarser
    than configured.
    """
    flow_op_log_row_bytes_limit: int = Field(default=204800, ge=1024)
    """Maximum stored size of one flow history row's operations, in bytes.

    An operation listing many items (a large paste or import) is split across
    rows to stay within it. A single item is never split, so one node larger
    than the limit gets a row of its own; the default sits above the largest
    node in the starter projects (about 89 KB).
    """
    flow_revision_checkpoint_cadence: int = Field(default=100, ge=1)
    """Operations recorded between automatic checkpoints of a flow's graph.

    Replay starts from the newest checkpoint, so this bounds how far any read
    or save has to replay.
    """
    flow_checkpoint_min_interval_seconds: int = Field(default=60, ge=0)
    """Minimum time between two automatic checkpoints of a flow, in seconds.

    A write checkpoints the flow when both the cadence and this interval have
    passed since the newest checkpoint. When the cadence is reached sooner, the
    operations stay in the log, and the first write after the interval
    checkpoints. Zero checkpoints on the cadence alone.
    """
    flow_revision_retention_window: int = Field(default=5000, ge=1)
    """Minimum number of a flow's most recent operations kept in its history.

    Older operations are compacted away behind a checkpoint. Counts operations,
    not rows. Saved versions are kept regardless, as snapshots.
    """
    flow_revision_compaction_step: int | None = Field(default=None, ge=1)
    """Operations retained past the retention window before a multiplayer compaction runs.

    Compaction then deletes them in one step, instead of a few at every
    checkpoint. Unset, it is 10 times ``flow_revision_checkpoint_cadence``. A
    flow keeps between the window and about the window plus this step.
    """
