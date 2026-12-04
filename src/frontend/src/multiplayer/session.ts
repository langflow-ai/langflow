/**
 * One browser tab's multiplayer session on one flow: the synchronous model of
 * the Concurrency Model doc.
 *
 * - The server holds the true flow. `confirmed` is the server's flow at
 *   `revision`, the last revision this session applied.
 * - The user's edits apply at once to the local copy (`local`): `confirmed`
 *   plus the batch in flight plus the pending edits.
 * - Closed loop: one request at a time. Edits made while a request is open
 *   wait as pending edits, each kept apart, and go together in the next batch.
 *   No poll runs while a batch is in flight either: the server may already
 *   hold it, and the poll answer cannot tell this session's batch apart.
 * - Poll: the revisions after `revision`. Remote edits apply to `confirmed`,
 *   and then the pending edits apply again on top (rebase). A pending edit
 *   that no longer applies goes into the failed-edits queue.
 * - Rejection (422): the client catches up, applies each edit of the batch
 *   again, sends the ones that still apply in a new request, and puts the
 *   others in the failed-edits queue.
 * - Retries: a batch with no answer goes again with the same `request_id`.
 * - Backup before sync: when the log no longer holds the revisions after
 *   `revision`, the local copy is saved as a new flow, and the session joins
 *   the latest flow again.
 * - Undo and redo: each edit keeps the engine's inverses. An undo is an
 *   ordinary batch of them, so it writes back what this user saw.
 *
 * The engine is the Rust engine of the server (`./engine`), so an edit that
 * fails here would also fail on the server.
 */

import {
  type Applied,
  applyBatch,
  diffGraphs,
  EngineRefusal,
  loadEngine,
  type Operation,
  repairGraph,
  replayBatch,
  sameGraph,
} from "./engine";
import { type Transport, TransportError } from "./transport";

/** The canvas the session reads edits from and shows the local copy on. */
export interface View {
  /** The graph on the canvas, as JSON text with `nodes` and `edges`. */
  read(): string;
  /** Show this graph on the canvas. */
  show(graph: string): void;
  /** True while the canvas shows something other than the flow (history preview). */
  paused(): boolean;
}

export type EditKind = "edit" | "undo" | "redo";

export type Edit = {
  id: number;
  kind: EditKind;
  operations: Operation[];
  /** The engine's inverses, last operation first: what an undo sends. */
  undo: Operation[];
  /** The revision the session had when the user made the edit. */
  baseRevision: number;
  /** Send alone: the server refused a batch with it and nothing else changed. */
  solo: boolean;
};

export type FailedEdit = {
  edit: Edit;
  code: string;
  reason: string;
  /** The local copy that still held the edit, for a copy of the flow. */
  seen: string;
};

export type SessionStatus =
  | "joining"
  | "live"
  | "offline"
  | "read_only"
  | "unavailable"
  | "stopped";

export type SessionSnapshot = {
  status: SessionStatus;
  revision: number;
  pending: number;
  sending: boolean;
  failed: FailedEdit[];
  canUndo: boolean;
  canRedo: boolean;
  /** Why the canvas cannot be saved right now, if it cannot. */
  problem: string | null;
};

export type SessionEvent =
  | { type: "backup"; name: string }
  | { type: "failed"; edits: FailedEdit[] };

type InFlight = {
  requestId: string;
  edits: Edit[];
  baseRevision: number;
  operations: Operation[];
  attempts: number;
};

type SessionOptions = {
  flowId: string;
  transport: Transport;
  view: View;
  /** The revision the canvas was loaded at, if the load said. */
  loadedRevision?: number | null;
  pollMs?: number;
  hiddenPollMs?: number;
  /** How long after the last change the canvas is captured as an edit. */
  captureMs?: number;
  /** The first wait before a batch with no answer goes again; it doubles. */
  retryMs?: number;
  newRequestId?: () => string;
};

/** HTTP statuses a request is sent again for, with the same `request_id`. */
const RETRY_STATUSES = new Set([0, 401, 408, 425, 429, 500, 502, 503, 504]);
const MAX_RETRY_MS = 15000;

function randomRequestId(): string {
  return globalThis.crypto.randomUUID();
}

export class MultiplayerSession {
  readonly flowId: string;
  private readonly transport: Transport;
  private readonly view: View;
  private readonly loadedRevision: number | null;
  private readonly pollMs: number;
  private readonly hiddenPollMs: number;
  private readonly captureMs: number;
  private readonly retryMs: number;
  private readonly newRequestId: () => string;

  private status: SessionStatus = "joining";
  private revision = 0;
  private confirmed = "";
  private local = "";
  private inFlight: InFlight | null = null;
  private pending: Edit[] = [];
  private failed: FailedEdit[] = [];
  private undoStack: Edit[] = [];
  private redoStack: Edit[] = [];
  private problem: string | null = null;
  private dirty = false;
  private viewStale = false;
  private nextEditId = 1;

  private busy = false;
  private pollDue = false;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private pollTimer: ReturnType<typeof setTimeout> | null = null;
  private captureTimer: ReturnType<typeof setTimeout> | null = null;
  private listeners = new Set<(snapshot: SessionSnapshot) => void>();
  private eventListeners = new Set<(event: SessionEvent) => void>();
  private settledWaiters: (() => void)[] = [];
  private idleWaiters: (() => void)[] = [];

  constructor(options: SessionOptions) {
    this.flowId = options.flowId;
    this.transport = options.transport;
    this.view = options.view;
    this.loadedRevision = options.loadedRevision ?? null;
    this.pollMs = options.pollMs ?? 2000;
    this.hiddenPollMs = options.hiddenPollMs ?? 10000;
    this.captureMs = options.captureMs ?? 300;
    this.retryMs = options.retryMs ?? 1000;
    this.newRequestId = options.newRequestId ?? randomRequestId;
  }

  // --- Lifecycle ----------------------------------------------------------------

  /**
   * Join the flow: its latest revision, then the revisions after it.
   * Resolves `false` when the server has no multiplayer (501): the editor then
   * keeps saving whole flows.
   */
  async start(): Promise<boolean> {
    await loadEngine();
    let joined: { revision: number; data: string };
    try {
      joined = await this.transport.join(this.flowId);
    } catch (error) {
      if (error instanceof TransportError && error.status === 501) {
        this.setStatus("unavailable");
        return false;
      }
      throw error;
    }
    if (this.stopped) return false;
    this.confirmed = joined.data;
    this.revision = joined.revision;
    this.local = this.confirmed;
    const answer = await this.transport.revisionsAfter(
      this.flowId,
      this.revision,
    );
    if (this.stopped) return false;
    if (answer.retention_gap) {
      // Nothing is local yet: join again, with nothing to keep.
      return this.start();
    }
    this.applyRevisions(answer.revisions);
    this.local = this.confirmed;
    this.setStatus("live");
    // The canvas holds the flow it loaded, corrected on its way in. When that
    // load was at another revision, the canvas is stale and shows the joined
    // flow instead; otherwise the corrections stay, and go with the next edit.
    if (this.loadedRevision !== this.revision && !this.view.paused()) {
      this.view.show(this.local);
    }
    this.schedulePoll();
    return true;
  }

  stop(): void {
    this.setStatus("stopped");
    if (this.retryTimer) clearTimeout(this.retryTimer);
    if (this.pollTimer) clearTimeout(this.pollTimer);
    if (this.captureTimer) clearTimeout(this.captureTimer);
    this.retryTimer = this.pollTimer = this.captureTimer = null;
    this.resolveSettled();
  }

  private get stopped(): boolean {
    return this.status === "stopped";
  }

  get active(): boolean {
    return (
      this.status === "live" ||
      this.status === "offline" ||
      this.status === "read_only"
    );
  }

  subscribe(listener: (snapshot: SessionSnapshot) => void): () => void {
    this.listeners.add(listener);
    listener(this.snapshot());
    return () => this.listeners.delete(listener);
  }

  onEvent(listener: (event: SessionEvent) => void): () => void {
    this.eventListeners.add(listener);
    return () => this.eventListeners.delete(listener);
  }

  snapshot(): SessionSnapshot {
    return {
      status: this.status,
      revision: this.revision,
      pending: this.pending.length + (this.inFlight?.edits.length ?? 0),
      sending: this.inFlight !== null,
      failed: [...this.failed],
      canUndo: this.undoStack.length > 0,
      canRedo: this.redoStack.length > 0,
      problem: this.problem,
    };
  }

  /** True when every edit the user made is on the server. */
  get settled(): boolean {
    return !this.dirty && this.inFlight === null && this.pending.length === 0;
  }

  /** Resolves once every captured edit has an answer, or the session stops. */
  whenSettled(): Promise<void> {
    if (this.settledOrStuck()) return Promise.resolve();
    return new Promise((resolve) => this.settledWaiters.push(resolve));
  }

  // --- Edits from the canvas -------------------------------------------------------

  /** The canvas changed because the user did something; capture it soon. */
  markDirty(): void {
    this.dirty = true;
    if (this.captureTimer) clearTimeout(this.captureTimer);
    this.captureTimer = setTimeout(() => {
      this.captureTimer = null;
      this.captureIfDirty();
    }, this.captureMs);
  }

  /**
   * Turn the difference between the local copy and `graph` (the canvas by
   * default) into one pending edit, and send it when the loop is free.
   */
  capture(graph?: string): void {
    if (!this.active || this.view.paused()) return;
    if (this.status === "read_only") {
      this.dirty = false;
      return;
    }
    const target = graph ?? this.view.read();
    this.dirty = false;
    let operations: Operation[];
    try {
      operations = this.diffOrRepair(target);
    } catch (error) {
      // The canvas breaks a rule only the user can fix. The edit stays on the
      // canvas, unsent, and the next capture tries again.
      this.problem = messageOf(error);
      this.dirty = true;
      this.notify();
      return;
    }
    this.problem = null;
    if (operations.length === 0) {
      this.notify();
      return;
    }
    let applied: Applied;
    try {
      applied = applyBatch(this.local, operations);
    } catch (error) {
      this.problem = messageOf(error);
      this.dirty = true;
      this.notify();
      return;
    }
    this.local = applied.graph;
    const edit = this.newEdit("edit", operations, applied.undo);
    this.pending.push(edit);
    this.undoStack.push(edit);
    this.redoStack = [];
    this.notify();
    void this.pump();
  }

  undo(): void {
    if (!this.active || this.view.paused()) return;
    this.captureIfDirty();
    const edit = this.undoStack.pop();
    if (edit) this.applyLocally("undo", edit.undo, this.redoStack);
  }

  redo(): void {
    if (!this.active || this.view.paused()) return;
    this.captureIfDirty();
    const edit = this.redoStack.pop();
    if (edit) this.applyLocally("redo", edit.undo, this.undoStack);
  }

  /** The canvas shows the flow again after a history preview. */
  resume(): void {
    if (!this.active || this.view.paused()) return;
    this.viewStale = false;
    this.view.show(this.local);
  }

  // --- Whole-flow writes -------------------------------------------------------------

  /**
   * The version token of the flow at this session's revision, for a write
   * that takes `If-Match` (restore, version activation). The user's own edits
   * go to the server first, and the session catches up. Null when the flow
   * kept changing while the session read the token.
   */
  async versionToken(): Promise<string | null> {
    this.captureIfDirty();
    await this.whenSettled();
    for (let attempt = 0; attempt < 3; attempt += 1) {
      await this.pollNow();
      const head = await this.transport.flowToken(this.flowId);
      if (head.revision <= this.revision) return head.token;
    }
    return null;
  }

  // --- Failed-edits queue -----------------------------------------------------------

  /** Apply a failed edit again, on the flow as it is now. */
  retryFailed(index: number): boolean {
    const failed = this.failed[index];
    if (!failed || !this.active || this.view.paused()) return false;
    this.captureIfDirty();
    const before = this.local;
    try {
      const applied = applyBatch(this.local, failed.edit.operations);
      this.local = applied.graph;
      const edit = this.newEdit(
        failed.edit.kind,
        failed.edit.operations,
        applied.undo,
      );
      this.pending.push(edit);
      this.undoStack.push(edit);
      this.failed.splice(index, 1);
      this.showLocal(before);
      this.notify();
      void this.pump();
      return true;
    } catch (error) {
      this.failed[index] = { ...failed, ...reasonOf(error) };
      this.notify();
      return false;
    }
  }

  dismissFailed(index?: number): void {
    if (index === undefined) this.failed = [];
    else this.failed.splice(index, 1);
    this.notify();
  }

  /**
   * Save a new flow with the failed edits applied: the newest local copy that
   * held one of them, with the older failed edits replayed on it where they
   * still apply. Returns the new flow's name.
   */
  async copyWithFailedEdits(): Promise<string | null> {
    if (this.failed.length === 0) return null;
    const newest = this.failed[this.failed.length - 1];
    let graph = newest.seen;
    for (const failed of this.failed) {
      if (failed.seen === newest.seen) continue;
      try {
        graph = replayBatch(graph, failed.edit.operations);
      } catch {
        // It no longer applies to the copy either.
      }
    }
    return this.transport.createCopy(this.flowId, graph);
  }

  // --- The loop ---------------------------------------------------------------------

  /** Run the closed loop: send the next batch, or poll, one request at a time. */
  private async pump(): Promise<void> {
    if (this.busy || !this.active) return;
    this.busy = true;
    try {
      while (this.active) {
        if (!this.inFlight && this.pending.length > 0) {
          this.inFlight = this.nextBatch();
        }
        if (this.inFlight) {
          if (this.retryTimer) break;
          await this.send(this.inFlight);
          continue;
        }
        if (this.pollDue) {
          this.pollDue = false;
          await this.poll();
          continue;
        }
        break;
      }
    } catch (error) {
      // An answer the session cannot use. A batch in flight goes again with
      // its `request_id`; anything else waits for the next poll.
      console.error("Multiplayer session error", error);
      if (this.inFlight && !this.retryTimer) this.retryLater(this.inFlight);
    } finally {
      this.busy = false;
      this.notify();
      const waiters = this.idleWaiters;
      this.idleWaiters = [];
      for (const resolve of waiters) resolve();
    }
  }

  private nextBatch(): InFlight {
    // A solo edit goes alone; otherwise every pending edit up to the next solo one.
    const nextSolo = this.pending.findIndex((edit) => edit.solo);
    const edits =
      nextSolo === 0
        ? [this.pending[0]]
        : this.pending.slice(0, nextSolo === -1 ? undefined : nextSolo);
    this.pending = this.pending.slice(edits.length);
    return {
      requestId: this.newRequestId(),
      edits,
      baseRevision: this.revision,
      operations: edits.flatMap((edit) => edit.operations),
      attempts: 0,
    };
  }

  private async send(batch: InFlight): Promise<void> {
    let answer: Awaited<ReturnType<Transport["postOps"]>>;
    try {
      answer = await this.transport.postOps(this.flowId, {
        request_id: batch.requestId,
        base_revision: batch.baseRevision,
        operations: batch.operations,
      });
    } catch (error) {
      if (!(error instanceof TransportError)) throw error;
      if (RETRY_STATUSES.has(error.status)) {
        this.retryLater(batch);
        return;
      }
      if (error.status === 422) {
        await this.refused(batch, error);
        return;
      }
      if (error.status === 409 && error.code === "BASE_REVISION_AHEAD") {
        // The server is behind this session: its history was reset.
        this.inFlight = null;
        this.pending = [...batch.edits, ...this.pending];
        await this.backupAndJoin();
        return;
      }
      this.blocked(batch, error);
      return;
    }
    if (this.status === "offline") this.setStatus("live");
    this.inFlight = null;
    if (answer.start_revision === this.revision + 1) {
      // Nothing landed before this batch: the server applied it where this
      // session already had it.
      this.confirmed = replayBatch(this.confirmed, batch.operations);
      this.revision = answer.end_revision;
      if (answer.revision > this.revision) await this.catchUp();
    } else {
      // Other edits landed first; the revisions hold them and this batch.
      await this.catchUp();
    }
  }

  private retryLater(batch: InFlight): void {
    batch.attempts += 1;
    if (batch.attempts >= 2) this.setStatus("offline");
    const delay = Math.min(
      this.retryMs * 2 ** (batch.attempts - 1),
      MAX_RETRY_MS,
    );
    this.retryTimer = setTimeout(() => {
      this.retryTimer = null;
      void this.pump();
    }, delay);
  }

  /** The server refused the whole batch (422). */
  private async refused(batch: InFlight, error: TransportError): Promise<void> {
    this.inFlight = null;
    const latest = error.detail.latest_revision;
    // With no new revision, the server refused the batch on the flow this
    // session has, so the engines disagree on one of its edits. Each edit then
    // goes alone, and an edit refused alone fails.
    const nothingNew = typeof latest === "number" && latest <= this.revision;
    const back: Edit[] = [];
    const failed: FailedEdit[] = [];
    for (const edit of batch.edits) {
      if (nothingNew && (edit.solo || batch.edits.length === 1)) {
        failed.push({ edit, ...reasonOfDetail(error), seen: this.local });
      } else {
        edit.solo = edit.solo || nothingNew;
        back.push(edit);
      }
    }
    this.pending = [...back, ...this.pending];
    this.addFailed(failed);
    if (nothingNew) this.rebase();
    else await this.catchUp();
  }

  /** The server will not take edits from this session (403, 404, 423, 501, ...). */
  private blocked(batch: InFlight, error: TransportError): void {
    this.inFlight = null;
    const edits = [...batch.edits, ...this.pending];
    this.pending = [];
    const reason = reasonOfDetail(error);
    this.addFailed(
      edits.map((edit) => ({ edit, ...reason, seen: this.local })),
    );
    this.local = this.confirmed;
    this.viewStale = true;
    this.showLocal(this.local);
    if (error.status === 403 || error.status === 423) {
      this.problem = reason.reason;
      this.setStatus("read_only");
    } else {
      this.problem = reason.reason;
      this.setStatus("stopped");
    }
  }

  private async poll(): Promise<void> {
    try {
      await this.catchUp();
      if (this.status === "offline") this.setStatus("live");
    } catch (error) {
      if (error instanceof TransportError && RETRY_STATUSES.has(error.status)) {
        this.setStatus("offline");
        return;
      }
      throw error;
    }
  }

  /** Read the revisions after `revision`, apply them, and rebase the pending edits. */
  private async catchUp(): Promise<void> {
    const answer = await this.transport.revisionsAfter(
      this.flowId,
      this.revision,
    );
    if (answer.retention_gap) {
      await this.backupAndJoin();
      return;
    }
    if (this.applyRevisions(answer.revisions)) this.rebase();
  }

  /** Apply the revisions after `revision` to `confirmed`; true when any applied. */
  private applyRevisions(
    revisions: { revision: number; operations: Operation[] }[],
  ): boolean {
    let graph = this.confirmed;
    let revision = this.revision;
    for (const entry of revisions) {
      // A revision this session already has is skipped.
      if (entry.revision <= revision) continue;
      if (entry.revision !== revision + 1) break;
      graph = replayBatch(graph, entry.operations);
      revision = entry.revision;
    }
    if (revision === this.revision) return false;
    this.confirmed = graph;
    this.revision = revision;
    return true;
  }

  /**
   * Take back the pending edits, start from `confirmed`, and apply them again.
   * The edits the user has not captured yet go first, as one more edit.
   */
  private rebase(): void {
    this.captureIfDirty();
    const before = this.local;
    // What the canvas holds beyond the local copy, with no user edit in it:
    // the corrections the editor made when the flow opened.
    const corrections = this.view.paused()
      ? []
      : this.uncaptured(before, this.view.read());
    let graph = this.confirmed;
    const kept: Edit[] = [];
    const failed: FailedEdit[] = [];
    for (const edit of this.pending) {
      try {
        graph = applyBatch(graph, edit.operations).graph;
        kept.push(edit);
      } catch (error) {
        failed.push({ edit, ...reasonOf(error), seen: before });
      }
    }
    this.pending = kept;
    this.local = graph;
    this.addFailed(failed);
    if (this.view.paused()) {
      this.viewStale = this.viewStale || graph !== before;
      return;
    }
    if (graph === before && corrections.length === 0) return;
    let shown = graph;
    if (corrections.length > 0) {
      try {
        shown = applyBatch(graph, corrections).graph;
      } catch {
        shown = graph;
      }
    }
    this.view.show(shown);
  }

  private uncaptured(base: string, canvas: string): Operation[] {
    try {
      return diffGraphs(base, canvas);
    } catch {
      return [];
    }
  }

  /** Save the local copy as a new flow, then join the latest flow again. */
  private async backupAndJoin(): Promise<void> {
    this.captureIfDirty();
    const name = await this.transport.createCopy(this.flowId, this.local);
    this.emit({ type: "backup", name });
    const joined = await this.transport.join(this.flowId);
    this.confirmed = joined.data;
    this.revision = joined.revision;
    this.inFlight = null;
    this.pending = [];
    this.undoStack = [];
    this.redoStack = [];
    const answer = await this.transport.revisionsAfter(
      this.flowId,
      this.revision,
    );
    if (!answer.retention_gap) this.applyRevisions(answer.revisions);
    this.local = this.confirmed;
    this.viewStale = true;
    this.showLocal(this.local);
  }

  // --- Helpers ---------------------------------------------------------------------

  private diffOrRepair(target: string): Operation[] {
    if (sameGraph(this.local, target)) return [];
    try {
      return diffGraphs(this.local, target);
    } catch (error) {
      // An `auto` violation has one fix; the server would make the same one.
      const repaired = repairGraph(target, this.local);
      if (repaired === target) throw error;
      return diffGraphs(this.local, repaired);
    }
  }

  private captureIfDirty(): void {
    if (this.dirty) this.capture();
  }

  private applyLocally(
    kind: EditKind,
    operations: Operation[],
    stack: Edit[],
  ): void {
    if (operations.length === 0) return;
    const before = this.local;
    try {
      const applied = applyBatch(this.local, operations);
      this.local = applied.graph;
      const edit = this.newEdit(kind, operations, applied.undo);
      this.pending.push(edit);
      stack.push(edit);
      this.showLocal(before);
      this.notify();
      void this.pump();
    } catch (error) {
      // An undo can fail like any other edit.
      const edit = this.newEdit(kind, operations, []);
      this.addFailed([{ edit, ...reasonOf(error), seen: before }]);
    }
  }

  private showLocal(before: string): void {
    if (this.view.paused()) {
      this.viewStale = true;
      return;
    }
    if (this.local !== before || this.viewStale) {
      this.viewStale = false;
      this.view.show(this.local);
    }
  }

  private newEdit(
    kind: EditKind,
    operations: Operation[],
    undo: Operation[],
  ): Edit {
    return {
      id: this.nextEditId++,
      kind,
      operations,
      undo,
      baseRevision: this.revision,
      solo: false,
    };
  }

  private addFailed(failed: FailedEdit[]): void {
    if (failed.length === 0) return;
    const ids = new Set(failed.map((entry) => entry.edit.id));
    // An edit the server never applied leaves the undo and redo stacks.
    this.undoStack = this.undoStack.filter((edit) => !ids.has(edit.id));
    this.redoStack = this.redoStack.filter((edit) => !ids.has(edit.id));
    this.failed.push(...failed);
    this.emit({ type: "failed", edits: failed });
    this.notify();
  }

  schedulePoll(): void {
    if (this.pollTimer) clearTimeout(this.pollTimer);
    if (!this.active) return;
    const hidden =
      typeof document !== "undefined" && document.visibilityState === "hidden";
    this.pollTimer = setTimeout(
      () => {
        this.pollTimer = null;
        this.pollNow();
        this.schedulePoll();
      },
      hidden ? this.hiddenPollMs : this.pollMs,
    );
  }

  /**
   * Poll for remote edits as soon as the loop is free. Resolves when the loop
   * has run, so the poll is done unless the server could not be reached.
   */
  async pollNow(): Promise<void> {
    this.pollDue = true;
    if (this.busy) {
      await new Promise<void>((resolve) => this.idleWaiters.push(resolve));
      return;
    }
    await this.pump();
  }

  private setStatus(status: SessionStatus): void {
    if (this.status === "stopped") return;
    this.status = status;
    this.notify();
  }

  private settledOrStuck(): boolean {
    return (
      this.settled ||
      !this.active ||
      this.status === "read_only" ||
      this.problem !== null
    );
  }

  private resolveSettled(): void {
    const waiters = this.settledWaiters;
    this.settledWaiters = [];
    for (const resolve of waiters) resolve();
  }

  private notify(): void {
    if (this.settledOrStuck()) this.resolveSettled();
    const snapshot = this.snapshot();
    for (const listener of this.listeners) listener(snapshot);
  }

  private emit(event: SessionEvent): void {
    for (const listener of this.eventListeners) listener(event);
  }
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function reasonOf(error: unknown): { code: string; reason: string } {
  if (error instanceof EngineRefusal)
    return { code: error.code, reason: error.message };
  if (error instanceof TransportError) return reasonOfDetail(error);
  return { code: "FLOW_OPERATION_ERROR", reason: messageOf(error) };
}

function reasonOfDetail(error: TransportError): {
  code: string;
  reason: string;
} {
  const violations = error.detail.violations;
  const first =
    Array.isArray(violations) && violations.length > 0
      ? (violations[0] as { message?: unknown })
      : null;
  const reason =
    typeof first?.message === "string" ? first.message : error.message;
  return { code: error.code ?? `HTTP_${error.status}`, reason };
}
