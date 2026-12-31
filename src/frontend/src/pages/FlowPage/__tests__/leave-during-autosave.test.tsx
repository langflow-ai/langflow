// jsdom has no Request, and the data router builds one when a blocked exit proceeds.
import "whatwg-fetch";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { createMemoryRouter, Outlet, RouterProvider } from "react-router-dom";
import useAutoSaveFlow from "@/hooks/flows/use-autosave-flow";
import useFlowConflictStore from "@/stores/flowConflictStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { FlowType } from "@/types/flow";
import FlowPage from "..";

const mockPatch = jest.fn();
const mockGet = jest.fn();

jest.mock("@/controllers/API/api", () => ({
  api: {
    patch: (...args: unknown[]) => mockPatch(...args),
    get: (...args: unknown[]) => mockGet(...args),
  },
}));
jest.mock("@/contexts/permissionsContext", () => ({
  usePermissions: () => ({ can: () => true, isLoading: false }),
}));
jest.mock("@/controllers/API/queries/flows/use-get-flow", () => ({
  useGetFlow: () => ({ mutate: jest.fn(), mutateAsync: jest.fn() }),
}));
jest.mock("@/controllers/API/queries/flows/use-get-types", () => ({
  useGetTypes: () => undefined,
}));
jest.mock("@/controllers/API/agui/use-restore-canvas-hitl", () => ({
  useRestoreCanvasHitl: () => undefined,
}));
jest.mock("@/hooks/use-webhook-events", () => ({
  useWebhookEvents: () => undefined,
}));
jest.mock("@/hooks/use-mobile", () => ({ useIsMobile: () => false }));
jest.mock("@/hooks/flows/use-apply-flow-to-canvas", () => ({
  __esModule: true,
  default: () => jest.fn(),
}));
jest.mock("../hooks/use-load-flow-for-route", () => ({
  __esModule: true,
  default: () => undefined,
}));
jest.mock("@/modals/saveChangesModal", () => ({
  SaveChangesModal: () => null,
}));
jest.mock("@/components/core/assistantPanel", () => ({
  AssistantPanel: () => null,
}));
jest.mock(
  "@/components/core/playgroundComponent/sliding-container/components/flow-page-sliding-container",
  () => ({ FlowPageSlidingContainerContent: () => null }),
);
jest.mock("@/components/ui/sidebar", () => ({
  SidebarProvider: ({ children }: { children: ReactNode }) => children,
  useSidebar: () => ({
    activeSection: "components",
    setActiveSection: jest.fn(),
    open: true,
    toggleSidebar: jest.fn(),
  }),
}));
jest.mock("@/components/ui/simple-sidebar", () => ({
  SimpleSidebarProvider: ({ children }: { children: ReactNode }) => children,
  SimpleSidebar: () => null,
}));
jest.mock("../components/flowSidebarComponent", () => ({
  FlowSearchProvider: ({ children }: { children: ReactNode }) => children,
  FlowSidebarComponent: () => null,
}));
jest.mock("../components/PageComponent", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("../components/AgentMainContent", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("../components/MemoriesMainContent", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("../components/TriggerEventsMainContent", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("../components/TraceComponent/FlowInsightsContent", () => ({
  FlowInsightsContent: () => null,
}));

const viewport = { x: 0, y: 0, zoom: 1 };
const node = (text: string) => ({
  id: "ChatInput-a",
  type: "genericNode",
  position: { x: 0, y: 0 },
  data: { id: "ChatInput-a", type: "ChatInput", text },
});
const savedFlow = {
  id: "flow-1",
  name: "Flow",
  description: "",
  folder_id: "folder-1",
  endpoint_name: null,
  locked: false,
  data: { nodes: [node("loaded")], edges: [], viewport },
  version_token: "token-1",
} as unknown as FlowType;

const withText = (text: string, token: string) =>
  ({
    ...savedFlow,
    data: { nodes: [node(text)], edges: [], viewport },
    version_token: token,
  }) as unknown as FlowType;

const editCanvas = (text: string) => {
  const edited = withText(text, "token-1");
  useFlowStore.setState({
    currentFlow: edited,
    nodes: edited.data!.nodes,
    edges: [],
    userEditedSinceLoad: true,
  });
};

let autoSave: ReturnType<typeof useAutoSaveFlow> | undefined;
const CanvasAutosave = () => {
  autoSave = useAutoSaveFlow();
  return null;
};

const renderEditor = () => {
  const router = createMemoryRouter(
    [
      {
        path: "/flow/:id",
        element: (
          <>
            <FlowPage />
            <CanvasAutosave />
            <Outlet />
          </>
        ),
      },
      { path: "/settings", element: <div>settings</div> },
    ],
    { initialEntries: ["/flow/flow-1"] },
  );
  const queryClient = new QueryClient();
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
};

const pending = () => {
  let respond: (value: unknown) => void = () => {};
  mockPatch.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        respond = resolve;
      }),
  );
  return (flow: FlowType) => respond({ data: flow });
};

const sentToken = (call: number) =>
  mockPatch.mock.calls[call]?.[2]?.headers?.["If-Match"];
const sentText = (call: number) =>
  mockPatch.mock.calls[call]?.[1]?.data?.nodes?.[0]?.data?.text;

describe("leaving the editor while an autosave is in flight", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockGet.mockResolvedValue({ data: savedFlow });
    useFlowConflictStore.setState({ conflict: null });
    useFlowsManagerStore.setState({
      currentFlow: savedFlow,
      currentFlowId: "flow-1",
      flows: [savedFlow],
      autoSaving: true,
      autoSavingInterval: 1000,
    });
    useFlowStore.setState({
      currentFlow: savedFlow,
      nodes: savedFlow.data!.nodes,
      edges: [],
      isBuilding: false,
      reactFlowInstance: null,
      userEditedSinceLoad: false,
    });
  });

  it("saves the last edit after the in-flight save, on that save's version", async () => {
    const router = renderEditor();
    const answerAutosave = pending();
    const answerLeave = pending();

    act(() => {
      editCanvas("first edit");
      autoSave!();
    });
    await act(async () => {
      autoSave!.flush();
    });
    expect(mockPatch).toHaveBeenCalledTimes(1);
    expect(sentToken(0)).toBe("token-1");

    act(() => editCanvas("second edit"));
    await act(async () => {
      void router.navigate("/settings");
    });

    // The leave-time save may not race the autosave on the same version token.
    expect(mockPatch).toHaveBeenCalledTimes(1);

    await act(async () => {
      answerAutosave(withText("first edit", "token-2"));
    });
    await waitFor(() => expect(mockPatch).toHaveBeenCalledTimes(2));
    expect(sentToken(1)).toBe("token-2");
    expect(sentText(1)).toBe("second edit");

    await act(async () => {
      answerLeave(withText("second edit", "token-3"));
    });
    // Autosave mode holds the exit for its 1.2 s "saved" moment.
    await waitFor(
      () => expect(router.state.location.pathname).toBe("/settings"),
      { timeout: 3000 },
    );
    expect(useFlowConflictStore.getState().conflict).toBeNull();
  });
});
