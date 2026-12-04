import { isAxiosError } from "axios";
import { getFlowRevisions } from "@/controllers/API/queries/flow-revisions/use-get-flow-revisions";
import { ACTIVE_EDIT_WINDOW_MS, type TimedOperation } from "./activity";

const RETRY_DELAYS_MS = [1_000, 2_000, 4_000];

type ActivityUpdate = (operations: TimedOperation[], initial: boolean) => void;

/** Read visible history only up to the revision the canvas has accepted. */
export async function loadRecentEdits(
  flowId: string,
  through: number,
  after: number | null,
  getRevisions = getFlowRevisions,
): Promise<TimedOperation[]> {
  if (through <= (after ?? 0)) return [];
  const cutoff = Date.now() - ACTIVE_EDIT_WINDOW_MS;
  const edits: TimedOperation[] = [];
  const limit = after === null ? 50 : Math.min(50, through - after);
  let before: number | null = through + 1;
  while (before !== null) {
    const page = await getRevisions(flowId, before, limit, true);
    for (const entry of page.entries) {
      if (!entry.created_at || Date.parse(entry.created_at) <= cutoff) continue;
      for (const operation of entry.operations ?? []) {
        if (
          operation.revision <= through &&
          operation.revision > (after ?? 0)
        ) {
          edits.push({ ...operation, editedAt: entry.created_at });
        }
      }
    }

    const oldest = page.entries.at(-1);
    if (!oldest || oldest.start_revision <= (after ?? 0) + 1) break;
    if (
      after === null &&
      oldest.created_at &&
      Date.parse(oldest.created_at) <= cutoff
    )
      break;
    before =
      page.next_before !== null && page.next_before < before
        ? page.next_before
        : null;
  }
  return edits.sort((a, b) => a.revision - b.revision);
}

/** Coalesce attribution reads without delaying graph sync or writing any edits. */
export class ActivityHistory {
  private latest: number | null = null;
  private requested: number | null = null;
  private generation = 0;
  private busy = false;
  private stopped = false;
  private failures = 0;
  private retryTimer: ReturnType<typeof setTimeout> | undefined;

  constructor(
    private readonly flowId: string,
    private readonly update: ActivityUpdate,
  ) {}

  observe(revision: number): void {
    if (this.stopped || revision === this.latest) return;
    if (this.latest === null || revision < this.latest) {
      this.generation += 1;
      this.requested = null;
      this.clearRetry();
      this.failures = 0;
      this.update([], true);
    }
    this.latest = revision;
    if (!this.busy && this.retryTimer === undefined) void this.read();
  }

  stop(): void {
    this.stopped = true;
    this.clearRetry();
  }

  private clearRetry(): void {
    clearTimeout(this.retryTimer);
    this.retryTimer = undefined;
  }

  private async read(): Promise<void> {
    this.busy = true;
    try {
      while (!this.stopped && this.latest !== this.requested) {
        const through = this.latest;
        if (through === null) break;
        const after = this.requested;
        const generation = this.generation;
        if (through === 0) {
          this.requested = through;
          continue;
        }
        try {
          const operations = await loadRecentEdits(this.flowId, through, after);
          if (this.stopped || this.generation !== generation) continue;
          this.requested = through;
          this.failures = 0;
          this.update(operations, after === null);
        } catch (error) {
          if (this.stopped || this.generation !== generation) continue;
          const status = isAxiosError(error)
            ? error.response?.status
            : undefined;
          const canRetry = !status || status === 429 || status >= 500;
          const delay = RETRY_DELAYS_MS[this.failures];
          if (canRetry && delay !== undefined) {
            this.failures += 1;
            this.retryTimer = setTimeout(() => {
              this.retryTimer = undefined;
              void this.read();
            }, delay);
            break;
          }
          // The graph already has these edits. Stop retrying this range after
          // an authorization failure or after using the delay budget.
          this.requested = through;
          this.failures = 0;
        }
      }
    } finally {
      this.busy = false;
    }
  }
}
