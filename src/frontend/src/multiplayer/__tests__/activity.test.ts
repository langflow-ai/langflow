import { getFlowRevisions } from "@/controllers/API/queries/flow-revisions/use-get-flow-revisions";
import type { RevisionEntry, RevisionPage } from "@/types/flow/revision";
import { FlowActivity, type FlowActivitySnapshot } from "../activity";
import { ActivityHistory, loadRecentEdits } from "../activity-history";

jest.mock(
  "@/controllers/API/queries/flow-revisions/use-get-flow-revisions",
  () => ({
    getFlowRevisions: jest.fn(),
  }),
);

const alice = { id: "alice-id", username: "Alice" };
const bo = { id: "bo-id", username: "Bo" };
const now = Date.parse("2026-12-04T22:00:00Z");

function edit(revision: number, actor = alice, editedAt = now) {
  return {
    revision,
    actor,
    request_id: String(revision),
    editedAt: new Date(editedAt).toISOString(),
    operation: {
      type: "update_nodes",
      updates: [
        { id: "node", path: ["data", "node", "template", "prompt", "value"] },
      ],
    },
  };
}

function history(
  entries: RevisionEntry[],
  nextBefore: number | null = null,
): RevisionPage {
  return {
    flow_id: "flow",
    latest_revision: 13,
    current_revision: 13,
    earliest_revision: 1,
    next_before: nextBefore,
    entries,
  };
}

function entry(
  start: number,
  end: number,
  operations: ReturnType<typeof edit>[],
): RevisionEntry {
  return {
    id: `entry-${start}`,
    start_revision: start,
    end_revision: end,
    created_at: operations[0].editedAt,
    actors: [alice, bo],
    request_ids: [],
    versions: [],
    operations,
  };
}

describe("collaborator edit attribution", () => {
  beforeEach(() => jest.useFakeTimers({ now }));
  afterEach(() => jest.useRealTimers());

  it("reads across history pages and uses each operation's author", async () => {
    const getRevisions = jest
      .fn<Promise<RevisionPage>, [string, number?, number?, boolean?]>()
      .mockResolvedValueOnce(
        history([entry(11, 13, [edit(11, alice), edit(12, bo), edit(13)])], 11),
      )
      .mockResolvedValueOnce(history([entry(9, 10, [edit(9), edit(10, bo)])]));

    const edits = await loadRecentEdits("flow", 12, 9, getRevisions);

    expect(getRevisions.mock.calls).toEqual([
      ["flow", 13, 3, true],
      ["flow", 11, 3, true],
    ]);
    expect(edits.map(({ revision, actor }) => [revision, actor.id])).toEqual([
      [10, bo.id],
      [11, alice.id],
      [12, bo.id],
    ]);
  });

  it("retries a failed read while graph revisions continue to advance", async () => {
    const getRevisions = jest.mocked(getFlowRevisions);
    getRevisions
      .mockReset()
      .mockRejectedValueOnce(new Error("Temporary connection failure"))
      .mockResolvedValueOnce(history([entry(1, 2, [edit(1), edit(2, bo)])]));
    const update = jest.fn();
    const tracker = new ActivityHistory("flow", update);
    tracker.observe(1);
    await jest.advanceTimersByTimeAsync(0);
    tracker.observe(2);
    expect(getRevisions).toHaveBeenCalledTimes(1);

    await jest.advanceTimersByTimeAsync(1_000);

    expect(getRevisions.mock.calls).toEqual([
      ["flow", 2, 50, true],
      ["flow", 3, 50, true],
    ]);
    expect(update).toHaveBeenLastCalledWith([edit(1), edit(2, bo)], true);
    tracker.stop();
  });

  it("marks remote nodes, fields, and edges and expires them separately from activity", () => {
    let snapshot: FlowActivitySnapshot;
    const tracker = new FlowActivity("flow", (next) => {
      snapshot = next;
    });
    tracker.reset([edit(1)]);

    expect(snapshot!.editors.map(({ id }) => id)).toEqual([alice.id]);
    expect(snapshot!.nodes.size).toBe(0);

    tracker.receive(
      [
        edit(2, bo),
        {
          ...edit(3, bo),
          operation: { type: "add_edges", edges: [{ id: "edge" }] },
        },
      ],
      alice.id,
    );
    expect(snapshot!.nodes.get("node")?.actor).toEqual(bo);
    expect(snapshot!.fields.get("node")?.get("prompt")?.actor).toEqual(bo);
    expect(snapshot!.fields.get("node")?.has("untouched")).toBe(false);
    expect(snapshot!.edges.get("edge")?.actor).toEqual(bo);

    jest.advanceTimersByTime(6_000);
    expect(snapshot!.nodes.size).toBe(0);
    expect(snapshot!.fields.size).toBe(0);
    expect(snapshot!.edges.size).toBe(0);
    expect(snapshot!.editors).toHaveLength(2);

    jest.advanceTimersByTime(24_000);
    expect(snapshot!.editors).toHaveLength(0);
    tracker.stop();
  });

  it("does not mark a local edit as incoming and removes marks for a deleted node", () => {
    let snapshot: FlowActivitySnapshot;
    const tracker = new FlowActivity("flow", (next) => {
      snapshot = next;
    });
    tracker.receive([edit(1), edit(2, bo)], bo.id);

    expect(snapshot!.nodes.size).toBe(0);
    expect(snapshot!.fields.size).toBe(0);
    expect(snapshot!.editors).toHaveLength(2);

    tracker.receive([edit(3)], bo.id);
    tracker.receive(
      [
        {
          ...edit(4),
          operation: { type: "delete_nodes", ids: ["node"] },
        },
      ],
      bo.id,
    );
    expect(snapshot!.nodes.size).toBe(0);
    expect(snapshot!.fields.size).toBe(0);
    tracker.stop();
  });
});
