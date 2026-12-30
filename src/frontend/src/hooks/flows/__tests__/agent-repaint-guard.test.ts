const checkFlowVersionMock = jest.fn();
let settleSaves: () => void = () => {};
let userEditedSinceLoad = false;

jest.mock("@/hooks/flows/use-check-flow-version", () => ({
  checkFlowVersion: (...args: unknown[]) => checkFlowVersionMock(...args),
}));

jest.mock("@/hooks/flows/use-autosave-flow", () => ({
  queueTail: () =>
    new Promise<void>((resolve) => {
      settleSaves = resolve;
    }),
}));

type Graph = { nodes: object[]; edges: object[] };
const placed = (x: number): Graph => ({
  nodes: [
    {
      id: "File-1",
      type: "genericNode",
      position: { x, y: 0 },
      data: {
        id: "File-1",
        type: "File",
        node: { display_name: "Read File", template: {} },
      },
    },
  ],
  edges: [],
});
let live: Graph = placed(0);
let saved: Graph = placed(0);

jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: { getState: () => ({ userEditedSinceLoad, ...live }) },
}));

jest.mock("@/stores/flowsManagerStore", () => ({
  __esModule: true,
  default: {
    getState: () => ({ currentFlow: { id: "flow-1", data: saved } }),
  },
}));

jest.mock("@/stores/authStore", () => ({
  __esModule: true,
  default: { getState: () => ({ userData: { id: "user-1" } }) },
}));

import useFlowConflictStore from "@/stores/flowConflictStore";
import { mayRepaintAgentChange } from "../agent-repaint-guard";

const standingConflict = (flowId: string) => ({
  flowId,
  author: { id: "user-1", username: "me" },
  isSelf: true,
  modifiedAt: null,
  expectedToken: "t1",
  currentToken: "t2",
  theirFlow: null,
});

async function decide(flowId = "flow-1"): Promise<boolean> {
  const verdict = mayRepaintAgentChange(flowId);
  settleSaves();
  return verdict;
}

describe("mayRepaintAgentChange", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    userEditedSinceLoad = false;
    live = placed(0);
    saved = placed(0);
    useFlowConflictStore.getState().clearConflict();
  });

  it("repaints a canvas that holds no edits of the person's", async () => {
    expect(await decide()).toBe(true);
    expect(checkFlowVersionMock).not.toHaveBeenCalled();
  });

  it("keeps the canvas while a refused save holds the person's work in a conflict", async () => {
    useFlowConflictStore.getState().setConflict(standingConflict("flow-1"));

    expect(await decide()).toBe(false);
    expect(checkFlowVersionMock).not.toHaveBeenCalled();
  });

  it("repaints once every edit of the person's is saved", async () => {
    userEditedSinceLoad = true;
    live = placed(120);
    saved = placed(120);

    expect(await decide()).toBe(true);
    expect(checkFlowVersionMock).not.toHaveBeenCalled();
  });

  it("raises a conflict instead of dropping an edit the person has not saved", async () => {
    userEditedSinceLoad = true;
    live = placed(120);
    checkFlowVersionMock.mockResolvedValueOnce({ outcome: "conflict" });

    expect(await decide()).toBe(false);
    expect(checkFlowVersionMock).toHaveBeenCalledWith("flow-1", "user-1");
  });

  it("keeps an unsaved edit even when the server shows nothing new", async () => {
    userEditedSinceLoad = true;
    live = placed(120);
    checkFlowVersionMock.mockResolvedValueOnce({ outcome: "current" });

    expect(await decide()).toBe(false);
  });

  it("decides only after the person's queued saves have answered", async () => {
    const verdict = mayRepaintAgentChange("flow-1");
    // A refused save registers its conflict when it answers.
    useFlowConflictStore.getState().setConflict(standingConflict("flow-1"));
    settleSaves();

    expect(await verdict).toBe(false);
  });

  it("ignores a conflict that belongs to another flow", async () => {
    useFlowConflictStore.getState().setConflict(standingConflict("flow-2"));

    expect(await decide()).toBe(true);
  });
});
