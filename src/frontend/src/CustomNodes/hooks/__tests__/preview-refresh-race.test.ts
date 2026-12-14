import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { SAVE_DEBOUNCE_TIME } from "@/constants/constants";
import { VersionCanvasContext } from "@/contexts/versionCanvasContext";
import { api } from "@/controllers/API/api";
import { usePostTemplateValue } from "@/controllers/API/queries/nodes/use-post-template-value";
import useAutoSaveFlow from "@/hooks/flows/use-autosave-flow";
import useRestoreVersion from "@/hooks/flows/use-restore-version";
import { useFlowVersionSidebar } from "@/pages/FlowPage/components/flowSidebarComponent/components/FlowVersionSidebar/use-flow-version-sidebar";
import useFlowStore, { createVersionCanvasStore } from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import type { AllNodeType, FlowType } from "@/types/flow";
import useFetchDataOnMount from "../use-fetch-data-on-mount";
import useHandleOnNewValue, {
  DEBOUNCE_TIME_1_SECOND,
} from "../use-handle-new-value";
import useHandleNodeClass from "../use-handle-node-class";

jest.mock("@xyflow/react", () => ({
  ...jest.requireActual("@xyflow/react"),
  useUpdateNodeInternals: () => jest.fn(),
}));
jest.mock("@/customization/utils/analytics", () => ({ track: jest.fn() }));
jest.mock("@/controllers/API/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
}));

const nodeId = "Shared-1";
const refreshDelay = DEBOUNCE_TIME_1_SECOND + SAVE_DEBOUNCE_TIME;
const component = (source: string, options: string[]) => ({
  display_name: "Shared",
  outputs: [],
  template: {
    code: { value: "shared component code" },
    source: {
      _input_type: "TextInput",
      value: source,
      real_time_refresh: true,
    },
    child: {
      _input_type: "DropdownInput",
      value: "",
      options,
      real_time_refresh: true,
    },
  },
});
const flowWith = (source: string, options: string[]): FlowType => ({
  id: "same-flow",
  folder_id: "same-project",
  name: "Shared flow",
  description: "",
  data: {
    nodes: [
      {
        id: nodeId,
        type: "genericNode",
        position: { x: 0, y: 0 },
        data: { id: nodeId, type: "Shared", node: component(source, options) },
      } as unknown as AllNodeType,
    ],
    edges: [],
    viewport: { x: 0, y: 0, zoom: 1 },
  },
});

const read = (nodes?: AllNodeType[] | null) => ({
  source: nodes?.[0]?.data.node?.template.source.value,
  options: nodes?.[0]?.data.node?.template.child.options,
});
const expectDraft = (source: string) => {
  const state = useFlowStore.getState();
  const expected = { source, options: [`from ${source}`] };
  expect(read(state.nodes)).toEqual(expected);
  expect(read(state.currentFlow?.data?.nodes)).toEqual(expected);
};
const advance = (ms: number) =>
  act(async () => jest.advanceTimersByTimeAsync(ms));

async function editThenPreview() {
  const draft = flowWith("", ["before"]);
  const archive = flowWith("archive", []);
  useFlowsManagerStore.getState().setCurrentFlow(draft);
  const requests: string[] = [];
  let release = () => {};
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  const entry = { id: "v1", version_tag: "v1", data: archive.data };
  (api.get as jest.Mock).mockImplementation(async (url: string) => ({
    data: url.endsWith("/versions/") ? { entries: [entry] } : entry,
  }));
  (api.post as jest.Mock).mockImplementation(async (url: string, body) => {
    if (url.endsWith("/activate")) return { data: archive };
    const source = body.template.source.value;
    requests.push(`${body.field}:${source}`);
    if (body.field === "source") await pending;
    return { data: component(source, [`from ${source}`]) };
  });
  const { editor, wrapper } = renderFieldEditor();
  await act(async () => {
    await editor.result.current.handleOnNewValue(
      { value: "draft" },
      { skipSnapshot: true },
    );
  });
  expect(read(useFlowStore.getState().nodes).source).toBe("draft");
  const history = renderHook(() => useFlowVersionSidebar(draft.id), {
    wrapper,
  });
  act(() => history.result.current.handleSelectEntry("v1"));
  await waitFor(() =>
    expect(useVersionPreviewStore.getState().previewId).toBe("v1"),
  );
  expect(requests).toEqual([]);
  const restore = renderHook(() => useRestoreVersion(draft.id), { wrapper });
  return {
    requests,
    release,
    close: history.unmount,
    activate: () => act(() => restore.result.current.restore("v1")),
  };
}

beforeEach(() => {
  jest.useFakeTimers();
});

afterEach(() => {
  useVersionPreviewStore.getState().clearPreview();
  useFlowStore.setState({ autoSaveFlow: undefined });
  jest.restoreAllMocks();
  jest.useRealTimers();
});

function renderFieldEditor(archive?: FlowType) {
  const client = new QueryClient();
  const store = archive?.data
    ? createVersionCanvasStore(archive.data.nodes, archive.data.edges)
    : null;
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(
      QueryClientProvider,
      { client },
      createElement(VersionCanvasContext.Provider, { value: store }, children),
    );
  const editor = renderHook(
    () => {
      const node = useFlowStore((state) => state.nodes[0].data.node!);
      const { handleNodeClass, applyNodeClassFromRefresh } =
        useHandleNodeClass(nodeId);
      const dropdown = usePostTemplateValue({
        node,
        nodeId,
        parameterId: "child",
      });
      useFetchDataOnMount(
        node,
        nodeId,
        applyNodeClassFromRefresh,
        "child",
        dropdown,
      );
      const { handleOnNewValue } = useHandleOnNewValue({
        node,
        nodeId,
        name: "source",
      });
      return { handleNodeClass, handleOnNewValue };
    },
    { wrapper },
  );
  return { editor, store, wrapper };
}

it("does not discover options or record mount edits from archived fields", async () => {
  useFlowsManagerStore
    .getState()
    .setCurrentFlow(flowWith("draft", ["from draft"]));
  const snapshot = jest.spyOn(useFlowsManagerStore.getState(), "takeSnapshot");
  (api.post as jest.Mock).mockClear();
  const { editor, store } = renderFieldEditor(flowWith("archive", []));
  await act(async () => editor.result.current.handleOnNewValue({ value: "" }));
  await advance(refreshDelay);
  expect(snapshot).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
  expect(read(store?.getState().nodes)).toEqual({
    source: "archive",
    options: [],
  });
  expectDraft("draft");
});

it.each(["upload", "validation"])(
  "drops %s callbacks from a replaced draft",
  async (kind) => {
    useFlowsManagerStore
      .getState()
      .setCurrentFlow(flowWith("old", ["from old"]));
    const { editor } = renderFieldEditor();
    const pending = editor.result.current;
    act(() =>
      useFlowsManagerStore
        .getState()
        .setCurrentFlow(flowWith("restored", ["from restored"])),
    );
    const snapshot = jest.spyOn(
      useFlowsManagerStore.getState(),
      "takeSnapshot",
    );
    await act(async () => {
      if (kind === "upload")
        await pending.handleOnNewValue({ value: "old file" });
      else pending.handleNodeClass(component("old validation", []));
    });
    expectDraft("restored");
    expect(snapshot).not.toHaveBeenCalled();
  },
);

it("records a first draft edit finishing in history", async () => {
  const draft = flowWith("old", ["from old"]);
  useFlowsManagerStore.getState().setCurrentFlow(draft);
  const { editor, wrapper } = renderFieldEditor();
  const autoSaveFlow = renderHook(useAutoSaveFlow, { wrapper }).result.current;
  useFlowStore.setState({ autoSaveFlow });
  const pending = editor.result.current;
  (api.get as jest.Mock).mockResolvedValue({ data: { entries: [] } });
  const history = renderHook(() => useFlowVersionSidebar(draft.id), {
    wrapper,
  });
  await act(async () =>
    pending.handleNodeClass(component("draft", ["from draft"])),
  );
  expectDraft("draft");
  expect(useFlowStore.getState().userEditedSinceLoad).toBe(true);
  autoSaveFlow.cancel();
  history.unmount();
});

it("does not undo a restored version into the previous draft", async () => {
  const history = await editThenPreview();
  const manager = useFlowsManagerStore.getState();
  manager.takeSnapshot();
  await history.activate();
  history.close();
  history.release();
  act(() => manager.undo());
  expect(read(useFlowStore.getState().nodes).source).toBe("archive");
});

it.each(["during", "after"])(
  "recomputes draft options when both debounces fire in history and the reply arrives %s preview",
  async (timing) => {
    const history = await editThenPreview();
    await advance(refreshDelay);
    expect(history.requests).toEqual(["source:draft"]);
    if (timing === "after") history.close();
    history.release();
    await advance(SAVE_DEBOUNCE_TIME);
    if (timing === "during") {
      expect(read(useVersionPreviewStore.getState().previewNodes)).toEqual({
        source: "archive",
        options: [],
      });
      history.close();
    }
    expect(history.requests).toEqual(["source:draft"]);
    expectDraft("draft");
  },
);

it.each([0, DEBOUNCE_TIME_1_SECOND, refreshDelay])(
  "discovers restored options without applying an old draft edit after %i ms",
  async (delay) => {
    const history = await editThenPreview();
    await advance(delay);
    await history.activate();
    history.close();
    await advance(refreshDelay);
    history.release();
    await advance(SAVE_DEBOUNCE_TIME);
    expect(history.requests).toEqual(
      delay === refreshDelay
        ? ["source:draft", "child:archive"]
        : ["child:archive"],
    );
    expectDraft("archive");
  },
);
