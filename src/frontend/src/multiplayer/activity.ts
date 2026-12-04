import type { RecordedOperation, RevisionActor } from "@/types/flow/revision";
import { changesFrom } from "@/utils/flow-operations/changes";

export const ACTIVE_EDIT_WINDOW_MS = 30_000;
const HIGHLIGHT_WINDOW_MS = 6_000;

export type TimedOperation = RecordedOperation & { editedAt: string };

type RecentEditor = RevisionActor & { expiresAt: number };
export type LiveHighlight = { actor: RevisionActor; expiresAt: number };

export type FlowActivitySnapshot = {
  flowId: string;
  editors: readonly RecentEditor[];
  nodes: ReadonlyMap<string, LiveHighlight>;
  edges: ReadonlyMap<string, LiveHighlight>;
  fields: ReadonlyMap<string, ReadonlyMap<string, LiveHighlight>>;
};

/** Tracks recent committed edits as view state, separate from the saved graph. */
export class FlowActivity {
  private editors = new Map<string, RecentEditor>();
  private nodes = new Map<string, LiveHighlight>();
  private edges = new Map<string, LiveHighlight>();
  private fields = new Map<string, Map<string, LiveHighlight>>();
  private timer: ReturnType<typeof setTimeout> | undefined;

  constructor(
    private readonly flowId: string,
    private readonly publish: (snapshot: FlowActivitySnapshot) => void,
  ) {}

  reset(initial: TimedOperation[]): void {
    this.editors.clear();
    this.nodes.clear();
    this.edges.clear();
    this.fields.clear();
    const now = Date.now();
    for (const entry of initial) this.noteEditor(entry, now);
    this.refresh();
  }

  receive(revisions: TimedOperation[], localActorId?: string): void {
    const now = Date.now();
    for (const entry of revisions) {
      const editor = this.noteEditor(entry, now);
      if (!editor) continue;

      const actor = { id: editor.id, username: editor.username };
      const remote: LiveHighlight | undefined =
        actor.id === localActorId
          ? undefined
          : {
              actor,
              expiresAt: Math.min(editor.expiresAt, now + HIGHLIGHT_WINDOW_MS),
            };
      const changes = changesFrom([entry]);
      for (const { id } of changes.removedNodes) {
        this.nodes.delete(id);
        this.fields.delete(id);
      }
      for (const { id } of changes.removedEdges) this.edges.delete(id);

      for (const [id, change] of changes.nodes) {
        if (change.added) this.fields.delete(id);
        this.setHighlight(this.nodes, id, remote);
        if (change.fields.size > 0) {
          const fields = this.fields.get(id) ?? new Map();
          for (const name of change.fields.keys()) {
            this.setHighlight(fields, name, remote);
          }
          this.fields.set(id, fields);
        }
      }
      for (const id of changes.edges.keys()) {
        this.setHighlight(this.edges, id, remote);
      }
    }
    this.refresh();
  }

  stop(): void {
    clearTimeout(this.timer);
    this.timer = undefined;
  }

  private noteEditor(
    entry: TimedOperation,
    now: number,
  ): RecentEditor | undefined {
    const id = entry.actor.id;
    const time = Date.parse(entry.editedAt);
    if (!id || !Number.isFinite(time)) return undefined;
    // A small difference between the server and browser clocks must not
    // make an edit stay active for longer than the configured window.
    const expiresAt = Math.min(time, now) + ACTIVE_EDIT_WINDOW_MS;
    if (expiresAt <= now) return undefined;
    const editor = { id, username: entry.actor.username, expiresAt };
    if ((this.editors.get(id)?.expiresAt ?? 0) <= expiresAt) {
      this.editors.set(id, editor);
    }
    return editor;
  }

  private setHighlight(
    highlights: Map<string, LiveHighlight>,
    id: string,
    highlight: LiveHighlight | undefined,
  ): void {
    if (highlight) highlights.set(id, highlight);
    else highlights.delete(id);
  }

  refresh(): void {
    this.stop();
    const now = Date.now();
    let nextExpiry = Infinity;
    const prune = (entries: Map<string, { expiresAt: number }>) => {
      for (const [id, entry] of entries) {
        if (entry.expiresAt <= now) entries.delete(id);
        else nextExpiry = Math.min(nextExpiry, entry.expiresAt);
      }
    };
    prune(this.editors);
    prune(this.nodes);
    prune(this.edges);
    for (const [id, entries] of this.fields) {
      prune(entries);
      if (entries.size === 0) this.fields.delete(id);
    }
    this.publish({
      flowId: this.flowId,
      editors: [...this.editors.values()].sort(
        (a, b) => b.expiresAt - a.expiresAt,
      ),
      nodes: new Map(this.nodes),
      edges: new Map(this.edges),
      fields: new Map(
        Array.from(this.fields, ([id, entries]) => [id, new Map(entries)]),
      ),
    });
    if (Number.isFinite(nextExpiry)) {
      this.timer = setTimeout(() => this.refresh(), nextExpiry - now);
    }
  }
}
