import { act, renderHook } from "@testing-library/react";

const invalidateQueriesMock = jest.fn();
jest.mock("@tanstack/react-query", () => ({
  useQueryClient: () => ({ invalidateQueries: invalidateQueriesMock }),
}));

const apiPostMock = jest.fn();
jest.mock("@/controllers/API/api", () => ({
  api: { post: (...args: unknown[]) => apiPostMock(...args) },
}));
jest.mock("@/controllers/API/helpers/constants", () => ({
  getURL: () => "/api/v1/flows",
}));

const applyFlowToCanvasMock = jest.fn();
jest.mock("@/hooks/flows/use-apply-flow-to-canvas", () => ({
  __esModule: true,
  default: () => applyFlowToCanvasMock,
}));

const setSuccessDataMock = jest.fn();
const setErrorDataMock = jest.fn();
jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (selector: (state: object) => unknown) =>
    selector({
      setSuccessData: setSuccessDataMock,
      setErrorData: setErrorDataMock,
    }),
}));

// The fixes the preview made: it dropped the revision's broken edge.
let previewFixes: unknown[] = [];
const clearPreviewMock = jest.fn();
jest.mock("@/stores/versionPreviewStore", () => {
  const store = (selector: (state: object) => unknown) =>
    selector({ clearPreview: clearPreviewMock });
  return {
    __esModule: true,
    default: Object.assign(store, {
      setState: jest.fn(),
      getState: () => ({ previewFixes }),
    }),
  };
});

const registerConflictMock = jest.fn();
jest.mock("@/hooks/flows/use-register-conflict", () => ({
  __esModule: true,
  default: () => registerConflictMock,
  reviewedVersionHeaders: (flowId: string) => ({
    "If-Match": `token-of-${flowId}`,
  }),
}));

// The live multiplayer session of the flow, if any.
type FakeSession = { versionToken: jest.Mock; pollNow: jest.Mock };
let session: FakeSession | null = null;
jest.mock("@/stores/multiplayerStore", () => ({
  liveSession: () => session,
}));

import useFlowHistoryRepairStore from "@/stores/flowHistoryRepairStore";
import useRestoreRevision from "../use-restore-revision";

/** Wait until the restore asks the user about the server's fixes. */
async function waitForProblem() {
  for (let i = 0; i < 50; i += 1) {
    if (useFlowHistoryRepairStore.getState().problem) return;
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
  throw new Error("the restore did not ask about the fixes");
}

const URL = "/api/v1/flows/flow-1/revisions/7/restore";

function refused(violations: { resolution: string; message: string }[]) {
  return {
    response: {
      status: 422,
      data: {
        detail: {
          code: "FLOW_GRAPH_INVALID",
          message: "The submitted flow breaks the flow graph rules.",
          violations: violations.map((violation) => ({
            code: "EDGE_HANDLE_NOT_FOUND",
            path: ["edges", 0],
            edge_id: "e",
            ...violation,
          })),
        },
      },
    },
  };
}

async function restore() {
  const { result } = renderHook(() => useRestoreRevision("flow-1"));
  await act(async () => {
    await result.current.restore(7);
  });
}

describe("useRestoreRevision", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    session = null;
    // The preview dropped the broken edge "e" and respelled the handles of
    // "fine", which breaks no rule.
    previewFixes = [
      { type: "delete_edges", ids: ["e", "fine"] },
      {
        type: "add_edges",
        edges: [{ id: "fine", source: "a", target: "b", sourceHandle: "s" }],
      },
    ];
  });

  it("restores without sending fixes", async () => {
    apiPostMock.mockResolvedValueOnce({ data: { id: "flow-1" } });

    await restore();

    expect(apiPostMock).toHaveBeenCalledTimes(1);
    expect(apiPostMock.mock.calls[0][0]).toBe(URL);
    expect(apiPostMock.mock.calls[0][1]).not.toHaveProperty("fixes");
    expect(applyFlowToCanvasMock).toHaveBeenCalledWith({ id: "flow-1" });
    expect(setSuccessDataMock).toHaveBeenCalledWith({
      title: "Version restored",
    });
  });

  it("resends a restore the client must fix with the preview's fixes for the flagged edges", async () => {
    apiPostMock
      .mockRejectedValueOnce(
        refused([{ resolution: "manual", message: "edge e: no output gone" }]),
      )
      .mockResolvedValueOnce({ data: { id: "flow-1" } });

    await restore();

    expect(apiPostMock).toHaveBeenCalledTimes(2);
    const [url, body] = apiPostMock.mock.calls[1];
    expect(url).toBe(URL);
    expect(body.fixes).toEqual([{ type: "delete_edges", ids: ["e"] }]);
    expect(applyFlowToCanvasMock).toHaveBeenCalledWith({ id: "flow-1" });
    expect(setSuccessDataMock).toHaveBeenCalledWith({
      title:
        "Version restored without the connections its components no longer have",
      list: ["edge e: no output gone"],
    });
  });

  it("sends the token the editor built on as If-Match", async () => {
    apiPostMock.mockResolvedValueOnce({ data: { id: "flow-1" } });

    await restore();

    expect(apiPostMock.mock.calls[0][2]).toEqual({
      headers: { "If-Match": "token-of-flow-1" },
    });
  });

  it("handles a restore over newer work as a conflict, not an error", async () => {
    const detail = {
      code: "flow_version_conflict",
      modified_by: { id: "u2", username: "bob" },
    };
    apiPostMock.mockRejectedValueOnce({
      response: { status: 409, data: { detail } },
    });

    await restore();

    expect(apiPostMock).toHaveBeenCalledTimes(1);
    expect(clearPreviewMock).toHaveBeenCalled();
    expect(registerConflictMock).toHaveBeenCalledWith("flow-1", detail);
    expect(setErrorDataMock).not.toHaveBeenCalled();
    expect(applyFlowToCanvasMock).not.toHaveBeenCalled();
  });

  it("asks before the server's fixes, then resends with them and the preview's edge fixes", async () => {
    apiPostMock
      .mockRejectedValueOnce(
        refused([
          { resolution: "manual", message: "edge e: no output gone" },
          { resolution: "auto", message: "list item must have a __pos__" },
        ]),
      )
      .mockResolvedValueOnce({ data: { id: "flow-1" } });
    const { result } = renderHook(() => useRestoreRevision("flow-1"));

    let restoring: Promise<void> = Promise.resolve();
    await act(async () => {
      restoring = result.current.restore(7);
      await waitForProblem();
    });
    const problem = useFlowHistoryRepairStore.getState().problem;
    expect(problem?.action).toBe("restore");
    expect(apiPostMock).toHaveBeenCalledTimes(1);

    await act(async () => {
      await problem?.repair();
      useFlowHistoryRepairStore.getState().setProblem(null);
      await restoring;
    });

    expect(apiPostMock).toHaveBeenCalledTimes(2);
    expect(apiPostMock.mock.calls[1][1]).toEqual({
      fixes: [{ type: "delete_edges", ids: ["e"] }],
      repair_invalid_graph: true,
    });
    expect(applyFlowToCanvasMock).toHaveBeenCalledWith({ id: "flow-1" });
  });

  it("does not restore when the user declines the server's fixes", async () => {
    apiPostMock.mockRejectedValueOnce(
      refused([
        { resolution: "auto", message: "list item must have a __pos__" },
      ]),
    );
    const { result } = renderHook(() => useRestoreRevision("flow-1"));

    let restoring: Promise<void> = Promise.resolve();
    await act(async () => {
      restoring = result.current.restore(7);
      await waitForProblem();
    });
    await act(async () => {
      useFlowHistoryRepairStore.getState().setProblem(null);
      await restoring;
    });

    expect(apiPostMock).toHaveBeenCalledTimes(1);
    expect(setErrorDataMock).not.toHaveBeenCalled();
    expect(clearPreviewMock).not.toHaveBeenCalled();
    expect(result.current.isRestoring).toBe(false);
  });

  it("does not resend when the preview fixed nothing", async () => {
    previewFixes = [];
    apiPostMock.mockRejectedValueOnce(
      refused([{ resolution: "manual", message: "edge e: no output gone" }]),
    );

    await restore();

    expect(apiPostMock).toHaveBeenCalledTimes(1);
    expect(setErrorDataMock).toHaveBeenCalledTimes(1);
  });

  it("reports a resend that is refused again", async () => {
    apiPostMock
      .mockRejectedValueOnce(
        refused([{ resolution: "manual", message: "edge e: no output gone" }]),
      )
      .mockRejectedValueOnce(
        refused([{ resolution: "manual", message: "edge g: target taken" }]),
      );

    await restore();

    expect(apiPostMock).toHaveBeenCalledTimes(2);
    expect(applyFlowToCanvasMock).not.toHaveBeenCalled();
    expect(setSuccessDataMock).not.toHaveBeenCalled();
    expect(setErrorDataMock).toHaveBeenCalledTimes(1);
  });

  describe("in a multiplayer session", () => {
    beforeEach(() => {
      session = {
        versionToken: jest.fn().mockResolvedValue("session-token"),
        pollNow: jest.fn().mockResolvedValue(undefined),
      };
    });

    it("sends the token at the session's revision and shows the restore through the session", async () => {
      apiPostMock.mockResolvedValueOnce({ data: { id: "flow-1" } });

      await restore();

      expect(apiPostMock.mock.calls[0][2]).toEqual({
        headers: { "If-Match": "session-token" },
      });
      expect(session?.pollNow).toHaveBeenCalled();
      expect(applyFlowToCanvasMock).not.toHaveBeenCalled();
      expect(setSuccessDataMock).toHaveBeenCalledWith({
        title: "Version restored",
      });
    });

    it("does not restore when the flow kept changing while it read the token", async () => {
      session?.versionToken.mockResolvedValueOnce(null);

      await restore();

      expect(apiPostMock).not.toHaveBeenCalled();
      expect(setErrorDataMock).toHaveBeenCalledWith({
        title:
          "The flow kept changing while the restore was prepared. Try again.",
      });
    });

    it("keeps the preview open on a conflict, with no conflict banner", async () => {
      apiPostMock.mockRejectedValueOnce({
        response: {
          status: 409,
          data: { detail: { code: "flow_version_conflict" } },
        },
      });

      await restore();

      expect(registerConflictMock).not.toHaveBeenCalled();
      expect(clearPreviewMock).not.toHaveBeenCalled();
      expect(setErrorDataMock).toHaveBeenCalledWith({
        title:
          "Someone changed the flow while you were previewing. Look at the latest changes, then restore again.",
      });
    });
  });
});
