import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { api } from "@/controllers/API/api";
import { useUnsavedChanges } from "@/hooks/use-unsaved-changes";
import { useFlowVersionSidebar } from "@/pages/FlowPage/components/flowSidebarComponent/components/FlowVersionSidebar/use-flow-version-sidebar";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import type { AllNodeType, FlowType, NodeDataType } from "@/types/flow";
import { processFlows } from "@/utils/reactflowUtils";
import { runInSaveQueue } from "../save-queue";
import useSaveFlow from "../use-save-flow";

jest.mock("@/controllers/API/api", () => ({
  api: { get: jest.fn(), patch: jest.fn(), post: jest.fn() },
}));
const mockGet = api.get as jest.Mock;
const mockPatch = api.patch as jest.Mock;

const prompt = (text: string) =>
  ({
    id: "Prompt-1",
    type: "genericNode",
    position: { x: 0, y: 0 },
    data: {
      id: "Prompt-1",
      type: "Prompt",
      node: {
        display_name: "Prompt",
        template: {
          template: { name: "template", type: "str", show: true, value: text },
        },
      },
    },
  }) as unknown as AllNodeType;
const flowWith = (text: string, version_token: string) =>
  ({
    id: "flow-1",
    name: "Flow",
    folder_id: "project-1",
    version_token,
    updated_at: "2026-12-10T00:00:00Z",
    data: {
      nodes: [prompt(text)],
      edges: [],
      viewport: { x: 0, y: 0, zoom: 0.75 },
    },
  }) as unknown as FlowType;
const textOf = (nodes: AllNodeType[] | undefined) =>
  (nodes?.[0]?.data as NodeDataType | undefined)?.node.template.template.value;
const onCanvas = () => textOf(useFlowStore.getState().nodes);

let client: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) =>
  createElement(QueryClientProvider, { client }, children);

beforeEach(() => {
  jest.clearAllMocks();
  client = new QueryClient();
  mockGet.mockImplementation(async (url: string) => {
    if (url.endsWith("/flows/flow-1/versions/")) {
      return { data: { entries: [{ id: "v1", version_tag: "v1" }] } };
    }
    if (url.endsWith("/flows/flow-1/versions/v1")) {
      return { data: { ...flowWith("Old", ""), id: "v1", version_tag: "v1" } };
    }
    throw new Error(`unexpected GET ${url}`);
  });
  mockPatch.mockImplementation(
    async (_url: string, body: { data?: FlowType["data"] }) => ({
      data: { ...flowWith("", "token-2"), data: body.data },
    }),
  );
  const opened = flowWith("Hi", "token-1");
  processFlows([opened]);
  useFlowsManagerStore.setState({ flows: [flowWith("Hi", "token-1")] });
  useFlowsManagerStore.getState().setCurrentFlow(opened);
  useFlowStore.setState({ onFlowPage: true, autoSaveFlow: undefined });
});

it("sends the draft, not the version history shows, from a save queued behind a slow one", async () => {
  act(() => {
    useFlowStore.getState().setNode("Prompt-1", prompt("Mine"));
    useFlowStore.setState({ userEditedSinceLoad: true });
  });
  let finishSlowSave = () => {};
  void runInSaveQueue(
    "flow-1",
    () =>
      new Promise<void>((resolve) => {
        finishSlowSave = resolve;
      }),
  );
  const save = renderHook(() => useSaveFlow(), { wrapper }).result.current;
  const queued = runInSaveQueue("flow-1", () => save());
  const history = renderHook(() => useFlowVersionSidebar("flow-1"), {
    wrapper,
  });
  act(() => history.result.current.handleSelectEntry("v1"));
  await waitFor(() =>
    expect(
      textOf(useVersionPreviewStore.getState().previewNodes ?? undefined),
    ).toBe("Old"),
  );
  expect(onCanvas()).toBe("Mine");

  await act(async () => {
    finishSlowSave();
    await queued;
  });

  expect(
    mockPatch.mock.calls.map(([, body]) => textOf(body.data?.nodes)),
  ).toEqual(["Mine"]);
  history.unmount();
  expect(onCanvas()).toBe("Mine");
  expect(renderHook(() => useUnsavedChanges()).result.current).toBe(false);
});

it("adopts the saved graph when history opened while the save was out, so the flow does not look unsaved", async () => {
  act(() => {
    useFlowStore.getState().setNode("Prompt-1", prompt("Mine"));
    useFlowStore.setState({ userEditedSinceLoad: true });
    useFlowStore
      .getState()
      .onNodesChange([{ type: "select", id: "Prompt-1", selected: true }]);
  });
  const patch = mockPatch.getMockImplementation()!;
  let reply = () => {};
  mockPatch.mockImplementationOnce(
    (...args) =>
      new Promise((resolve) => {
        reply = () => resolve(patch(...args));
      }),
  );
  const save = renderHook(() => useSaveFlow(), { wrapper }).result.current;
  const saving = save();
  await waitFor(() => expect(mockPatch).toHaveBeenCalled());
  const history = renderHook(() => useFlowVersionSidebar("flow-1"), {
    wrapper,
  });
  await waitFor(() =>
    expect(useVersionPreviewStore.getState().previewLabel).toBe(
      "Current Draft",
    ),
  );

  await act(async () => {
    reply();
    await saving;
  });
  history.unmount();

  expect(renderHook(() => useUnsavedChanges()).result.current).toBe(false);
});
