import { act, renderHook } from "@testing-library/react";

// ---------------------------------------------------------------------------
// Mocks — hoisted before imports
// ---------------------------------------------------------------------------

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
  default: (selector: (state: Record<string, unknown>) => unknown) =>
    selector({
      setSuccessData: setSuccessDataMock,
      setErrorData: setErrorDataMock,
    }),
}));

const clearPreviewMock = jest.fn();
const setPreviewStateMock = jest.fn();
jest.mock("@/stores/versionPreviewStore", () => {
  const store = (selector: (state: object) => unknown) =>
    selector({ clearPreview: clearPreviewMock });
  const getState = () => ({
    clearPreview: clearPreviewMock,
    didRestore: false,
    // The preview dropped the broken edge "e" and respelled the handles of
    // "fine", which breaks no rule.
    previewFixes: [
      { type: "delete_edges", ids: ["e", "fine"] },
      {
        type: "add_edges",
        edges: [{ id: "fine", source: "a", target: "b", sourceHandle: "s" }],
      },
    ],
  });
  const setState = (...args: unknown[]) => setPreviewStateMock(...args);
  return {
    __esModule: true,
    default: Object.assign(store, { getState, setState }),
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

// ---------------------------------------------------------------------------
// Import hook AFTER all mocks are set up
// ---------------------------------------------------------------------------

// The live multiplayer session of the flow, if any.
type FakeSession = { versionToken: jest.Mock; pollNow: jest.Mock };
let session: FakeSession | null = null;
jest.mock("@/stores/multiplayerStore", () => ({
  liveSession: () => session,
}));

import useFlowHistoryRepairStore from "@/stores/flowHistoryRepairStore";
import useRestoreVersion from "../use-restore-version";

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("useRestoreVersion", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    session = null;
  });

  it("calls activate endpoint, applies flow, clears preview, and shows success", async () => {
    const flowData = {
      id: "flow-1",
      data: { nodes: [{ id: "n1" }], edges: [{ id: "e1" }] },
    };
    apiPostMock.mockResolvedValueOnce({ data: flowData });

    const { result } = renderHook(() => useRestoreVersion("flow-1"));

    await act(async () => {
      await result.current.restore("entry-1");
    });

    // Should POST to the activate endpoint
    expect(apiPostMock).toHaveBeenCalledWith(
      "/api/v1/flows/flow-1/versions/entry-1/activate",
      null,
      {
        params: { save_draft: true },
        headers: { "If-Match": "token-of-flow-1" },
      },
    );

    // Should invalidate version queries
    expect(invalidateQueriesMock).toHaveBeenCalledWith({
      queryKey: ["useGetFlowVersions"],
    });

    // Should apply the flow to canvas (without ?? [] fallback — uses real data)
    expect(applyFlowToCanvasMock).toHaveBeenCalledWith(flowData);

    // Should signal didRestore before clearing preview
    expect(setPreviewStateMock).toHaveBeenCalledWith({ didRestore: true });

    // Should clear the preview
    expect(clearPreviewMock).toHaveBeenCalled();

    // Should show success
    expect(setSuccessDataMock).toHaveBeenCalledWith({
      title: "Version restored",
    });

    // isRestoring should be false after completion
    expect(result.current.isRestoring).toBe(false);
  });

  it("should send the persisted token when restoring a repaired flow", async () => {
    apiPostMock.mockResolvedValueOnce({
      data: { id: "flow-1", data: { nodes: [], edges: [] } },
    });
    const { result } = renderHook(() =>
      useRestoreVersion("flow-1", "persisted-token"),
    );

    await act(async () => {
      await result.current.restore("historical-entry");
    });

    expect(apiPostMock).toHaveBeenCalledWith(
      "/api/v1/flows/flow-1/versions/historical-entry/activate",
      null,
      {
        params: { save_draft: true },
        headers: { "If-Match": "persisted-token" },
      },
    );
  });

  it("should use the refreshed persisted token after the flow is saved", async () => {
    apiPostMock.mockResolvedValueOnce({
      data: { id: "flow-1", data: { nodes: [], edges: [] } },
    });
    const { result, rerender } = renderHook(
      ({ token }) => useRestoreVersion("flow-1", token),
      { initialProps: { token: "old-token" } },
    );
    rerender({ token: "current-token" });

    await act(async () => {
      await result.current.restore("historical-entry");
    });

    expect(apiPostMock.mock.calls[0][2].headers).toEqual({
      "If-Match": "current-token",
    });
  });

  it("should keep the reviewed token when retrying a busy activation", async () => {
    apiPostMock.mockRejectedValueOnce({ response: { status: 503 } });
    apiPostMock.mockResolvedValueOnce({
      data: { id: "flow-1", data: { nodes: [], edges: [] } },
    });
    const { result } = renderHook(() =>
      useRestoreVersion("flow-1", "reviewed-token"),
    );

    await act(async () => {
      await result.current.restore("historical-entry");
    });

    expect(apiPostMock).toHaveBeenCalledTimes(2);
    for (const [, , config] of apiPostMock.mock.calls) {
      expect(config.headers).toEqual({ "If-Match": "reviewed-token" });
    }
  });

  // A 409 version conflict opens the conflict dialog instead (see below).
  it.each([
    [428, "flow_version_required", "Reload the flow before restoring it"],
  ])(
    "shows structured %s conflicts and leaves the canvas unchanged",
    async (status, code, message) => {
      apiPostMock.mockRejectedValueOnce({
        response: {
          status,
          data: { detail: { code, message, flow_id: "flow-1" } },
        },
      });
      const onSuccess = jest.fn();
      const { result } = renderHook(() =>
        useRestoreVersion("flow-1", "stale-token"),
      );

      await act(async () => {
        await result.current.restore("historical-entry", { onSuccess });
      });

      expect(apiPostMock).toHaveBeenCalledTimes(1);
      expect(applyFlowToCanvasMock).not.toHaveBeenCalled();
      expect(clearPreviewMock).not.toHaveBeenCalled();
      expect(onSuccess).not.toHaveBeenCalled();
      expect(setErrorDataMock).toHaveBeenCalledWith({
        title: "Failed to restore version",
        list: [message],
      });
    },
  );

  it.each([
    { response: { data: { detail: {} } } },
    { response: { data: { detail: { message: 42 } } } },
    { response: { data: { detail: ["invalid detail"] } } },
  ])(
    "shows a translated fallback for malformed error detail (%p)",
    async (error) => {
      apiPostMock.mockRejectedValueOnce(error);
      const { result } = renderHook(() => useRestoreVersion("flow-1"));

      await act(async () => {
        await result.current.restore("historical-entry");
      });

      expect(setErrorDataMock).toHaveBeenCalledWith({
        title: "Failed to restore version",
        list: ["Something went wrong, please try again"],
      });
      expect(applyFlowToCanvasMock).not.toHaveBeenCalled();
    },
  );

  it.each([undefined, null])(
    "should send the token the editor built on when the token is %s",
    async (token) => {
      apiPostMock.mockResolvedValueOnce({
        data: { id: "flow-1", data: { nodes: [], edges: [] } },
      });
      const { result } = renderHook(() => useRestoreVersion("flow-1", token));

      await act(async () => {
        await result.current.restore("historical-entry");
      });

      expect(apiPostMock.mock.calls[0][2].headers).toEqual({
        "If-Match": "token-of-flow-1",
      });
    },
  );

  it("resends a version refused for edges the client fixes with the preview's fixes for them", async () => {
    const flowData = { id: "flow-1", data: { nodes: [], edges: [] } };
    apiPostMock
      .mockRejectedValueOnce({
        response: {
          status: 422,
          data: {
            detail: {
              code: "FLOW_GRAPH_INVALID",
              message: "The submitted flow breaks the flow graph rules.",
              violations: [
                {
                  code: "EDGE_HANDLE_INVALID",
                  path: ["edges", 0],
                  edge_id: "e",
                  message:
                    "edge 'e': sourceHandle must be an escaped JSON object",
                  resolution: "manual",
                },
              ],
            },
          },
        },
      })
      .mockResolvedValueOnce({ data: flowData });

    const { result } = renderHook(() => useRestoreVersion("flow-1"));
    await act(async () => {
      await result.current.restore("entry-1");
    });

    expect(apiPostMock).toHaveBeenCalledTimes(2);
    expect(apiPostMock.mock.calls[1]).toEqual([
      "/api/v1/flows/flow-1/versions/entry-1/activate",
      { fixes: [{ type: "delete_edges", ids: ["e"] }] },
      {
        params: { save_draft: true },
        headers: { "If-Match": "token-of-flow-1" },
      },
    ]);
    expect(applyFlowToCanvasMock).toHaveBeenCalledWith(flowData);
    expect(setSuccessDataMock).toHaveBeenCalledWith({
      title:
        "Version restored without the connections its components no longer have",
      list: ["edge 'e': sourceHandle must be an escaped JSON object"],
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

    const { result } = renderHook(() => useRestoreVersion("flow-1"));
    await act(async () => {
      await result.current.restore("entry-1");
    });

    expect(apiPostMock).toHaveBeenCalledTimes(1);
    expect(clearPreviewMock).toHaveBeenCalled();
    expect(registerConflictMock).toHaveBeenCalledWith("flow-1", detail);
    expect(setErrorDataMock).not.toHaveBeenCalled();
    expect(applyFlowToCanvasMock).not.toHaveBeenCalled();
  });

  it("calls onSuccess callback after successful restore", async () => {
    apiPostMock.mockResolvedValueOnce({
      data: { id: "flow-1", data: { nodes: [{ id: "n1" }], edges: [] } },
    });
    const onSuccessMock = jest.fn();

    const { result } = renderHook(() => useRestoreVersion("flow-1"));

    await act(async () => {
      await result.current.restore("entry-1", { onSuccess: onSuccessMock });
    });

    expect(onSuccessMock).toHaveBeenCalled();
  });

  it("shows error when API returns null data", async () => {
    apiPostMock.mockResolvedValueOnce({
      data: { id: "flow-1", data: null },
    });

    const { result } = renderHook(() => useRestoreVersion("flow-1"));

    await act(async () => {
      await result.current.restore("entry-1");
    });

    // Should NOT apply to canvas
    expect(applyFlowToCanvasMock).not.toHaveBeenCalled();

    // Should show error with our guard message
    expect(setErrorDataMock).toHaveBeenCalledWith({
      title: "Failed to restore version",
      list: ["Restored version contains no flow data"],
    });

    expect(result.current.isRestoring).toBe(false);
  });

  it("shows API error detail when API call fails", async () => {
    apiPostMock.mockRejectedValueOnce({
      response: { data: { detail: "Version not found" } },
    });

    const { result } = renderHook(() => useRestoreVersion("flow-1"));

    await act(async () => {
      await result.current.restore("entry-1");
    });

    expect(applyFlowToCanvasMock).not.toHaveBeenCalled();

    expect(setErrorDataMock).toHaveBeenCalledWith({
      title: "Failed to restore version",
      list: ["Version not found"],
    });
  });

  it("shows applyFlowToCanvas error message (not API detail) when canvas apply throws", async () => {
    apiPostMock.mockResolvedValueOnce({
      data: { id: "flow-1", data: { nodes: [{ id: "n1" }], edges: [] } },
    });
    applyFlowToCanvasMock.mockImplementationOnce(() => {
      throw new Error("processFlows destroyed all nodes — aborting");
    });

    const { result } = renderHook(() => useRestoreVersion("flow-1"));

    await act(async () => {
      await result.current.restore("entry-1");
    });

    // Should show the thrown error message, not an empty API detail
    expect(setErrorDataMock).toHaveBeenCalledWith({
      title: "Failed to restore version",
      list: ["processFlows destroyed all nodes — aborting"],
    });
  });

  it("sets isRestoring to true during restore and false after", async () => {
    let resolvePost: (value: unknown) => void;
    apiPostMock.mockReturnValueOnce(
      new Promise((resolve) => {
        resolvePost = resolve;
      }),
    );

    const { result } = renderHook(() => useRestoreVersion("flow-1"));

    expect(result.current.isRestoring).toBe(false);

    let restorePromise: Promise<void>;
    act(() => {
      restorePromise = result.current.restore("entry-1");
    });

    // isRestoring should be true while waiting
    expect(result.current.isRestoring).toBe(true);

    await act(async () => {
      resolvePost!({
        data: { id: "flow-1", data: { nodes: [{ id: "n1" }], edges: [] } },
      });
      await restorePromise!;
    });

    expect(result.current.isRestoring).toBe(false);
  });

  it("does not call onSuccess when restore fails", async () => {
    apiPostMock.mockRejectedValueOnce(new Error("Network error"));
    const onSuccessMock = jest.fn();

    const { result } = renderHook(() => useRestoreVersion("flow-1"));

    await act(async () => {
      await result.current.restore("entry-1", { onSuccess: onSuccessMock });
    });

    expect(onSuccessMock).not.toHaveBeenCalled();
  });

  it("uses a translated fallback when error has no message or API detail", async () => {
    apiPostMock.mockRejectedValueOnce({});

    const { result } = renderHook(() => useRestoreVersion("flow-1"));

    await act(async () => {
      await result.current.restore("entry-1");
    });

    expect(setErrorDataMock).toHaveBeenCalledWith({
      title: "Failed to restore version",
      list: ["Something went wrong, please try again"],
    });
  });

  it("in a multiplayer session, sends the token at the session's revision and shows the activation through the session", async () => {
    session = {
      versionToken: jest.fn().mockResolvedValue("session-token"),
      pollNow: jest.fn().mockResolvedValue(undefined),
    };
    apiPostMock.mockResolvedValueOnce({
      data: { id: "flow-1", data: { nodes: [], edges: [] } },
    });

    const { result } = renderHook(() =>
      useRestoreVersion("flow-1", "persisted-token"),
    );
    await act(async () => {
      await result.current.restore("entry-1");
    });

    expect(apiPostMock.mock.calls[0][2].headers).toEqual({
      "If-Match": "session-token",
    });
    expect(session.pollNow).toHaveBeenCalled();
    expect(applyFlowToCanvasMock).not.toHaveBeenCalled();
  });

  it("activates with the server's fixes when the user agrees", async () => {
    apiPostMock
      .mockRejectedValueOnce({
        response: {
          status: 422,
          data: {
            detail: {
              code: "FLOW_GRAPH_INVALID",
              message: "The submitted flow breaks the flow graph rules.",
              violations: [
                {
                  code: "LIST_ITEM_MISSING_POS",
                  message: "list item must have a __pos__",
                  resolution: "auto",
                },
              ],
            },
          },
        },
      })
      .mockResolvedValueOnce({
        data: { id: "flow-1", data: { nodes: [], edges: [] } },
      });
    const { result } = renderHook(() => useRestoreVersion("flow-1"));

    let restoring: Promise<void> = Promise.resolve();
    await act(async () => {
      restoring = result.current.restore("entry-1");
      for (let i = 0; i < 50; i += 1) {
        if (useFlowHistoryRepairStore.getState().problem) break;
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
    });
    await act(async () => {
      await useFlowHistoryRepairStore.getState().problem?.repair();
      useFlowHistoryRepairStore.getState().setProblem(null);
      await restoring;
    });

    expect(apiPostMock).toHaveBeenCalledTimes(2);
    expect(apiPostMock.mock.calls[1][2].params).toEqual({
      save_draft: true,
      repair_invalid_graph: true,
    });
    expect(applyFlowToCanvasMock).toHaveBeenCalled();
  });
});
