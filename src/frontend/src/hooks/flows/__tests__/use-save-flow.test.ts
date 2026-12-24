// biome-ignore-all lint/suspicious/noExplicitAny: store mocks intentionally accept multiple selector shapes
import { renderHook, waitFor } from "@testing-library/react";
import useFlowHistoryRepairStore from "@/stores/flowHistoryRepairStore";
import useFlowSaveCauseStore from "@/stores/flowSaveCauseStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import useSaveFlow from "../use-save-flow";

const mockSetFlows = jest.fn();
const mockSetErrorData = jest.fn();
const mockSetSaveLoading = jest.fn();
const mockSetCurrentFlow = jest.fn();
const mockGetFlow = jest.fn();
const mockMutate = jest.fn();

let flowStoreState: any;
let flowsManagerState: any;

jest.mock("@/controllers/API/queries/flows/use-get-flow", () => ({
  useGetFlow: () => ({ mutate: mockGetFlow }),
}));

// Each case scripts the request through `mockMutate`'s callbacks; the hook
// itself awaits `mutateAsync`, which settles the same way.
jest.mock("@/controllers/API/queries/flows/use-patch-update-flow", () => ({
  usePatchUpdateFlow: () => ({
    mutateAsync: (payload: unknown) =>
      new Promise((resolve, reject) =>
        mockMutate(payload, { onSuccess: resolve, onError: reject }),
      ),
  }),
}));

jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (selector: any) =>
    selector({
      setErrorData: mockSetErrorData,
    }),
}));

jest.mock("@/stores/flowStore", () => {
  const useFlowStore = (selector: any) =>
    selector ? selector(flowStoreState) : flowStoreState;
  useFlowStore.getState = () => flowStoreState;

  return {
    __esModule: true,
    default: useFlowStore,
  };
});

jest.mock("@/stores/flowsManagerStore", () => {
  const useFlowsManagerStore = (selector: any) =>
    selector ? selector(flowsManagerState) : flowsManagerState;
  useFlowsManagerStore.getState = () => flowsManagerState;

  return {
    __esModule: true,
    default: useFlowsManagerStore,
  };
});

describe("useSaveFlow", () => {
  beforeEach(() => {
    jest.clearAllMocks();

    const savedFlow = {
      id: "flow-1",
      name: "Saved Flow",
      data: {
        nodes: [{ id: "old-node" }],
        edges: [{ id: "old-edge" }],
        viewport: { x: 1, y: 2, zoom: 0.5 },
      },
      description: "desc",
      folder_id: "folder-1",
      endpoint_name: "saved-flow",
      locked: false,
    };

    flowStoreState = {
      currentFlow: {
        ...savedFlow,
        data: {
          nodes: [],
          edges: [],
          viewport: { x: 0, y: 0, zoom: 1 },
        },
      },
      nodes: [],
      edges: [],
      reactFlowInstance: {
        getViewport: jest.fn(() => ({ x: 0, y: 0, zoom: 1 })),
      },
      onFlowPage: true,
      setCurrentFlow: mockSetCurrentFlow,
      // Emptying the canvas is an edit, and only the person's own edits put the
      // graph on the wire.
      userEditedSinceLoad: true,
    };

    flowsManagerState = {
      currentFlow: savedFlow,
      flows: [savedFlow],
      setFlows: mockSetFlows,
      setSaveLoading: mockSetSaveLoading,
    };

    mockMutate.mockImplementation((_payload, options) => {
      options.onSuccess({
        ...flowStoreState.currentFlow,
        data: {
          nodes: [],
          edges: [],
          viewport: { x: 0, y: 0, zoom: 1 },
        },
      });
    });
  });

  it("persists empty-node flows instead of leaving the save promise pending", async () => {
    const { result } = renderHook(() => useSaveFlow());

    await expect(result.current()).resolves.toBeUndefined();

    expect(mockMutate).toHaveBeenCalledTimes(1);
    expect(mockMutate).toHaveBeenCalledWith(
      expect.objectContaining({
        id: "flow-1",
        data: expect.objectContaining({
          nodes: [],
          edges: [],
          viewport: { x: 0, y: 0, zoom: 1 },
        }),
      }),
      expect.objectContaining({
        onSuccess: expect.any(Function),
        onError: expect.any(Function),
      }),
    );
    expect(mockMutate.mock.calls[0][0]).not.toHaveProperty(
      "providerScopeChanged",
    );
    expect(mockSetSaveLoading).toHaveBeenCalledWith(true);
    expect(mockSetSaveLoading).toHaveBeenCalledWith(false);
    expect(mockSetCurrentFlow).toHaveBeenCalled();
  });

  it("reports the backend detail before rejecting a failed save", async () => {
    const error = {
      response: {
        data: {
          detail: "You do not have permission to edit this flow",
        },
      },
    };
    mockMutate.mockImplementation((_payload, options) => {
      options.onError(error);
    });
    const { result } = renderHook(() => useSaveFlow());

    await expect(result.current()).rejects.toBe(error);

    expect(mockSetErrorData).toHaveBeenCalledTimes(1);
    expect(mockSetErrorData).toHaveBeenCalledWith({
      title: "Failed to save flow",
      list: ["You do not have permission to edit this flow"],
    });
    expect(mockSetSaveLoading).toHaveBeenCalledWith(false);
  });

  it("stays silent but still rejects when the caller suppresses the error toast", async () => {
    const error = {
      response: { status: 400, data: { detail: "Name must be unique" } },
    };
    mockMutate.mockImplementation((_payload, options) => {
      options.onError(error);
    });
    const { result } = renderHook(() => useSaveFlow());

    await expect(
      result.current(undefined, { suppressErrorToast: true }),
    ).rejects.toBe(error);

    expect(mockSetErrorData).not.toHaveBeenCalled();
    expect(mockSetSaveLoading).toHaveBeenCalledWith(false);
  });

  it("reports the actionable message once when a legacy graph save is refused", async () => {
    const message =
      "A flow can have only one trigger. Remove the extra triggers and try again.";
    const error = {
      response: {
        status: 422,
        data: {
          detail: [
            { msg: `Value error, ${message}` },
            { msg: `Value error, ${message}` },
          ],
        },
      },
    };
    mockMutate.mockImplementation((_payload, options) =>
      options.onError(error),
    );
    const { result } = renderHook(() => useSaveFlow());

    await expect(result.current()).rejects.toBe(error);

    expect(mockSetErrorData).toHaveBeenCalledTimes(1);
    expect(mockSetErrorData).toHaveBeenCalledWith({
      title: "Failed to save flow",
      list: [message],
    });
  });

  it("saves metadata without sending or discarding unsaved canvas edits", async () => {
    const saved = {
      ...flowsManagerState.currentFlow,
      version_token: "built-on",
    };
    flowsManagerState.currentFlow = saved;
    const live = { ...flowStoreState.currentFlow, version_token: "built-on" };
    flowStoreState.currentFlow = live;
    mockMutate.mockImplementation((_payload, options) => {
      options.onSuccess({
        ...saved,
        name: "Renamed",
        version_token: "other-writer",
      });
    });
    const { result } = renderHook(() => useSaveFlow());

    await result.current({ ...live, name: "Renamed" }, { metadataOnly: true });

    expect(mockMutate.mock.calls[0][0]).toEqual({
      id: "flow-1",
      name: "Renamed",
      description: "desc",
      locked: false,
      versionToken: null,
    });
    expect(mockSetCurrentFlow).toHaveBeenCalledWith(
      expect.objectContaining({
        name: "Renamed",
        data: live.data,
        version_token: "built-on",
      }),
    );
    expect(mockSetFlows.mock.calls[0][0][0].data).toBe(saved.data);
    expect(mockSetFlows.mock.calls[0][0][0].version_token).toBe("built-on");
  });

  it("renames a flow card without fetching or sending its graph", async () => {
    const card = {
      ...flowsManagerState.currentFlow,
      data: null,
      name: "Renamed card",
    };
    flowStoreState.currentFlow = undefined;
    flowStoreState.onFlowPage = false;
    flowsManagerState.currentFlow = undefined;
    mockMutate.mockImplementation((_payload, options) =>
      options.onSuccess(card),
    );
    const { result } = renderHook(() => useSaveFlow());

    await result.current(card, { metadataOnly: true });

    expect(mockMutate.mock.calls[0][0]).not.toHaveProperty("data");
    expect(mockGetFlow).not.toHaveBeenCalled();
    expect(mockSetCurrentFlow).not.toHaveBeenCalled();
  });

  it("suppresses the store-inconsistency toast too so the caller never gets two", async () => {
    // A caller that reports the rejection itself would otherwise show a second
    // toast on top of this one.
    flowsManagerState.flows = undefined;
    mockMutate.mockImplementation((_payload, options) => {
      options.onSuccess({ ...flowsManagerState.currentFlow, name: "Renamed" });
    });
    const { result } = renderHook(() => useSaveFlow());

    await expect(
      result.current(undefined, { suppressErrorToast: true }),
    ).rejects.toThrow("Flows variable undefined");

    expect(mockSetErrorData).not.toHaveBeenCalled();
  });

  it("does not autosave hydrated data while the persisted flow is locked", async () => {
    const persistedFlow = {
      ...flowsManagerState.currentFlow,
      locked: true,
    };
    flowsManagerState.currentFlow = persistedFlow;
    flowsManagerState.flows = [persistedFlow];
    flowStoreState.currentFlow = {
      ...persistedFlow,
      data: {
        ...persistedFlow.data,
        nodes: [{ id: "old-node", data: { is_refresh: true } }],
        viewport: { x: 10, y: 20, zoom: 0.75 },
      },
    };

    const { result } = renderHook(() => useSaveFlow());

    await expect(result.current()).resolves.toBeUndefined();

    expect(mockMutate).not.toHaveBeenCalled();
    expect(mockSetSaveLoading).not.toHaveBeenCalled();
  });

  it("unlocks a persisted flow before saving other settings changes", async () => {
    const persistedFlow = {
      ...flowsManagerState.currentFlow,
      locked: true,
    };
    const requestedFlow = {
      ...persistedFlow,
      name: "Renamed after unlock",
      locked: false,
      data: {
        ...persistedFlow.data,
        nodes: [{ id: "old-node", data: { is_refresh: true } }],
      },
    };
    flowsManagerState.currentFlow = persistedFlow;
    flowsManagerState.flows = [persistedFlow];
    flowStoreState.currentFlow = persistedFlow;

    mockMutate.mockImplementation((payload, options) => {
      options.onSuccess({
        ...requestedFlow,
        ...payload,
      });
    });

    const { result } = renderHook(() => useSaveFlow());

    await expect(result.current(requestedFlow)).resolves.toBeUndefined();

    expect(mockMutate).toHaveBeenCalledTimes(2);
    expect(mockMutate.mock.calls[0][0]).toEqual({
      id: "flow-1",
      locked: false,
    });
    expect(mockMutate.mock.calls[1][0]).toEqual(
      expect.objectContaining({
        id: "flow-1",
        name: "Renamed after unlock",
        locked: false,
        data: requestedFlow.data,
      }),
    );
    expect(mockSetSaveLoading).toHaveBeenCalledWith(true);
    expect(mockSetSaveLoading).toHaveBeenCalledWith(false);
    expect(mockSetCurrentFlow).toHaveBeenCalledWith(
      expect.objectContaining({
        name: "Renamed after unlock",
        locked: false,
      }),
    );
  });

  it("does not autosave a locked editor flow when the manager snapshot is stale", async () => {
    const staleManagerFlow = {
      ...flowsManagerState.currentFlow,
      locked: false,
    };
    const lockedEditorFlow = {
      ...staleManagerFlow,
      locked: true,
      data: {
        ...staleManagerFlow.data,
        nodes: [{ id: "old-node", data: { is_refresh: true } }],
      },
    };
    flowsManagerState.currentFlow = staleManagerFlow;
    flowsManagerState.flows = [staleManagerFlow];
    flowStoreState.currentFlow = lockedEditorFlow;

    const { result } = renderHook(() => useSaveFlow());

    await expect(result.current()).resolves.toBeUndefined();

    expect(mockMutate).not.toHaveBeenCalled();
    expect(mockSetSaveLoading).not.toHaveBeenCalled();
  });

  it("unlocks a locked editor flow when the manager snapshot is stale", async () => {
    const staleManagerFlow = {
      ...flowsManagerState.currentFlow,
      locked: false,
    };
    const lockedEditorFlow = {
      ...staleManagerFlow,
      locked: true,
    };
    const requestedFlow = {
      ...lockedEditorFlow,
      locked: false,
      data: {
        ...lockedEditorFlow.data,
        nodes: [{ id: "old-node", data: { is_refresh: true } }],
      },
    };
    flowsManagerState.currentFlow = staleManagerFlow;
    flowsManagerState.flows = [staleManagerFlow];
    flowStoreState.currentFlow = lockedEditorFlow;

    mockMutate.mockImplementation((payload, options) => {
      options.onSuccess({
        ...requestedFlow,
        ...payload,
      });
    });

    const { result } = renderHook(() => useSaveFlow());

    await expect(result.current(requestedFlow)).resolves.toBeUndefined();

    expect(mockMutate).toHaveBeenCalledTimes(2);
    expect(mockMutate.mock.calls[0][0]).toEqual({
      id: "flow-1",
      locked: false,
    });
    expect(mockMutate.mock.calls[1][0]).toEqual(
      expect.objectContaining({
        id: "flow-1",
        locked: false,
        data: requestedFlow.data,
      }),
    );
  });

  it("should_update_store_flow_folder_id_when_moved_via_drag_drop_from_dashboard", async () => {
    // Arrange — dashboard scenario: no flow open in the editor, the
    // global flows store is populated from `header_flows=true`, so the
    // flow being moved has no `data` field.
    const headerFlow = {
      id: "flow-1",
      name: "Saved Flow",
      data: null,
      description: "desc",
      folder_id: "folder-A",
      endpoint_name: "saved-flow",
      locked: false,
      is_component: false,
    };

    flowStoreState = {
      currentFlow: null,
      nodes: [],
      edges: [],
      reactFlowInstance: null,
      onFlowPage: false,
      setCurrentFlow: mockSetCurrentFlow,
    };

    flowsManagerState = {
      currentFlow: null,
      flows: [headerFlow],
      setFlows: mockSetFlows,
      setSaveLoading: mockSetSaveLoading,
    };

    mockMutate.mockImplementation((payload, options) => {
      // Backend responds with the patched flow (FlowRead), echoing the
      // new folder_id the client just sent.
      options.onSuccess({
        ...headerFlow,
        folder_id: payload.folder_id,
      });
    });

    const { result } = renderHook(() => useSaveFlow());

    // Act — the drag-and-drop handler spreads the existing flow and sets
    // the new folder_id, then calls saveFlow(updatedFlow).
    const updatedFlow = { ...headerFlow, folder_id: "folder-B" };
    await expect(result.current(updatedFlow)).resolves.toBeUndefined();

    // Assert — the global flows store must be updated with the new
    // folder_id so the HomePage's `isEmptyFolder` effect reflects the
    // move without requiring a full page refresh.
    expect(mockMutate).toHaveBeenCalledTimes(1);
    expect(mockMutate).toHaveBeenCalledWith(
      expect.objectContaining({
        id: "flow-1",
        folder_id: "folder-B",
        providerScopeChanged: true,
      }),
      expect.objectContaining({
        onSuccess: expect.any(Function),
        onError: expect.any(Function),
      }),
    );
    expect(mockSetFlows).toHaveBeenCalledTimes(1);
    const nextFlows = mockSetFlows.mock.calls[0][0];
    expect(nextFlows).toHaveLength(1);
    expect(nextFlows[0]).toEqual(
      expect.objectContaining({ id: "flow-1", folder_id: "folder-B" }),
    );
  });
  it("keeps canvas edits made while the save was in flight", async () => {
    // The editor's `currentFlow` is the baseline the next autosave diffs
    // against. Overwriting it with the response of a save that started before
    // the edit makes that edit look already-persisted, so the follow-up save
    // is skipped and the work is lost. Reproduced on Windows CI as a published
    // flow whose edge never reached the backend.
    let resolveSave: (() => void) | undefined;
    mockMutate.mockImplementation((payload, options) => {
      resolveSave = () =>
        options.onSuccess({
          ...flowsManagerState.currentFlow,
          data: payload.data,
        });
    });

    const { result } = renderHook(() => useSaveFlow());
    const inFlight = result.current();

    // The user connects an edge while the request is still open.
    const newEdges = [{ id: "new-edge" }];
    flowStoreState.edges = newEdges;
    flowStoreState.currentFlow = {
      ...flowStoreState.currentFlow,
      data: { ...flowStoreState.currentFlow.data, edges: newEdges },
    };

    resolveSave!();
    await inFlight;

    expect(mockSetCurrentFlow).toHaveBeenCalledTimes(1);
    expect(mockSetCurrentFlow.mock.calls[0][0].data.edges).toBe(newEdges);
  });

  describe("when a node update lands while the save is in flight", () => {
    let resolveSave: (() => void) | undefined;

    beforeEach(() => {
      resolveSave = undefined;
      mockMutate.mockImplementation((payload, options) => {
        resolveSave = () =>
          options.onSuccess({
            ...flowsManagerState.currentFlow,
            ...payload,
            updated_at: "2026-09-28T00:00:00Z",
          });
      });
    });

    const landNodeUpdate = () => {
      const updatedNodes = [{ id: "refreshed-node" }];
      flowStoreState.nodes = updatedNodes;
      flowStoreState.currentFlow = {
        ...flowStoreState.currentFlow,
        data: { ...flowStoreState.currentFlow.data, nodes: updatedNodes },
      };
      return updatedNodes;
    };

    it("adopts the lock the save persisted", async () => {
      const { result } = renderHook(() => useSaveFlow());
      const inFlight = result.current({
        ...flowStoreState.currentFlow,
        locked: true,
      });
      const updatedNodes = landNodeUpdate();

      resolveSave!();
      await inFlight;

      expect(mockSetCurrentFlow).toHaveBeenCalledTimes(1);
      const adopted = mockSetCurrentFlow.mock.calls[0][0];
      expect(adopted.locked).toBe(true);
      expect(adopted.updated_at).toBe("2026-09-28T00:00:00Z");
      expect(adopted.data.nodes).toBe(updatedNodes);
    });

    it("adopts the unlock the save persisted", async () => {
      const lockedFlow = { ...flowStoreState.currentFlow, locked: true };
      flowStoreState.currentFlow = lockedFlow;
      flowsManagerState.currentFlow = {
        ...flowsManagerState.currentFlow,
        locked: true,
      };
      mockMutate.mockImplementation((payload, options) => {
        if (payload.data === undefined) {
          options.onSuccess({
            ...flowsManagerState.currentFlow,
            locked: false,
          });
          return;
        }
        resolveSave = () =>
          options.onSuccess({ ...flowsManagerState.currentFlow, ...payload });
      });

      const { result } = renderHook(() => useSaveFlow());
      const inFlight = result.current({ ...lockedFlow, locked: false });
      // The graph save starts once the unlock request has settled.
      await waitFor(() => expect(resolveSave).toBeDefined());
      landNodeUpdate();

      resolveSave!();
      await inFlight;

      expect(mockSetCurrentFlow).toHaveBeenCalledTimes(1);
      expect(mockSetCurrentFlow.mock.calls[0][0].locked).toBe(false);
    });

    it("keeps a setting the user changed after the save started", async () => {
      const { result } = renderHook(() => useSaveFlow());
      const inFlight = result.current({
        ...flowStoreState.currentFlow,
        locked: true,
      });
      landNodeUpdate();
      flowStoreState.currentFlow = {
        ...flowStoreState.currentFlow,
        description: "typed during the save",
      };

      resolveSave!();
      await inFlight;

      const adopted = mockSetCurrentFlow.mock.calls[0][0];
      expect(adopted.locked).toBe(true);
      expect(adopted.description).toBe("typed during the save");
    });

    it("leaves the editor alone when another flow is open", async () => {
      const { result } = renderHook(() => useSaveFlow());
      const inFlight = result.current({
        ...flowStoreState.currentFlow,
        locked: true,
      });
      flowStoreState.nodes = [{ id: "other-flow-node" }];
      flowStoreState.currentFlow = {
        ...flowStoreState.currentFlow,
        id: "flow-2",
      };

      resolveSave!();
      await inFlight;

      expect(mockSetCurrentFlow).not.toHaveBeenCalled();
    });

    it("leaves the editor alone outside the flow page", async () => {
      const { result } = renderHook(() => useSaveFlow());
      const inFlight = result.current({
        ...flowStoreState.currentFlow,
        locked: true,
      });
      landNodeUpdate();
      flowStoreState.onFlowPage = false;

      resolveSave!();
      await inFlight;

      expect(mockSetCurrentFlow).not.toHaveBeenCalled();
    });
  });

  it("keeps the graph and token it built on after a save that sent no graph", async () => {
    // Somebody else moved the graph on before this rename. The response carries
    // their graph and token; adopting them as the baseline would let the next
    // autosave send this canvas under their token and overwrite them unseen.
    flowStoreState.userEditedSinceLoad = false;
    flowsManagerState.currentFlow = {
      ...flowsManagerState.currentFlow,
      version_token: "token-mine",
    };
    flowStoreState.currentFlow = {
      ...flowsManagerState.currentFlow,
      name: "Renamed",
    };
    flowStoreState.nodes = flowsManagerState.currentFlow.data.nodes;
    flowStoreState.edges = flowsManagerState.currentFlow.data.edges;
    const theirs = {
      ...flowsManagerState.currentFlow,
      name: "Renamed",
      version_token: "token-theirs",
      data: { nodes: [{ id: "their-node" }], edges: [], viewport: {} },
    };
    mockMutate.mockImplementation((payload, options) => {
      expect("data" in payload).toBe(false);
      options.onSuccess(theirs);
    });

    const { result } = renderHook(() => useSaveFlow());
    await result.current();

    const [savedFlows] = mockSetFlows.mock.calls[0];
    expect(savedFlows[0]).toEqual(
      expect.objectContaining({
        name: "Renamed",
        version_token: "token-mine",
        data: flowsManagerState.currentFlow.data,
      }),
    );
    const [adopted] = mockSetCurrentFlow.mock.calls[0];
    expect(adopted).toEqual(
      expect.objectContaining({
        name: "Renamed",
        version_token: "token-mine",
        data: flowsManagerState.currentFlow.data,
      }),
    );
  });

  it("sends the token of its own graph save after a rename answered later", async () => {
    // A rename sent before this client's own graph save but answered after it put
    // the token from before that save back into the baseline. The next graph save
    // then went out with a stale If-Match and was refused as a conflict with the
    // person's own work.
    let server = { ...flowsManagerState.currentFlow, version_token: "token-1" };
    flowsManagerState.currentFlow = server;
    flowsManagerState.flows = [server];
    flowsManagerState.setFlows = (flows: any[]) => {
      flowsManagerState.flows = flows;
      flowsManagerState.currentFlow = flows.find(
        (flow) => flow.id === "flow-1",
      );
    };
    let answerRename = () => {};
    mockMutate.mockImplementation((payload, options) => {
      const { versionToken, ...fields } = payload;
      if (!("data" in payload)) {
        answerRename = () => {
          server = { ...server, ...fields };
          options.onSuccess(server);
        };
        return;
      }
      if (versionToken !== server.version_token) {
        options.onError({
          response: { status: 409, data: { detail: "stale" } },
        });
        return;
      }
      server = { ...server, ...fields, version_token: `${versionToken}+1` };
      options.onSuccess(server);
    });
    const { result } = renderHook(() => useSaveFlow());

    flowStoreState.currentFlow = {
      ...flowStoreState.currentFlow,
      name: "Renamed",
    };
    const renaming = result.current(flowStoreState.currentFlow, {
      metadataOnly: true,
    });
    await result.current();
    const tokenOfOwnSave = server.version_token;
    answerRename();
    await renaming;

    flowStoreState.nodes = [{ id: "next-edit" }];
    await expect(result.current()).resolves.toBeUndefined();
    expect(mockMutate.mock.calls[2][0].versionToken).toBe(tokenOfOwnSave);
  });

  it("still adopts the saved flow when the canvas did not change", async () => {
    const { result } = renderHook(() => useSaveFlow());

    await expect(result.current()).resolves.toBeUndefined();

    expect(mockSetCurrentFlow).toHaveBeenCalledTimes(1);
  });

  describe("while history is open", () => {
    afterEach(() => useVersionPreviewStore.getState().clearPreview());

    // The canvas then shows a point in the flow's past. A save that carried it
    // wrote that point back over the flow.
    it("sends no graph and no precondition, only settings", async () => {
      useVersionPreviewStore
        .getState()
        .setPreview([], [], "Oct 9, 10:41 AM", "revision:2");
      const { result } = renderHook(() => useSaveFlow());

      await result.current();

      const sent = mockMutate.mock.calls[0][0];
      expect("data" in sent).toBe(false);
      expect(sent.versionToken).toBeNull();
      expect(sent.name).toBe("Saved Flow");
    });

    it("sends the graph again once history is closed", async () => {
      const { result } = renderHook(() => useSaveFlow());

      await result.current();

      expect("data" in mockMutate.mock.calls[0][0]).toBe(true);
    });
  });

  describe("history refusals the server can repair", () => {
    const refusal = (detail: object) => ({ response: { data: { detail } } });

    beforeEach(() => {
      useFlowHistoryRepairStore.setState({ problem: null });
    });

    it("sends no request id: a retried save is recognized by its graph", async () => {
      const { result } = renderHook(() => useSaveFlow());

      await result.current();

      expect(mockMutate.mock.calls[0][0]).not.toHaveProperty("request_id");
    });

    it.each([
      ["FLOW_REVISION_MISMATCH", "repair_revision_mismatch"],
      ["FLOW_GRAPH_INVALID", "repair_invalid_graph"],
    ])(
      "offers to repair a %s refusal and resends with %s",
      async (code, flag) => {
        mockMutate.mockImplementationOnce((_payload, options) =>
          options.onError(
            refusal({
              code,
              graph: "stored",
              violations: [{ code: "EDGE_ENDPOINT_INVALID" }],
            }),
          ),
        );
        const { result } = renderHook(() => useSaveFlow());

        await expect(result.current()).rejects.toBeDefined();

        const problem = useFlowHistoryRepairStore.getState().problem;
        expect(problem?.code).toBe(code);
        // Offered instead of the generic save error.
        expect(mockSetErrorData).not.toHaveBeenCalled();

        await problem!.repair();

        const resent = mockMutate.mock.calls[1][0];
        expect(resent[flag]).toBe(true);
      },
    );

    it("reports an invalid graph with no violations as a save error, not a repair", async () => {
      const message =
        "The submitted flow data is not valid JSON: it nests deeper than 127 levels.";
      mockMutate.mockImplementationOnce((_payload, options) =>
        options.onError(
          refusal({
            code: "FLOW_GRAPH_INVALID",
            graph: "submitted",
            violations: [],
            message,
          }),
        ),
      );
      const { result } = renderHook(() => useSaveFlow());

      await expect(result.current()).rejects.toBeDefined();

      expect(useFlowHistoryRepairStore.getState().problem).toBeNull();
      expect(mockSetErrorData).toHaveBeenCalledWith(
        expect.objectContaining({ list: [message] }),
      );
      expect(mockMutate).toHaveBeenCalledTimes(1);
    });

    it("reports other refusals as a save error", async () => {
      mockMutate.mockImplementationOnce((_payload, options) =>
        options.onError(refusal({ code: "SOMETHING_ELSE", message: "nope" })),
      );
      const { result } = renderHook(() => useSaveFlow());

      await expect(result.current()).rejects.toBeDefined();

      expect(useFlowHistoryRepairStore.getState().problem).toBeNull();
      expect(mockSetErrorData).toHaveBeenCalledWith(
        expect.objectContaining({ list: ["nope"] }),
      );
    });
  });

  describe("cause", () => {
    afterEach(() => useFlowSaveCauseStore.setState({ pending: null }));

    it("sends a pending cause with the next save, and only that one", async () => {
      useFlowSaveCauseStore
        .getState()
        .setPendingCause("flow-1", "upgrade_component");
      const { result } = renderHook(() => useSaveFlow());

      await result.current();
      await result.current();

      expect(mockMutate.mock.calls[0][0].cause).toBe("upgrade_component");
      expect(mockMutate.mock.calls[1][0]).not.toHaveProperty("cause");
    });

    it("sends no cause left over from another flow", async () => {
      useFlowSaveCauseStore.getState().setPendingCause("flow-2", "edit_code");
      const { result } = renderHook(() => useSaveFlow());

      await result.current();

      expect(mockMutate.mock.calls[0][0]).not.toHaveProperty("cause");
      expect(useFlowSaveCauseStore.getState().pending).toBeNull();
    });

    it("keeps the cause when a save has nothing to send", async () => {
      useFlowSaveCauseStore.getState().setPendingCause("flow-1", "edit_code");
      flowStoreState.currentFlow = flowsManagerState.currentFlow;
      const { result } = renderHook(() => useSaveFlow());

      await result.current();

      expect(mockMutate).not.toHaveBeenCalled();
      expect(useFlowSaveCauseStore.getState().pending?.cause).toBe("edit_code");
    });
  });
});
